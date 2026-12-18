#!/usr/bin/env python3
"""Always-on zero-token bridge sidecar between AionsHome and Desktop Antigravity."""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import urllib.error
from urllib.parse import unquote, urlsplit
import urllib.request
from urllib.request import url2pathname
import webbrowser


BASE_DIR = Path(__file__).resolve().parent
BRIDGE_LOG = BASE_DIR / "bridge.log"
DEFAULT_ENDPOINT = os.environ.get("AIONSHOME_ENDPOINT", "").strip() or "http://127.0.0.1:8080"
ALLOWED_OPEN_SUFFIXES = {
    ".html", ".htm", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg",
    ".pdf", ".mp4", ".webm", ".mp3", ".wav", ".m4a", ".ogg", ".txt",
}

POLL_INTERVAL_SECONDS = 2.0
OFFLINE_BACKOFF_SECONDS = 5.0
MAX_LOG_BYTES = 200 * 1024
KEEP_LOG_LINES = 500
UUID_RE = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)


def _file_uri_to_path(uri: str) -> Path | None:
    parsed = urlsplit((uri or "").strip())
    if parsed.scheme.lower() != "file":
        return None
    if parsed.netloc and parsed.netloc.lower() != "localhost":
        return None
    local_str = url2pathname(unquote(parsed.path or ""))
    return Path(local_str).resolve() if local_str else None


def resolve_surprises_root(
    explicit: str | Path | None = None,
    *,
    base_dir: Path | None = None,
) -> Path:
    """Resolve the sandboxed surprises root from CLI arg, env, sidecar.json, or repo layout."""
    if explicit is not None and str(explicit).strip():
        return Path(explicit).expanduser().resolve()

    env_val = os.environ.get("AIONSHOME_SURPRISES_ROOT", "").strip()
    if env_val:
        return Path(env_val).expanduser().resolve()

    effective_base = (base_dir or BASE_DIR).resolve()
    sidecar_cfg = effective_base / "sidecar.json"
    if sidecar_cfg.is_file():
        try:
            data = json.loads(sidecar_cfg.read_text(encoding="utf-8"))
            uris = (data.get("agent_permissions") or {}).get("workspace_uris") or []
            if isinstance(uris, list) and uris:
                uri_path = _file_uri_to_path(str(uris[0]))
                if uri_path is not None:
                    return uri_path
        except (OSError, ValueError, TypeError):
            pass

    if len(effective_base.parents) >= 3 and (effective_base.parents[2] / "aion-chat").is_dir():
        return (effective_base.parents[2] / "surprises").resolve()

    return (effective_base / "surprises").resolve()


SURPRISES_ROOT: Path = resolve_surprises_root()


def append_log(message: str) -> None:
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{now_str}] {message}\n"
    try:
        if BRIDGE_LOG.exists() and BRIDGE_LOG.stat().st_size > MAX_LOG_BYTES:
            existing = BRIDGE_LOG.read_text(encoding="utf-8", errors="replace").splitlines()
            trimmed = existing[-(KEEP_LOG_LINES - 1) :]
            BRIDGE_LOG.write_text("\n".join(trimmed) + "\n" + line, encoding="utf-8")
            return
        with BRIDGE_LOG.open("a", encoding="utf-8") as fh:
            fh.write(line)
    except OSError:
        pass


def resolve_agentapi_cmd() -> list[str]:
    which_path = shutil.which("agentapi")
    if which_path:
        candidate = Path(which_path)
    else:
        default_name = "agentapi.bat" if os.name == "nt" else "agentapi"
        candidate = Path.home() / ".gemini" / "antigravity" / "bin" / default_name

    if candidate.suffix.lower() in (".bat", ".cmd") and candidate.exists():
        text = candidate.read_text(encoding="utf-8", errors="replace")
        match = re.search(r'"([^"]*language_server\.exe)"', text, flags=re.IGNORECASE)
        if match:
            ls_exe = Path(match.group(1))
            if ls_exe.exists():
                return [str(ls_exe), "agentapi"]
    return [str(candidate)]


def parse_conversation_id(stdout: str) -> str:
    raw = (stdout or "").strip()
    if not raw:
        return ""
    for line in [raw] + raw.splitlines():
        candidate = line.strip()
        if not candidate.startswith("{"):
            continue
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(data, dict):
            for key in ("conversationId", "conversation_id", "id"):
                val = str(data.get(key) or "").strip()
                if val:
                    return val
    match = UUID_RE.search(raw)
    return match.group(0) if match else ""


def post_json(url: str, payload: dict, *, timeout: float = 10.0) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw else {}


