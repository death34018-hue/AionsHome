"""
Passive BLE smart-scale listener (MiBeacon v5 AES-128-CCM) for local weight sync.

Opt-in via data/ble_scale_config.json. When missing or disabled, the listener
does not start. Never logs or exposes the device beaconkey.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Optional

import aiosqlite
from cryptography.hazmat.primitives.ciphers.aead import AESCCM

from config import BASE_DIR
from database import get_db

log = logging.getLogger("ble_scale")

SCALE_CONFIG_PATH = BASE_DIR / "data" / "ble_scale_config.json"
SCALE_EVENT_LOG_PATH = BASE_DIR / "data" / "ble_scale_events.jsonl"
MIBEACON_SERVICE_UUID = "0000fe95-0000-1000-8000-00805f9b34fb"

DEFAULT_SCALE_CONFIG: dict[str, Any] = {
    "enabled": False,
    "device_name": "",
    "did": "",
    "model": "",
    "mac": "",
    "beaconkey": "",
    "min_weight_kg": 50.0,
    "max_weight_kg": 70.0,
    "max_jump_kg": 5.0,
    "morning_start_hour": 8,
    "morning_end_hour": 11,
    "evening_start_hour": 22,
    "evening_end_hour": 1,
    "dedup_same_weight_seconds": 900,
    "settle_merge_seconds": 300,
    "duplicate_frame_window_seconds": 60,
}

_AUTO_NOTE_RE = re.compile(
    r"^(?:[早晚测] \d+\.\d{2}kg \(\d{2}:\d{2}\)(?: · [早晚测] \d+\.\d{2}kg \(\d{2}:\d{2}\))*)(?:\s*\|\s*)?"
)


def _normalize_mac(mac: str) -> str:
    return (mac or "").strip().upper()


def _valid_beaconkey(beaconkey_hex: str) -> bool:
    s = (beaconkey_hex or "").strip()
    if len(s) != 32:
        return False
    try:
        bytes.fromhex(s)
        return True
    except ValueError:
        return False


def _merge_config(raw: Any) -> dict[str, Any]:
    cfg = dict(DEFAULT_SCALE_CONFIG)
    if isinstance(raw, dict):
        for key, value in raw.items():
            if value is not None:
                cfg[key] = value
    return cfg


def decode_mibeacon_scale_packet(mac: str, beaconkey_hex: str, payload: bytes) -> Optional[dict[str, Any]]:
    """Decrypt a MiBeacon v5 encrypted frame and decode 0x4A1B scale weight data."""
    if not isinstance(payload, (bytes, bytearray)) or len(payload) < 16:
        return None
    if not _valid_beaconkey(beaconkey_hex):
        return None
    clean_mac = (mac or "").replace(":", "").replace("-", "").strip()
    if len(clean_mac) != 12:
        return None
    try:
        mac_rev = bytes.fromhex(clean_mac)[::-1]
        key_bytes = bytes.fromhex(beaconkey_hex.strip())
    except ValueError:
        return None

    data = bytes(payload)
    frame_ctrl = int.from_bytes(data[0:2], "little")
    version = frame_ctrl >> 12
    is_encrypted = bool(frame_ctrl & 0x0008)
    has_object = bool(frame_ctrl & 0x0040)
    if version != 5 or not is_encrypted or not has_object:
        return None

    offset = 5
    if frame_ctrl & 0x0010:
        offset += 6
    if frame_ctrl & 0x0020:
        if offset >= len(data):
            return None
        capability = data[offset]
        offset += 1
        if capability & 0x20:
            offset += 1

    if offset >= len(data) - 7:
        return None

    product_id = data[2:4]
    frame_cnt = data[4:5]
    ext_cnt = data[-7:-4]
    mic = data[-4:]
    ct = data[offset:-7]
    if len(ct) < 4:
        return None

    nonce = mac_rev + product_id + frame_cnt + ext_cnt
    try:
        pt = AESCCM(key_bytes, tag_length=4).decrypt(nonce, ct + mic, b"\x11")
    except Exception:
        return None

    if len(pt) < 3:
        return None
    obj_id = int.from_bytes(pt[0:2], "little")
    obj_len = pt[2]
    val = pt[3 : 3 + obj_len]
    if obj_id != 0x4A1B or len(val) < 4:
        return None

    raw_aux = int.from_bytes(val[0:2], "little")
    weight_raw = int.from_bytes(val[2:4], "little")
    weight_kg = round(weight_raw / 100.0, 2)
    frame_counter = frame_cnt[0] | (int.from_bytes(ext_cnt, "little") << 8)
    return {
        "obj_id": obj_id,
        "weight_kg": weight_kg,
        "raw_aux": raw_aux,
        "frame_counter": frame_counter,
    }


def classify_weight_slot(measured_at: float, cfg: Optional[dict[str, Any]] = None) -> tuple[str, str]:
    merged = _merge_config(cfg)
    dt = datetime.fromtimestamp(float(measured_at))
    hour = dt.hour
    m_start = int(merged.get("morning_start_hour", 8))
    m_end = int(merged.get("morning_end_hour", 11))
    e_start = int(merged.get("evening_start_hour", 22))
    e_end = int(merged.get("evening_end_hour", 1))

    if m_start <= m_end:
        is_morning = m_start <= hour < m_end
    else:
        is_morning = hour >= m_start or hour < m_end
    if is_morning:
        return dt.strftime("%Y-%m-%d"), "morning"

    if e_start > e_end:
        if hour >= e_start:
            return dt.strftime("%Y-%m-%d"), "evening"
        if hour < e_end:
            return (dt - timedelta(days=1)).strftime("%Y-%m-%d"), "evening"
    elif e_start <= hour < e_end:
        return dt.strftime("%Y-%m-%d"), "evening"

    return dt.strftime("%Y-%m-%d"), "other"


def classify_weight_period(measured_at: float, cfg: Optional[dict[str, Any]] = None) -> str:
    _, period = classify_weight_slot(measured_at, cfg)
    return period


def _fmt_hhmm(ts: float) -> str:
    return datetime.fromtimestamp(float(ts)).strftime("%H:%M")


def merge_auto_weight_note(
    existing_note: str,
    morning_row: Optional[dict[str, Any]],
    evening_row: Optional[dict[str, Any]],
    other_row: Optional[dict[str, Any]] = None,
) -> str:
    manual = _AUTO_NOTE_RE.sub("", (existing_note or "").strip(), count=1).strip()
    parts: list[str] = []
    if morning_row:
        parts.append(
            f"早 {float(morning_row['weight_kg']):.2f}kg ({_fmt_hhmm(float(morning_row['measured_at']))})"
        )
    if evening_row:
        parts.append(
            f"晚 {float(evening_row['weight_kg']):.2f}kg ({_fmt_hhmm(float(evening_row['measured_at']))})"
        )
    if other_row:
        parts.append(
            f"测 {float(other_row['weight_kg']):.2f}kg ({_fmt_hhmm(float(other_row['measured_at']))})"
        )
    auto_part = " · ".join(parts)
    if auto_part and manual:
        return f"{auto_part} | {manual}"
    return auto_part or manual


async def _ensure_readings_table(db: aiosqlite.Connection) -> None:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS health_weight_readings (
            id TEXT PRIMARY KEY,
            date TEXT NOT NULL,
            period TEXT NOT NULL,
            weight_kg REAL NOT NULL,
            raw_aux INTEGER DEFAULT 0,
            source TEXT DEFAULT 'ble_scale',
            device_name TEXT DEFAULT '',
            frame_counter INTEGER DEFAULT 0,
            measured_at REAL NOT NULL,
            created_at REAL NOT NULL
        )
        """
    )
    await db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_health_weight_readings_date
        ON health_weight_readings(date DESC, measured_at DESC)
        """
    )


async def record_scale_reading(
    weight_kg: float,
    *,
    measured_at: Optional[float] = None,
    raw_aux: int = 0,
    frame_counter: int = 0,
    device_name: str = "",
    cfg: Optional[dict[str, Any]] = None,
    db_provider=None,
    broadcaster=None,
) -> dict[str, Any]:
    merged = _merge_config(cfg)
    weight = round(float(weight_kg), 2)
    min_kg = float(merged.get("min_weight_kg", 50.0))
    max_kg = float(merged.get("max_weight_kg", 70.0))
    if weight <= 0 or weight < min_kg or weight > max_kg:
        return {"accepted": False, "reason": "out_of_range", "weight_kg": weight}

    ts = float(time.time() if measured_at is None else measured_at)
    date_str, period = classify_weight_slot(ts, merged)
    dedup_sec = float(merged.get("dedup_same_weight_seconds", 900))
    settle_sec = float(merged.get("settle_merge_seconds", 300))
    max_jump = float(merged.get("max_jump_kg", 5.0))

    get_conn = db_provider or get_db
    now = time.time()
    async with get_conn() as db:
        db.row_factory = aiosqlite.Row
        await _ensure_readings_table(db)

        last_any = await (
            await db.execute(
                "SELECT * FROM health_weight_readings ORDER BY measured_at DESC LIMIT 1"
            )
        ).fetchone()
        if last_any:
            if (
                last_any["date"] == date_str
                and last_any["period"] == period
                and abs(weight - float(last_any["weight_kg"])) < 0.005
                and 0 <= ts - float(last_any["measured_at"]) < dedup_sec
            ):
                return {"accepted": False, "reason": "duplicate_reading", "weight_kg": weight}

        if max_jump > 0:
            cutoff_ts = ts - 14 * 86400
            cutoff_date = datetime.fromtimestamp(cutoff_ts).strftime("%Y-%m-%d")
            ref_weight: Optional[float] = None
            if last_any and float(last_any["measured_at"]) >= cutoff_ts:
                ref_weight = float(last_any["weight_kg"])
            else:
                last_entry = await (
                    await db.execute(
                        "SELECT weight_kg FROM health_weight_entries WHERE date >= ? ORDER BY date DESC LIMIT 1",
                        (cutoff_date,),
                    )
                ).fetchone()
                if last_entry:
                    ref_weight = float(last_entry["weight_kg"])
            if ref_weight is not None and abs(weight - ref_weight) > max_jump:
                return {
                    "accepted": False,
                    "reason": "jump_too_large",
                    "weight_kg": weight,
                    "ref_weight_kg": ref_weight,
                }

        prior_rows = await (
            await db.execute(
                "SELECT weight_kg FROM health_weight_readings WHERE date=?",
                (date_str,),
            )
        ).fetchall()
        prior_day_weights = [float(r["weight_kg"]) for r in prior_rows]
        existing_entry = await (
            await db.execute(
                "SELECT date, weight_kg, note, created_at, updated_at FROM health_weight_entries WHERE date=?",
                (date_str,),
            )
        ).fetchone()
        has_manual_primary = (
            existing_entry is not None
            and not any(abs(float(existing_entry["weight_kg"]) - w) < 0.005 for w in prior_day_weights)
        )

        same_period = await (
            await db.execute(
                "SELECT * FROM health_weight_readings WHERE date=? AND period=? ORDER BY measured_at DESC LIMIT 1",
                (date_str, period),
            )
        ).fetchone()

        if same_period and 0 <= ts - float(same_period["measured_at"]) <= settle_sec:
            reading_id = same_period["id"]
            await db.execute(
                """
                UPDATE health_weight_readings
                SET weight_kg=?, raw_aux=?, device_name=?, frame_counter=?, measured_at=?
                WHERE id=?
                """,
                (weight, int(raw_aux), device_name.strip(), int(frame_counter), ts, reading_id),
            )
        else:
            reading_id = f"wr_{int(ts * 1000)}_{period}"
            await db.execute(
                """
                INSERT INTO health_weight_readings (
                    id, date, period, weight_kg, raw_aux, source,
                    device_name, frame_counter, measured_at, created_at
                ) VALUES (?,?,?,?,?,'ble_scale',?,?,?,?)
                """,
                (
                    reading_id,
                    date_str,
                    period,
                    weight,
                    int(raw_aux),
                    device_name.strip(),
                    int(frame_counter),
                    ts,
                    now,
                ),
            )

        day_readings = await (
            await db.execute(
                "SELECT * FROM health_weight_readings WHERE date=? ORDER BY measured_at ASC",
                (date_str,),
            )
        ).fetchall()
        morning_rows = [dict(r) for r in day_readings if r["period"] == "morning"]
        evening_rows = [dict(r) for r in day_readings if r["period"] == "evening"]
        other_rows = [dict(r) for r in day_readings if r["period"] == "other"]
        morning_row = (
            min(morning_rows, key=lambda r: (float(r["weight_kg"]), float(r["measured_at"])))
            if morning_rows
            else None
        )
        evening_row = evening_rows[-1] if evening_rows else None
        other_row = other_rows[-1] if other_rows else None

        if has_manual_primary:
            daily_weight = float(existing_entry["weight_kg"])
        elif morning_row is not None:
            daily_weight = float(morning_row["weight_kg"])
        elif evening_row is not None:
            daily_weight = float(evening_row["weight_kg"])
        elif other_row is not None:
            daily_weight = float(other_row["weight_kg"])
        elif existing_entry is not None:
            daily_weight = float(existing_entry["weight_kg"])
        else:
            daily_weight = weight

        existing_note = existing_entry["note"] if existing_entry else ""
        new_note = merge_auto_weight_note(existing_note, morning_row, evening_row, other_row=other_row)
        created_at = float(existing_entry["created_at"]) if existing_entry else now

        await db.execute(
            """
            INSERT INTO health_weight_entries (date, weight_kg, note, created_at, updated_at)
            VALUES (?,?,?,?,?)
            ON CONFLICT(date) DO UPDATE SET
                weight_kg=excluded.weight_kg,
                note=excluded.note,
                updated_at=excluded.updated_at
            """,
            (date_str, daily_weight, new_note, created_at, now),
        )
        await db.commit()

        reading_row = dict(
            await (
                await db.execute("SELECT * FROM health_weight_readings WHERE id=?", (reading_id,))
            ).fetchone()
        )
        entry_row = dict(
            await (
                await db.execute(
                    "SELECT date, weight_kg, note, created_at, updated_at FROM health_weight_entries WHERE date=?",
                    (date_str,),
                )
            ).fetchone()
        )

    if broadcaster is None:
        from ws import manager

        broadcaster = manager.broadcast
    await broadcaster({"type": "health_weight_updated", "data": entry_row})
    return {
        "accepted": True,
        "period": period,
        "reading": reading_row,
        "entry": entry_row,
    }


class BleScaleListener:
    def __init__(self) -> None:
        self._thread: Optional[threading.Thread] = None
        self._stop_flag: Optional[threading.Event] = None
        self._worker_loop: Optional[asyncio.AbstractEventLoop] = None
        self._worker_stop: Optional[asyncio.Event] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._write_lock: Optional[asyncio.Lock] = None
        self._seen_frames: dict[int, float] = {}
        self._last_packet_at: float = 0.0
        self._last_result: Optional[dict[str, Any]] = None
        self._last_error: str = ""

    def load_config(self) -> dict[str, Any]:
        if not SCALE_CONFIG_PATH.exists():
            return _merge_config(None)
        try:
            data = json.loads(SCALE_CONFIG_PATH.read_text(encoding="utf-8-sig"))
        except Exception as exc:
            log.warning("Failed to read BLE scale config: %s", exc)
            return _merge_config(None)
        return _merge_config(data)

    def get_status(self) -> dict[str, Any]:
        cfg = self.load_config()
        configured = bool(_normalize_mac(cfg.get("mac", "")) and _valid_beaconkey(cfg.get("beaconkey", "")))
        return {
            "configured": configured,
            "enabled": bool(cfg.get("enabled")),
            "running": bool(self._thread and self._thread.is_alive()),
            "device_name": str(cfg.get("device_name") or ""),
            "mac": _normalize_mac(cfg.get("mac", "")),
            "min_weight_kg": float(cfg.get("min_weight_kg", 50.0)),
            "max_weight_kg": float(cfg.get("max_weight_kg", 70.0)),
            "max_jump_kg": float(cfg.get("max_jump_kg", 5.0)),
            "morning_start_hour": int(cfg.get("morning_start_hour", 8)),
            "morning_end_hour": int(cfg.get("morning_end_hour", 11)),
            "evening_start_hour": int(cfg.get("evening_start_hour", 22)),
            "evening_end_hour": int(cfg.get("evening_end_hour", 1)),
            "last_packet_at": self._last_packet_at,
            "last_result": self._last_result,
            "last_error": self._last_error,
        }

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        cfg = self.load_config()
        if not cfg.get("enabled"):
            log.info("BLE scale listener disabled")
            return
        if not _normalize_mac(cfg.get("mac", "")) or not _valid_beaconkey(cfg.get("beaconkey", "")):
            log.info("BLE scale listener skipped: config mac/beaconkey incomplete")
            return
        self._loop = asyncio.get_running_loop()
        self._write_lock = asyncio.Lock()
        self._stop_flag = threading.Event()
        self._thread = threading.Thread(
            target=self._thread_main,
            name="ble-scale-worker",
            daemon=True,
        )
        self._thread.start()
        log.info("BLE scale listener started for %s", _normalize_mac(cfg.get("mac", "")))

    async def stop(self) -> None:
        if self._stop_flag:
            self._stop_flag.set()
        if self._worker_loop and self._worker_stop and not self._worker_loop.is_closed():
            try:
                self._worker_loop.call_soon_threadsafe(self._worker_stop.set)
            except RuntimeError:
                pass
        if self._thread and self._thread.is_alive():
            await asyncio.to_thread(self._thread.join, 5.0)
        self._thread = None
        self._stop_flag = None
        self._worker_loop = None
        self._worker_stop = None

    def _thread_main(self) -> None:
        worker_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(worker_loop)
        self._worker_loop = worker_loop
        self._worker_stop = asyncio.Event()
        if self._should_stop():
            self._worker_stop.set()
        try:
            worker_loop.run_until_complete(self._run_worker())
        except Exception as exc:
            self._last_error = f"{type(exc).__name__}: {exc}"
            log.warning("BLE scale worker crashed: %s", self._last_error)
        finally:
            try:
                worker_loop.close()
            except Exception:
                pass
            self._worker_loop = None
            self._worker_stop = None

    async def _run_worker(self) -> None:
        while not self._should_stop():
            cfg = self.load_config()
            if not cfg.get("enabled"):
                await self._sleep_worker(15)
                continue
            target_mac = _normalize_mac(cfg.get("mac", ""))
            beaconkey = str(cfg.get("beaconkey") or "").strip()
            device_name = str(cfg.get("device_name") or cfg.get("model") or "")
            if not target_mac or not _valid_beaconkey(beaconkey):
                await self._sleep_worker(30)
                continue

            scanner = None
            try:
                from bleak import BleakScanner

                def on_detect(device, adv) -> None:
                    addr = _normalize_mac(getattr(device, "address", ""))
                    if addr != target_mac:
                        return
                    svc_data = getattr(adv, "service_data", None) or {}
                    payload = svc_data.get(MIBEACON_SERVICE_UUID)
                    if not payload:
                        return
                    decoded = decode_mibeacon_scale_packet(target_mac, beaconkey, bytes(payload))
                    if not decoded:
                        return
                    now = time.time()
                    fc = int(decoded["frame_counter"])
                    window = float(cfg.get("duplicate_frame_window_seconds", 60))
                    self._prune_frames(now, window)
                    last_fc_ts = self._seen_frames.get(fc)
                    if last_fc_ts is not None and now - last_fc_ts < window:
                        return
                    self._seen_frames[fc] = now
                    if self._loop and not self._should_stop():
                        self._loop.call_soon_threadsafe(
                            self._schedule_process,
                            decoded,
                            now,
                            device_name,
                            cfg,
                        )

                try:
                    scanner = BleakScanner(detection_callback=on_detect, scanning_mode="passive")
                    await scanner.start()
                except (TypeError, Exception) as passive_exc:
                    if isinstance(passive_exc, asyncio.CancelledError):
                        raise
                    log.debug("Passive BleakScanner fallback to default mode: %s", passive_exc)
                    scanner = BleakScanner(detection_callback=on_detect)
                    await scanner.start()

                self._last_error = ""
                assert self._worker_stop is not None
                await self._worker_stop.wait()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"
                log.warning("BLE scale listener error: %s", self._last_error)
                await self._sleep_worker(15)
            finally:
                if scanner is not None:
                    try:
                        await scanner.stop()
                    except Exception:
                        pass

    def _prune_frames(self, now: float, window: float) -> None:
        cutoff = now - max(window, 60.0)
        stale = [fc for fc, ts in self._seen_frames.items() if ts < cutoff]
        for fc in stale:
            self._seen_frames.pop(fc, None)

    def _schedule_process(
        self,
        decoded: dict[str, Any],
        measured_at: float,
        device_name: str,
        cfg: dict[str, Any],
    ) -> None:
        if not self._loop or self._should_stop():
            return
        self._loop.create_task(self._process_decoded(decoded, measured_at, device_name, cfg))

    async def _process_decoded(
        self,
        decoded: dict[str, Any],
        measured_at: float,
        device_name: str,
        cfg: dict[str, Any],
    ) -> None:
        lock = self._write_lock or asyncio.Lock()
        async with lock:
            try:
                result = await record_scale_reading(
                    decoded["weight_kg"],
                    measured_at=measured_at,
                    raw_aux=decoded["raw_aux"],
                    frame_counter=decoded["frame_counter"],
                    device_name=device_name,
                    cfg=cfg,
                )
                self._last_packet_at = measured_at
                self._last_result = {
                    "accepted": bool(result.get("accepted")),
                    "reason": result.get("reason", "recorded"),
                    "period": result.get("period", ""),
                    "weight_kg": decoded["weight_kg"],
                    "measured_at": measured_at,
                }
                self._append_event_log(
                    {
                        "measured_at": measured_at,
                        "weight_kg": decoded["weight_kg"],
                        "raw_aux": decoded["raw_aux"],
                        "frame_counter": decoded["frame_counter"],
                        "accepted": bool(result.get("accepted")),
                        "reason": result.get("reason", "recorded"),
                        "period": result.get("period", ""),
                    }
                )
            except Exception as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"
                log.warning("Failed to record BLE scale reading: %s", self._last_error)

    def _append_event_log(self, payload: dict[str, Any]) -> None:
        try:
            SCALE_EVENT_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            with SCALE_EVENT_LOG_PATH.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
        except Exception as exc:
            log.debug("BLE scale event log write failed: %s", exc)

    def _should_stop(self) -> bool:
        return bool(self._stop_flag and self._stop_flag.is_set())

    async def _sleep_worker(self, seconds: float) -> None:
        if not self._worker_stop:
            await asyncio.sleep(seconds)
            return
        try:
            await asyncio.wait_for(self._worker_stop.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass


ble_scale_listener = BleScaleListener()
