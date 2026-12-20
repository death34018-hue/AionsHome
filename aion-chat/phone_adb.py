"""Generic async ADB driver for controlling a dedicated Android spare phone."""

from __future__ import annotations

import asyncio
import base64
import io
import os
import random
import re
import shutil
import subprocess
import tempfile
import time
import weakref
import xml.etree.ElementTree as ET
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from PIL import Image

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_BOUNDS_RE = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")
_BROADCAST_DATA_RE = re.compile(r'Broadcast completed:\s*result=(-?\d+)(?:,\s*data="(.*)")?', re.DOTALL)

BRIDGE_IME_ID = "com.aion.phonebridge/.PhoneBridgeImeService"
ACTION_BRIDGE_PING = "com.aion.phonebridge.PING"
ACTION_BRIDGE_CLIPBOARD_GET = "com.aion.phonebridge.CLIPBOARD_GET"
ACTION_BRIDGE_CLIPBOARD_SET = "com.aion.phonebridge.CLIPBOARD_SET"
ACTION_BRIDGE_INPUT_TEXT = "com.aion.phonebridge.INPUT_TEXT"

_PHONE_LOCKS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()
_ADB_DEVICES_LOCKS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()
_ACTIVE_PHONE_OPS = 0
_READY_CACHE: dict[tuple[str, bool], tuple[float, bool]] = {}


def get_phone_lock() -> asyncio.Lock:
    """Return the per-event-loop lock that serializes all physical phone operations."""
    loop = asyncio.get_running_loop()
    lock = _PHONE_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _PHONE_LOCKS[loop] = lock
    return lock


def _get_adb_devices_lock() -> asyncio.Lock:
    """Serialize `adb devices` calls per event loop so cold-starts do not race on port 5037."""
    loop = asyncio.get_running_loop()
    lock = _ADB_DEVICES_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _ADB_DEVICES_LOCKS[loop] = lock
    return lock


def is_phone_busy() -> bool:
    """Return True if an async phone operation currently holds the lock."""
    if _ACTIVE_PHONE_OPS > 0:
        return True
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    lock = _PHONE_LOCKS.get(loop)
    return bool(lock and lock.locked())


@asynccontextmanager
async def phone_session():
    """Serialize physical phone usage across actors and keep busy flag accurate."""
    global _ACTIVE_PHONE_OPS
    lock = get_phone_lock()
    async with lock:
        _ACTIVE_PHONE_OPS += 1
        try:
            yield
        finally:
            _ACTIVE_PHONE_OPS = max(0, _ACTIVE_PHONE_OPS - 1)
            invalidate_ready_cache()