def _run_agentapi(cmd: list[str], *, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def is_safe_open_target(target: str, *, surprises_root: Path | None = None) -> bool:
    clean = (target or "").strip()
    if not clean:
        return False
    parsed = urlsplit(clean)
    scheme = (parsed.scheme or "").lower()
    if scheme in ("http", "https"):
        return bool(parsed.netloc)
    if scheme != "file":
        return False
    if parsed.netloc and parsed.netloc.lower() != "localhost":
        return False
    local_str = url2pathname(unquote(parsed.path or ""))
    if not local_str:
        return False
    root = (surprises_root or SURPRISES_ROOT).resolve()
    try:
        resolved = Path(local_str).resolve()
        return (
            resolved.is_file()
            and resolved.is_relative_to(root)
            and resolved.suffix.lower() in ALLOWED_OPEN_SUFFIXES
        )
    except OSError:
        return False


def dispatch_job(job: dict, *, endpoint: str = DEFAULT_ENDPOINT) -> tuple[bool, str, str]:
    task_id = str(job.get("task_id") or "").strip()
    action = str(job.get("action") or "create").strip()
    title = str(job.get("title") or "小家托付").strip()

    if action == "open_display":
        target = str(job.get("target") or "").strip()
        if not is_safe_open_target(target):
            append_log(f"OPEN_DISPLAY_REJECTED task={task_id} target={target}")
            return False, "", "unsafe open target"
        try:
            opened = bool(webbrowser.open(target, new=2))
            append_log(f"OPEN_DISPLAY_OK task={task_id} opened={opened} target={target}")
            return True, "", ""
        except Exception as exc:
            append_log(f"OPEN_DISPLAY_FAILED task={task_id} err={exc}")
            return False, "", str(exc)

    conv_id = str(job.get("agy_conversation_id") or "").strip()
    prompt = str(job.get("prompt") or "")

    agentapi = resolve_agentapi_cmd()
    ok = False
    error = ""
    returned_conv_id = conv_id

    try:
        if action == "revise" and conv_id:
            cmd = agentapi + ["send-message", "--as-user", conv_id, prompt]
            proc = _run_agentapi(cmd)
            if proc.returncode == 0:
                ok = True
            else:
                fallback_cmd = agentapi + [
                    "new-conversation",
                    f"--title=小家托付：{title[:30]}",
                    "--",
                    prompt,
                ]
                proc2 = _run_agentapi(fallback_cmd)
                if proc2.returncode == 0:
                    ok = True
                    parsed = parse_conversation_id(proc2.stdout)
                    if parsed:
                        returned_conv_id = parsed
                else:
                    error = (proc2.stderr or proc2.stdout or proc.stderr or proc.stdout or f"exit={proc2.returncode}").strip()
        else:
            cmd = agentapi + [
                "new-conversation",
                f"--title=小家托付：{title[:30]}",
                "--",
                prompt,
            ]
            proc = _run_agentapi(cmd)
            if proc.returncode == 0:
                ok = True
                parsed = parse_conversation_id(proc.stdout)
                if parsed:
                    returned_conv_id = parsed
            else:
                error = (proc.stderr or proc.stdout or f"exit={proc.returncode}").strip()
    except Exception as exc:
        ok = False
        error = str(exc)

    ack_url = f"{endpoint.rstrip('/')}/api/agy-handoff/bridge/dispatched"
    try:
        post_json(
            ack_url,
            {
                "task_id": task_id,
                "ok": ok,
                "agy_conversation_id": returned_conv_id,
                "error": error[:1000],
            },
        )
    except Exception as exc:
        append_log(f"ACK_FAILED task={task_id} err={exc}")

    if ok:
        append_log(f"DISPATCH_OK task={task_id} action={action} conv={returned_conv_id or '-'}")
    else:
        append_log(f"DISPATCH_FAILED task={task_id} action={action} err={error}")
    return ok, returned_conv_id, error


def poll_once(*, endpoint: str = DEFAULT_ENDPOINT) -> bool:
    poll_url = f"{endpoint.rstrip('/')}/api/agy-handoff/bridge/poll"
    resp = post_json(poll_url, {})
    job = resp.get("job") if isinstance(resp, dict) else None
    if isinstance(job, dict) and job.get("task_id"):
        dispatch_job(job, endpoint=endpoint)
        return True
    return False


def main(argv: list[str] | None = None) -> int:
    global SURPRISES_ROOT
    parser = argparse.ArgumentParser(description="AionsHome -> Desktop Antigravity bridge daemon")
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT, help="AionsHome base URL")
    parser.add_argument("--surprises-root", default="", help="Allowed surprises directory for open_display")
    parser.add_argument("--once", action="store_true", help="Poll once and exit")
    parser.add_argument("--check-agentapi", action="store_true", help="Print resolved agentapi command and exit")
    args = parser.parse_args(argv)

    if args.surprises_root:
        SURPRISES_ROOT = resolve_surprises_root(args.surprises_root)

    if args.check_agentapi:
        cmd = resolve_agentapi_cmd()
        print(json.dumps({"cmd": cmd, "exists": Path(cmd[0]).exists()}, ensure_ascii=False))
        return 0 if Path(cmd[0]).exists() else 1

    if args.once:
        try:
            poll_once(endpoint=args.endpoint)
            return 0
        except Exception as exc:
            print(f"Poll failed: {exc}", file=sys.stderr)
            return 1

    append_log("BRIDGE_STARTED")
    last_offline_log = 0.0
    while True:
        try:
            had_job = poll_once(endpoint=args.endpoint)
            time.sleep(0.3 if had_job else POLL_INTERVAL_SECONDS)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            now = time.time()
            if now - last_offline_log >= 60.0:
                append_log(f"POLL_WAIT err={exc}")
                last_offline_log = now
            time.sleep(OFFLINE_BACKOFF_SECONDS)
        except Exception as exc:
            append_log(f"POLL_UNEXPECTED err={exc}")
            time.sleep(OFFLINE_BACKOFF_SECONDS)


if __name__ == "__main__":
    raise SystemExit(main())