@dataclass(frozen=True)
class UiNode:
    text: str
    content_desc: str
    resource_id: str
    class_name: str
    package: str
    clickable: bool
    scrollable: bool
    selected: bool
    bounds: tuple[int, int, int, int]

    @property
    def center(self) -> tuple[int, int]:
        x1, y1, x2, y2 = self.bounds
        return ((x1 + x2) // 2, (y1 + y2) // 2)

    @property
    def width(self) -> int:
        return max(0, self.bounds[2] - self.bounds[0])

    @property
    def height(self) -> int:
        return max(0, self.bounds[3] - self.bounds[1])

    @property
    def label(self) -> str:
        return self.text or self.content_desc


def parse_bounds(bounds_str: str) -> tuple[int, int, int, int] | None:
    match = _BOUNDS_RE.search(bounds_str or "")
    if not match:
        return None
    return tuple(int(match.group(i)) for i in range(1, 5))  # type: ignore[return-value]


def parse_ui_xml(xml_text: str) -> list[UiNode]:
    """Parse Android uiautomator XML into a flat list of UiNode items."""
    raw = (xml_text or "").strip()
    if not raw:
        return []
    start = raw.find("<hierarchy")
    if start < 0:
        start = raw.find("<?xml")
    if start > 0:
        raw = raw[start:]
    root = ET.fromstring(raw)
    nodes: list[UiNode] = []
    for elem in root.iter("node"):
        bounds = parse_bounds(elem.attrib.get("bounds", ""))
        if not bounds:
            continue
        nodes.append(
            UiNode(
                text=(elem.attrib.get("text") or "").strip(),
                content_desc=(elem.attrib.get("content-desc") or "").strip(),
                resource_id=(elem.attrib.get("resource-id") or "").strip(),
                class_name=(elem.attrib.get("class") or "").strip(),
                package=(elem.attrib.get("package") or "").strip(),
                clickable=elem.attrib.get("clickable") == "true",
                scrollable=elem.attrib.get("scrollable") == "true",
                selected=elem.attrib.get("selected") == "true",
                bounds=bounds,
            )
        )
    return nodes


def resolve_adb_binary() -> str:
    """Resolve the adb executable path from env, PATH, or standard SDK/Winget locations."""
    env_path = str(os.environ.get("AION_ADB_PATH") or "").strip()
    if env_path:
        candidate = Path(env_path)
        if candidate.is_file():
            return str(candidate)
    which_path = shutil.which("adb")
    if which_path:
        return which_path

    if os.name == "nt":
        local_app = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        candidates = [
            local_app / "Android" / "Sdk" / "platform-tools" / "adb.exe",
            local_app
            / "Microsoft"
            / "WinGet"
            / "Packages"
            / "Google.PlatformTools_Microsoft.Winget.Source_8wekyb3d8bbwe"
            / "platform-tools"
            / "adb.exe",
        ]
        winget_root = local_app / "Microsoft" / "WinGet" / "Packages"
        if winget_root.is_dir():
            candidates.extend(winget_root.glob("Google.PlatformTools_*/platform-tools/adb.exe"))
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)

    raise RuntimeError("未找到 adb 可执行文件，请安装 Android Platform Tools 或设置 AION_ADB_PATH 环境变量")


def build_adb_env(*, use_libusb: bool = True) -> dict[str, str]:
    """Build subprocess environment for adb, optionally enabling ADB_LIBUSB=1."""
    env = os.environ.copy()
    if use_libusb:
        env["ADB_LIBUSB"] = "1"
    return env


def parse_adb_devices_output(output: str) -> list[dict]:
    """Parse `adb devices -l` text output into structured device dicts."""
    devices: list[dict] = []
    for raw_line in (output or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("*") or line.lower().startswith("list of devices"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        meta: dict[str, str] = {}
        for token in parts[2:]:
            if ":" in token:
                k, v = token.split(":", 1)
                meta[k] = v
        devices.append(
            {
                "serial": serial,
                "state": state,
                "online": state == "device",
                "model": meta.get("model") or meta.get("device") or "",
                "product": meta.get("product") or "",
                "transport_id": meta.get("transport_id") or "",
            }
        )
    return devices


def _is_daemon_start_race(stderr_text: str, stdout_text: str = "") -> bool:
    low = f"{stderr_text or ''}\n{stdout_text or ''}".lower()
    return any(
        needle in low
        for needle in (
            "cannot bind",
            "smartsocket",
            "failed to start daemon",
            "adb server didn't ack",
            "cannot connect to daemon",
            "daemon not running",
            "address already in use",
            "(10048)",
        )
    )


def _is_pre_dispatch_disconnect(stderr_text: str) -> bool:
    low = (stderr_text or "").lower()
    return any(
        needle in low
        for needle in (
            "not found",
            "device offline",
            "no devices/emulators found",
            "cannot connect to daemon",
            "daemon not running",
        )
    )


def _is_transient_dump_failure(rc: int, stdout_text: str, stderr_text: str) -> bool:
    if _is_pre_dispatch_disconnect(stderr_text):
        return True
    low = f"{stdout_text}\n{stderr_text}".lower()
    if rc == 255 and not stdout_text.strip() and not stderr_text.strip():
        return True
    return any(
        needle in low
        for needle in (
            "closed",
            "protocol fault",
            "broken pipe",
            "could not get idle state",
            "null root node",
        )
    )


async def wait_for_device_online(
    serial: str = "",
    *,
    use_libusb: bool = True,
    timeout: float = 6.0,
    poll_interval: float = 0.4,
    allow_restart_daemon: bool = False,
) -> bool:
    """Poll `adb devices -l` until the target (or any) device comes back online."""
    target = str(serial or "").strip()
    start = time.monotonic()
    deadline = start + max(0.2, float(timeout))
    restart_after = min(2.0, max(0.8, float(timeout) * 0.4))
    restarted_daemon = False
    tried_tcp_connect = False

    while True:
        try:
            devices = await list_devices(use_libusb=use_libusb, retry_on_empty=False)
            if target:
                if any(d["serial"] == target and d["online"] for d in devices):
                    return True
            elif any(d["online"] for d in devices):
                return True
        except Exception:
            pass

        if target and ":" in target and not tried_tcp_connect:
            tried_tcp_connect = True
            try:
                await run_adb("connect", target, use_libusb=use_libusb, timeout=4.0, check=False, retry_transient=False)
            except Exception:
                pass
            continue

        if allow_restart_daemon and not restarted_daemon and (time.monotonic() - start) >= restart_after:
            restarted_daemon = True
            try:
                async with _get_adb_devices_lock():
                    await run_adb("kill-server", use_libusb=use_libusb, timeout=6.0, check=False, retry_transient=False)
            except Exception:
                pass
            await asyncio.sleep(1.0)
            continue

        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(max(0.05, float(poll_interval)))


async def _exec_adb_once(
    cmd: list[str],
    *,
    use_libusb: bool,
    timeout: float,
    args: tuple[str, ...],
) -> tuple[int, bytes, bytes]:
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=build_adb_env(use_libusb=use_libusb),
        creationflags=creationflags,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        raise RuntimeError(f"ADB 命令超时（>{timeout}s）：{' '.join(args)}")
    return int(proc.returncode or 0), stdout, stderr


async def run_adb(
    *args: str,
    serial: str = "",
    use_libusb: bool = True,
    timeout: float = 20.0,
    check: bool = True,
    retry_transient: bool = True,
) -> tuple[int, bytes, bytes]:
    """Execute an adb command asynchronously and return (returncode, stdout, stderr)."""
    adb_bin = resolve_adb_binary()
    cmd = [adb_bin]
    if serial:
        cmd.extend(["-s", serial])
    cmd.extend(args)

    is_devices_cmd = bool(args and args[0] == "devices")
    max_attempts = 3

    rc = 0
    stdout = b""
    stderr = b""
    for attempt in range(max_attempts):
        rc, stdout, stderr = await _exec_adb_once(
            cmd,
            use_libusb=use_libusb,
            timeout=timeout,
            args=args,
        )
        if rc == 0:
            break
        err_text = stderr.decode("utf-8", errors="replace").strip()
        out_text = stdout.decode("utf-8", errors="replace").strip()
        if attempt + 1 < max_attempts:
            if _is_daemon_start_race(err_text, out_text):
                await asyncio.sleep(0.8)
                continue
            if retry_transient and not is_devices_cmd and _is_pre_dispatch_disconnect(err_text):
                await wait_for_device_online(
                    serial,
                    use_libusb=use_libusb,
                    timeout=4.0,
                    allow_restart_daemon=(attempt == 1),
                )
                continue
        break

    if check and rc != 0:
        err_text = stderr.decode("utf-8", errors="replace").strip() or stdout.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"ADB 执行失败（exit={rc}）：{err_text[:240]}")
    return rc, stdout, stderr


async def list_devices(*, use_libusb: bool = True, retry_on_empty: bool = True) -> list[dict]:
    """List connected ADB devices, retrying briefly if cold-starting the daemon."""
    async with _get_adb_devices_lock():
        _, stdout, _ = await run_adb("devices", "-l", use_libusb=use_libusb, timeout=12.0, check=True, retry_transient=False)
        devices = parse_adb_devices_output(stdout.decode("utf-8", errors="replace"))
        if not devices and retry_on_empty:
            await asyncio.sleep(2.0)
            _, stdout, _ = await run_adb("devices", "-l", use_libusb=use_libusb, timeout=12.0, check=True, retry_transient=False)
            devices = parse_adb_devices_output(stdout.decode("utf-8", errors="replace"))
        return devices


async def resolve_device(serial: str = "", *, use_libusb: bool = True) -> dict:
    """Resolve target online device or raise a clear Chinese diagnostic message."""
    target_serial = str(serial or "").strip()
    devices = await list_devices(use_libusb=use_libusb, retry_on_empty=True)
    if target_serial:
        matched = next((d for d in devices if d["serial"] == target_serial), None)
        if not matched:
            raise RuntimeError(f"未找到指定序列号的备用机（{target_serial}），请检查 USB 数据线与调试开关")
        if matched["state"] == "unauthorized":
            raise RuntimeError(f"备用机（{target_serial}）尚未授权 USB 调试，请在手机屏幕点“允许”")
        if not matched["online"]:
            raise RuntimeError(f"备用机（{target_serial}）当前状态异常：{matched['state']}")
        return matched

    online = [d for d in devices if d["online"]]
    if online:
        return online[0]
    unauthorized = [d for d in devices if d["state"] == "unauthorized"]
    if unauthorized:
        raise RuntimeError(
            f"检测到备用机（{unauthorized[0]['serial']}）但未授权 USB 调试，请在手机屏幕勾选“始终允许”并确定"
        )
    if devices:
        raise RuntimeError(f"检测到设备但不可用：{devices[0]['serial']} ({devices[0]['state']})")
    raise RuntimeError("未检测到已连接的安卓备用机，请确认数据线已插稳且已开启 USB 调试")


async def adb_shell(
    command: str,
    *,
    serial: str,
    use_libusb: bool = True,
    timeout: float = 20.0,
    check: bool = True,
) -> str:
    _, stdout, _ = await run_adb("shell", command, serial=serial, use_libusb=use_libusb, timeout=timeout, check=check)
    return stdout.decode("utf-8", errors="replace").strip()


async def get_power_window_state(serial: str, *, use_libusb: bool = True) -> dict[str, object]:
    """Query wakefulness, lockscreen status, and current focus window."""
    out = await adb_shell(
        "dumpsys power | grep -E 'mWakefulness='; "
        "dumpsys window | grep -E 'mCurrentFocus|isStatusBarKeyguard|mShowingLockscreen|mDreamingLockscreen'",
        serial=serial,
        use_libusb=use_libusb,
        timeout=10.0,
        check=False,
    )
    awake = "mWakefulness=Awake" in out
    keyguard_locked = (
        "isStatusBarKeyguard=true" in out
        or "mShowingLockscreen=true" in out
        or "mDreamingLockscreen=true" in out
    )
    focus = ""
    for line in out.splitlines():
        if "mCurrentFocus=" in line:
            focus = line.strip()
            break
    return {
        "awake": awake,
        "locked": keyguard_locked,
        "current_focus": focus,
        "raw": out,
    }


async def get_device_status(serial: str = "", *, use_libusb: bool = True) -> dict:
    """Return connection and screen readiness summary without disrupting foreground apps."""
    busy = is_phone_busy()
    try:
        dev = await resolve_device(serial, use_libusb=use_libusb)
    except Exception as exc:
        return {
            "connected": False,
            "serial": str(serial or "").strip(),
            "model": "",
            "state": "disconnected",
            "awake": False,
            "locked": False,
            "current_focus": "",
            "busy": busy,
            "error": str(exc),
        }

    state = await get_power_window_state(dev["serial"], use_libusb=use_libusb)
    return {
        "connected": True,
        "serial": dev["serial"],
        "model": dev.get("model") or "",
        "state": dev.get("state") or "device",
        "awake": bool(state["awake"]),
        "locked": bool(state["locked"]),
        "current_focus": str(state["current_focus"] or ""),
        "busy": busy,
        "error": "",
    }


def _probe_phone_ready_sync(serial: str = "", *, use_libusb: bool = True) -> bool:
    try:
        adb_bin = resolve_adb_binary()
    except Exception:
        return False
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            [adb_bin, "devices", "-l"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=build_adb_env(use_libusb=use_libusb),
            timeout=2.0,
            creationflags=creationflags,
        )
    except Exception:
        return False
    if proc.returncode != 0:
        return False
    devices = parse_adb_devices_output(proc.stdout)
    target = str(serial or "").strip()
    if target:
        return any(d["serial"] == target and d["online"] for d in devices)
    return any(d["online"] for d in devices)


def is_phone_ready_cached(
    serial: str = "",
    *,
    use_libusb: bool = True,
    ttl_seconds: float = 20.0,
) -> bool:
    """Fast cached device availability check safe for synchronous readiness gates."""
    if is_phone_busy():
        return False
    key = (str(serial or "").strip(), bool(use_libusb))
    now = time.monotonic()
    cached = _READY_CACHE.get(key)
    if cached and (now - cached[0]) < max(1.0, float(ttl_seconds)):
        return cached[1]
    ready = _probe_phone_ready_sync(key[0], use_libusb=key[1])
    _READY_CACHE[key] = (now, ready)
    return ready


def invalidate_ready_cache() -> None:
    _READY_CACHE.clear()


async def ensure_awake_unlocked(serial: str, *, use_libusb: bool = True) -> None:
    """Wake the spare phone and swipe past an unsecured keyguard; fail if PIN-locked."""
    state = await get_power_window_state(serial, use_libusb=use_libusb)
    if not state["awake"]:
        await adb_shell("input keyevent KEYCODE_WAKEUP", serial=serial, use_libusb=use_libusb)
        await asyncio.sleep(0.8)
        state = await get_power_window_state(serial, use_libusb=use_libusb)

    if state["locked"]:
        await swipe(serial, 600, 2100, 600, 700, duration_ms=320, use_libusb=use_libusb)
        await asyncio.sleep(1.0)
        state = await get_power_window_state(serial, use_libusb=use_libusb)

    focus = str(state.get("current_focus") or "").lower()
    if state["locked"] or "keyguard" in focus or "bouncer" in focus:
        raise RuntimeError("备用机处于锁屏密码状态，无法自动进入桌面，请关闭副机锁屏密码后再试")


def _assert_package_allowed(package: str, allowed_packages: Iterable[str]) -> str:
    pkg = str(package or "").strip()
    allowed = {str(p or "").strip() for p in allowed_packages if str(p or "").strip()}
    if not pkg or pkg not in allowed:
        raise RuntimeError(f"安全护栏拦截：禁止操作白名单以外的应用（{pkg or 'unknown'}）")
    return pkg


async def launch_app(
    serial: str,
    package: str,
    *,
    allowed_packages: Iterable[str],
    use_libusb: bool = True,
) -> None:
    pkg = _assert_package_allowed(package, allowed_packages)
    await adb_shell(
        f"monkey -p {pkg} -c android.intent.category.LAUNCHER 1",
        serial=serial,
        use_libusb=use_libusb,
        timeout=15.0,
    )


async def tap(
    serial: str,
    x: int,
    y: int,
    *,
    jitter: int = 6,
    use_libusb: bool = True,
) -> tuple[int, int]:
    jx = max(0, int(x) + (random.randint(-jitter, jitter) if jitter > 0 else 0))
    jy = max(0, int(y) + (random.randint(-jitter, jitter) if jitter > 0 else 0))
    await adb_shell(f"input tap {jx} {jy}", serial=serial, use_libusb=use_libusb, timeout=10.0)
    return jx, jy


async def swipe(
    serial: str,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    *,
    duration_ms: int = 420,
    jitter_xy: int = 42,
    duration_jitter_ms: int = 120,
    use_libusb: bool = True,
) -> None:
    sx1 = max(10, int(x1) + (random.randint(-jitter_xy, jitter_xy) if jitter_xy > 0 else 0))
    sy1 = max(10, int(y1) + (random.randint(-jitter_xy, jitter_xy) if jitter_xy > 0 else 0))
    sx2 = max(10, int(x2) + (random.randint(-jitter_xy, jitter_xy) if jitter_xy > 0 else 0))
    sy2 = max(10, int(y2) + (random.randint(-jitter_xy, jitter_xy) if jitter_xy > 0 else 0))
    if duration_jitter_ms > 0:
        dur = max(220, min(950, int(duration_ms) + random.randint(-duration_jitter_ms, duration_jitter_ms)))
    else:
        dur = max(120, int(duration_ms))
    await adb_shell(
        f"input touchscreen swipe {sx1} {sy1} {sx2} {sy2} {dur}",
        serial=serial,
        use_libusb=use_libusb,
        timeout=12.0,
    )


async def press_back(serial: str, *, use_libusb: bool = True) -> None:
    await adb_shell("input keyevent KEYCODE_BACK", serial=serial, use_libusb=use_libusb, timeout=10.0)


async def press_home(serial: str, *, use_libusb: bool = True) -> None:
    await adb_shell("input keyevent KEYCODE_HOME", serial=serial, use_libusb=use_libusb, timeout=10.0)


async def dump_ui_nodes(
    serial: str,
    *,
    use_libusb: bool = True,
    compressed: bool = False,
    max_attempts: int = 3,
) -> list[UiNode]:
    """Dump the active window's UI hierarchy with transient disconnect retries and full diagnostics."""
    remote_path = "/sdcard/aion_xhs_ui.xml"
    attempts = max(1, int(max_attempts))
    last_diag = ""
    try:
        for attempt in range(attempts):
            flag = " --compressed" if compressed else ""
            rc, stdout_b, stderr_b = await run_adb(
                "shell",
                f"uiautomator dump{flag} {remote_path}",
                serial=serial,
                use_libusb=use_libusb,
                timeout=15.0,
                check=False,
                retry_transient=False,
            )
            out_text = stdout_b.decode("utf-8", errors="replace").strip()
            err_text = stderr_b.decode("utf-8", errors="replace").strip()

            silent_drop = rc == 255 and not out_text and not err_text
            if _is_pre_dispatch_disconnect(err_text) or silent_drop:
                last_diag = err_text or out_text or f"exit={rc}"
                if attempt + 1 < attempts:
                    await wait_for_device_online(
                        serial,
                        use_libusb=use_libusb,
                        timeout=6.0,
                        allow_restart_daemon=True,
                    )
                    await asyncio.sleep(0.75)
                    continue
                break

            if "UI hierchary dumped" not in out_text and not compressed:
                rc2, stdout2_b, stderr2_b = await run_adb(
                    "shell",
                    f"uiautomator dump --compressed {remote_path}",
                    serial=serial,
                    use_libusb=use_libusb,
                    timeout=15.0,
                    check=False,
                    retry_transient=False,
                )
                out2_text = stdout2_b.decode("utf-8", errors="replace").strip()
                err2_text = stderr2_b.decode("utf-8", errors="replace").strip()
                if out2_text or err2_text or rc2 != 0:
                    rc, out_text, err_text = rc2, out2_text, err2_text

            cat_rc, cat_out_b, cat_err_b = await run_adb(
                "shell",
                f"cat {remote_path}",
                serial=serial,
                use_libusb=use_libusb,
                timeout=15.0,
                check=False,
                retry_transient=False,
            )
            xml_text = cat_out_b.decode("utf-8", errors="replace").strip()
            cat_err = cat_err_b.decode("utf-8", errors="replace").strip()
            if "<hierarchy" in xml_text:
                return parse_ui_xml(xml_text)

            last_diag = err_text or out_text or cat_err or f"exit={rc if rc != 0 else cat_rc}"
            if attempt + 1 < attempts and _is_transient_dump_failure(rc, out_text, err_text or cat_err):
                if _is_pre_dispatch_disconnect(err_text) or _is_pre_dispatch_disconnect(cat_err):
                    await wait_for_device_online(
                        serial,
                        use_libusb=use_libusb,
                        timeout=6.0,
                        allow_restart_daemon=True,
                    )
                await asyncio.sleep(0.75)
                continue
            break

        raise RuntimeError(f"未能读取手机界面树：{last_diag[:160]}")
    finally:
        try:
            await run_adb(
                "shell",
                f"rm -f {remote_path}",
                serial=serial,
                use_libusb=use_libusb,
                timeout=5.0,
                check=False,
                retry_transient=False,
            )
        except Exception:
            pass


async def capture_screenshot_png(serial: str, *, use_libusb: bool = True) -> bytes:
    """Capture raw PNG bytes from the phone screen with pull fallback on Windows."""
    rc, stdout, _ = await run_adb(
        "exec-out",
        "screencap",
        "-p",
        serial=serial,
        use_libusb=use_libusb,
        timeout=15.0,
        check=False,
    )
    if rc == 0 and stdout.startswith(_PNG_MAGIC):
        return stdout

    remote_png = "/sdcard/aion_xhs_cap.png"
    with tempfile.TemporaryDirectory() as tmp_dir:
        local_png = Path(tmp_dir) / "cap.png"
        try:
            await adb_shell(f"screencap -p {remote_png}", serial=serial, use_libusb=use_libusb, timeout=15.0)
            await run_adb("pull", remote_png, str(local_png), serial=serial, use_libusb=use_libusb, timeout=15.0)
            data = local_png.read_bytes()
        finally:
            try:
                await adb_shell(f"rm -f {remote_png}", serial=serial, use_libusb=use_libusb, timeout=8.0, check=False)
            except Exception:
                pass
    if not data.startswith(_PNG_MAGIC):
        raise RuntimeError("手机截屏数据无效（非 PNG 格式）")
    return data


async def capture_screenshot_jpeg(
    serial: str,
    *,
    max_height: int = 1024,
    quality: int = 80,
    use_libusb: bool = True,
) -> bytes:
    """Capture phone screen and downscale/encode as compact JPEG bytes."""
    png_bytes = await capture_screenshot_png(serial, use_libusb=use_libusb)
    with Image.open(io.BytesIO(png_bytes)) as img:
        rgb = img.convert("RGB")
        if max_height > 0 and rgb.height > max_height:
            ratio = max_height / float(rgb.height)
            new_w = max(1, int(round(rgb.width * ratio)))
            rgb = rgb.resize((new_w, max_height), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=max(40, min(95, int(quality))), optimize=True)
        return buf.getvalue()


def parse_broadcast_result_data(output: str) -> tuple[int | None, str]:
    """Extract (result_code, data_str) from `adb shell am broadcast` output."""
    text = (output or "").strip()
    match = _BROADCAST_DATA_RE.search(text)
    if not match:
        return None, ""
    code = int(match.group(1))
    data = (match.group(2) or "").strip()
    return code, data


async def _send_bridge_broadcast(
    serial: str,
    action: str,
    *,
    b64_payload: str | None = None,
    use_libusb: bool = True,
) -> tuple[int | None, str]:
    cmd = f"am broadcast -a {action}"
    if b64_payload is not None:
        cmd += f" --es b64 {b64_payload}"
    out = await adb_shell(cmd, serial=serial, use_libusb=use_libusb, timeout=10.0, check=False)
    return parse_broadcast_result_data(out)


async def get_default_ime(serial: str, *, use_libusb: bool = True) -> str:
    """Return the current default IME id on the phone, or empty string if unknown."""
    raw = await adb_shell("settings get secure default_input_method", serial=serial, use_libusb=use_libusb, check=False)
    val = (raw or "").strip()
    return "" if val.lower() in ("", "null", "none") else val


async def find_user_ime(serial: str, *, use_libusb: bool = True) -> str:
    """Find the first non-bridge system keyboard IME enabled on the phone."""
    raw = await adb_shell("ime list -s", serial=serial, use_libusb=use_libusb, check=False)
    for line in (raw or "").splitlines():
        ime_id = line.strip()
        if ime_id and "/" in ime_id and ime_id != BRIDGE_IME_ID:
            return ime_id
    return ""


async def set_ime(serial: str, ime_id: str, *, use_libusb: bool = True) -> None:
    target = str(ime_id or "").strip()
    if target:
        await adb_shell(f"ime set {target}", serial=serial, use_libusb=use_libusb, check=False)


async def ensure_bridge_ime(serial: str, *, use_libusb: bool = True) -> bool:
    """Ensure AionPhoneBridge is enabled and selected as the active IME."""
    current = await get_default_ime(serial, use_libusb=use_libusb)
    if BRIDGE_IME_ID not in current:
        await adb_shell(f"ime enable {BRIDGE_IME_ID}", serial=serial, use_libusb=use_libusb, check=False)
        await set_ime(serial, BRIDGE_IME_ID, use_libusb=use_libusb)
        await asyncio.sleep(0.6)
    code, data = await _send_bridge_broadcast(serial, ACTION_BRIDGE_PING, use_libusb=use_libusb)
    return code == -1 and data == "pong"


@asynccontextmanager
async def bridge_ime_session(serial: str, *, use_libusb: bool = True):
    """Temporarily switch to the silent bridge IME and always restore the user's keyboard afterwards."""
    previous = await get_default_ime(serial, use_libusb=use_libusb)
    restore_target = previous if (previous and BRIDGE_IME_ID not in previous) else await find_user_ime(serial, use_libusb=use_libusb)
    await ensure_bridge_ime(serial, use_libusb=use_libusb)
    try:
        yield
    finally:
        if restore_target and restore_target != BRIDGE_IME_ID:
            try:
                await set_ime(serial, restore_target, use_libusb=use_libusb)
            except Exception:
                pass


async def get_clipboard_text(serial: str, *, use_libusb: bool = True) -> str:
    """Read UTF-8 clipboard text from the spare phone via PhoneBridgeImeService."""
    code, data = await _send_bridge_broadcast(serial, ACTION_BRIDGE_CLIPBOARD_GET, use_libusb=use_libusb)
    if code != -1 or not data:
        return ""
    try:
        return base64.b64decode(data.encode("ascii")).decode("utf-8", errors="replace")
    except Exception:
        return ""


async def set_clipboard_text(serial: str, text: str, *, use_libusb: bool = True) -> bool:
    """Write UTF-8 text into the spare phone's clipboard via PhoneBridgeImeService."""
    encoded = base64.b64encode((text or "").encode("utf-8")).decode("ascii")
    code, data = await _send_bridge_broadcast(
        serial,
        ACTION_BRIDGE_CLIPBOARD_SET,
        b64_payload=encoded,
        use_libusb=use_libusb,
    )
    return code == -1 and data == "ok"


async def input_text_unicode(serial: str, text: str, *, use_libusb: bool = True) -> bool:
    """Commit UTF-8 Chinese/emoji text into the currently focused input box on the phone."""
    payload = str(text or "")
    if not payload:
        return False
    await ensure_bridge_ime(serial, use_libusb=use_libusb)
    encoded = base64.b64encode(payload.encode("utf-8")).decode("ascii")
    code, data = await _send_bridge_broadcast(
        serial,
        ACTION_BRIDGE_INPUT_TEXT,
        b64_payload=encoded,
        use_libusb=use_libusb,
    )
    if code == -1 and data == "committed":
        return True
    if await set_clipboard_text(serial, payload, use_libusb=use_libusb):
        await adb_shell("input keyevent 279", serial=serial, use_libusb=use_libusb, check=False)
        return True
    return False
