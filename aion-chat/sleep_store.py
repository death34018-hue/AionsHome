"""
Permanent daily sleep archive and aggregation helpers for Mi Band 7 and manual entries.
"""

from datetime import datetime, timedelta
import json
import time
from typing import Iterable, Optional

import aiosqlite


VALID_STAGES = ("light", "deep", "rem")


async def ensure_sleep_daily_table(db) -> None:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS health_sleep_daily (
            sleep_date TEXT PRIMARY KEY,
            main_start_at REAL,
            main_end_at REAL,
            total_min INTEGER NOT NULL DEFAULT 0,
            main_min INTEGER NOT NULL DEFAULT 0,
            deep_min INTEGER NOT NULL DEFAULT 0,
            light_min INTEGER NOT NULL DEFAULT 0,
            rem_min INTEGER NOT NULL DEFAULT 0,
            wake_min INTEGER NOT NULL DEFAULT 0,
            wake_count INTEGER NOT NULL DEFAULT 0,
            nap_min INTEGER NOT NULL DEFAULT 0,
            sessions_json TEXT NOT NULL DEFAULT '[]',
            source TEXT NOT NULL DEFAULT 'mi_band_7',
            note TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
        """
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_health_sleep_daily_date ON health_sleep_daily(sleep_date DESC)"
    )


def sleep_date_for_timestamp(end_ts: float) -> str:
    dt = datetime.fromtimestamp(float(end_ts) - 1)
    if dt.hour >= 21:
        return (dt.date() + timedelta(days=1)).isoformat()
    return dt.date().isoformat()


def _build_raw_segments(rows: Iterable[tuple[float, str]]) -> list[dict]:
    groups: list[list[tuple[float, str]]] = []
    for measured_at, stage in rows:
        if stage not in VALID_STAGES:
            continue
        ts = float(measured_at)
        if not groups or ts - groups[-1][-1][0] > 600:
            groups.append([])
        groups[-1].append((ts, stage))

    segments: list[dict] = []
    for group in groups:
        counts = {"light": 0, "deep": 0, "rem": 0}
        for _, st in group:
            counts[st] += 1
        segments.append({
            "startAt": group[0][0],
            "endAt": group[-1][0] + 60,
            "totalMin": len(group),
            "deepMin": counts["deep"],
            "lightMin": counts["light"],
            "remMin": counts["rem"],
        })
    return segments


def _cluster_episodes(segments: list[dict]) -> list[list[dict]]:
    episodes: list[list[dict]] = []
    for seg in segments:
        if not episodes:
            episodes.append([seg])
            continue
        prev = episodes[-1][-1]
        gap = seg["startAt"] - prev["endAt"]
        next_hour = datetime.fromtimestamp(seg["startAt"]).hour
        if (gap <= 5400 and next_hour < 12) or gap <= 1800:
            episodes[-1].append(seg)
        else:
            episodes.append([seg])
    return episodes


def aggregate_miband_sleep_days(
    rows: Iterable[tuple[float, str]],
    *,
    min_activity_ts: Optional[float] = None,
) -> dict[str, dict]:
    segments = _build_raw_segments(rows)
    by_date: dict[str, list[dict]] = {}
    for seg in segments:
        sdate = sleep_date_for_timestamp(seg["endAt"])
        by_date.setdefault(sdate, []).append(seg)

    results: dict[str, dict] = {}
    for sdate, day_segs in by_date.items():
        day_segs.sort(key=lambda s: s["startAt"])
        episodes = _cluster_episodes(day_segs)

        ep_infos = []
        for idx, ep in enumerate(episodes):
            sleep_min = sum(s["totalMin"] for s in ep)
            wake_min = sum(
                max(0, round((ep[i]["startAt"] - ep[i - 1]["endAt"]) / 60))
                for i in range(1, len(ep))
            )
            ep_infos.append({
                "idx": idx,
                "segs": ep,
                "sleep_min": sleep_min,
                "start_at": ep[0]["startAt"],
                "end_at": ep[-1]["endAt"],
                "wake_min": wake_min,
                "wake_count": len(ep) - 1,
            })

        long_eps = [info for info in ep_infos if info["sleep_min"] >= 120]
        total_min = sum(s["totalMin"] for s in day_segs)
        deep_min = sum(s["deepMin"] for s in day_segs)
        light_min = sum(s["lightMin"] for s in day_segs)
        rem_min = sum(s["remMin"] for s in day_segs)

        if not long_eps:
            if total_min < 15:
                continue
            earliest_start = day_segs[0]["startAt"]
            if min_activity_ts is not None and earliest_start - float(min_activity_ts) <= 7200:
                continue
            sessions = [{"kind": "nap", **seg} for seg in day_segs]
            results[sdate] = {
                "sleep_date": sdate,
                "main_start_at": None,
                "main_end_at": None,
                "total_min": total_min,
                "main_min": 0,
                "deep_min": deep_min,
                "light_min": light_min,
                "rem_min": rem_min,
                "wake_min": 0,
                "wake_count": 0,
                "nap_min": total_min,
                "sessions": sessions,
            }
            continue

        main_ep = max(long_eps, key=lambda info: info["sleep_min"])
        main_seg_ids = {id(s) for s in main_ep["segs"]}
        sessions = []
        nap_min = 0
        for seg in day_segs:
            kind = "main" if id(seg) in main_seg_ids else "nap"
            if kind == "nap":
                nap_min += seg["totalMin"]
            sessions.append({"kind": kind, **seg})

        results[sdate] = {
            "sleep_date": sdate,
            "main_start_at": main_ep["start_at"],
            "main_end_at": main_ep["end_at"],
            "total_min": main_ep["sleep_min"] + nap_min,
            "main_min": main_ep["sleep_min"],
            "deep_min": deep_min,
            "light_min": light_min,
            "rem_min": rem_min,
            "wake_min": main_ep["wake_min"],
            "wake_count": main_ep["wake_count"],
            "nap_min": nap_min,
            "sessions": sessions,
        }

    return results


def serialize_sleep_row(row) -> dict:
    d = dict(row)
    raw_sessions = d.pop("sessions_json", "[]")
    try:
        sessions = json.loads(raw_sessions or "[]")
        if not isinstance(sessions, list):
            sessions = []
    except (TypeError, ValueError, json.JSONDecodeError):
        sessions = []
    d["sessions"] = sessions
    return d


async def _table_exists(db, name: str) -> bool:
    cur = await db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    )
    return await cur.fetchone() is not None


async def sync_sleep_daily_from_miband(
    db,
    target_dates: Optional[Iterable[str]] = None,
    now: Optional[float] = None,
) -> list[dict]:
    await ensure_sleep_daily_table(db)
    if not await _table_exists(db, "health_miband_activity"):
        return []

    current = time.time() if now is None else float(now)
    db.row_factory = aiosqlite.Row
    target_set = set(target_dates) if target_dates is not None else None
    if target_set is not None and not target_set:
        return []

    min_row = await (await db.execute(
        "SELECT MIN(measured_at) AS min_ts FROM health_miband_activity WHERE source='mi_band_7'"
    )).fetchone()
    min_activity_ts = float(min_row["min_ts"]) if min_row and min_row["min_ts"] is not None else None

    if target_set is None:
        cur = await db.execute(
            "SELECT measured_at, sleep_stage FROM health_miband_activity "
            "WHERE source='mi_band_7' AND sleep_stage IN ('light','deep','rem') "
            "ORDER BY measured_at ASC"
        )
        rows = [(r["measured_at"], r["sleep_stage"]) for r in await cur.fetchall()]
    else:
        min_d = datetime.strptime(min(target_set), "%Y-%m-%d")
        max_d = datetime.strptime(max(target_set), "%Y-%m-%d")
        win_start = (min_d - timedelta(days=1)).replace(hour=18, minute=0, second=0).timestamp()
        win_end = (max_d + timedelta(days=1)).replace(hour=23, minute=59, second=59).timestamp()
        cur = await db.execute(
            "SELECT measured_at, sleep_stage FROM health_miband_activity "
            "WHERE source='mi_band_7' AND sleep_stage IN ('light','deep','rem') "
            "AND measured_at>=? AND measured_at<=? ORDER BY measured_at ASC",
            (win_start, win_end),
        )
        rows = [(r["measured_at"], r["sleep_stage"]) for r in await cur.fetchall()]

    aggregated = aggregate_miband_sleep_days(rows, min_activity_ts=min_activity_ts)
    if target_set is not None:
        aggregated = {k: v for k, v in aggregated.items() if k in target_set}

    updated: list[dict] = []
    for sdate in sorted(aggregated.keys()):
        item = aggregated[sdate]
        existing_row = await (await db.execute(
            "SELECT * FROM health_sleep_daily WHERE sleep_date=?",
            (sdate,),
        )).fetchone()
        existing = dict(existing_row) if existing_row else None
        if existing and existing.get("source") == "manual":
            continue
        if target_set is None and existing and int(existing.get("total_min") or 0) >= item["total_min"]:
            continue

        note = existing.get("note", "") if existing else ""
        created_at = float(existing["created_at"]) if existing else current
        sessions_json = json.dumps(item["sessions"], ensure_ascii=False)
        await db.execute(
            """
            INSERT INTO health_sleep_daily (
                sleep_date, main_start_at, main_end_at, total_min, main_min,
                deep_min, light_min, rem_min, wake_min, wake_count, nap_min,
                sessions_json, source, note, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(sleep_date) DO UPDATE SET
                main_start_at=excluded.main_start_at,
                main_end_at=excluded.main_end_at,
                total_min=excluded.total_min,
                main_min=excluded.main_min,
                deep_min=excluded.deep_min,
                light_min=excluded.light_min,
                rem_min=excluded.rem_min,
                wake_min=excluded.wake_min,
                wake_count=excluded.wake_count,
                nap_min=excluded.nap_min,
                sessions_json=excluded.sessions_json,
                source=excluded.source,
                note=excluded.note,
                updated_at=excluded.updated_at
            """,
            (
                sdate,
                item["main_start_at"],
                item["main_end_at"],
                item["total_min"],
                item["main_min"],
                item["deep_min"],
                item["light_min"],
                item["rem_min"],
                item["wake_min"],
                item["wake_count"],
                item["nap_min"],
                sessions_json,
                "mi_band_7",
                note,
                created_at,
                current,
            ),
        )
        saved = await (await db.execute(
            "SELECT * FROM health_sleep_daily WHERE sleep_date=?",
            (sdate,),
        )).fetchone()
        if saved:
            updated.append(serialize_sleep_row(saved))

    return updated


async def list_sleep_daily(
    db,
    start: str = "",
    end: str = "",
    limit: int = 1000,
) -> list[dict]:
    await ensure_sleep_daily_table(db)
    db.row_factory = aiosqlite.Row
    cnt_row = await (await db.execute("SELECT COUNT(1) AS cnt FROM health_sleep_daily")).fetchone()
    if cnt_row and int(cnt_row["cnt"]) == 0 and await _table_exists(db, "health_miband_activity"):
        has_sleep = await (await db.execute(
            "SELECT 1 FROM health_miband_activity "
            "WHERE source='mi_band_7' AND sleep_stage IN ('light','deep','rem') LIMIT 1"
        )).fetchone()
        if has_sleep:
            await sync_sleep_daily_from_miband(db, target_dates=None)
            await db.commit()

    where = []
    params: list[object] = []
    if start:
        where.append("sleep_date >= ?")
        params.append(start)
    if end:
        where.append("sleep_date <= ?")
        params.append(end)
    where_sql = "WHERE " + " AND ".join(where) if where else ""
    cur = await db.execute(
        f"SELECT * FROM health_sleep_daily {where_sql} ORDER BY sleep_date DESC LIMIT ?",
        [*params, limit],
    )
    return [serialize_sleep_row(r) for r in await cur.fetchall()]


def _same_optional_float(a: Optional[float], b: Optional[float]) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    return abs(float(a) - float(b)) < 1.0


async def upsert_manual_sleep(
    db,
    *,
    sleep_date: str,
    main_start_at: Optional[float],
    main_end_at: Optional[float],
    total_min: int,
    deep_min: int,
    light_min: int,
    rem_min: int,
    wake_min: int,
    nap_min: int,
    note: str,
    now: Optional[float] = None,
) -> dict:
    await ensure_sleep_daily_table(db)
    current = time.time() if now is None else float(now)
    db.row_factory = aiosqlite.Row
    existing_row = await (await db.execute(
        "SELECT * FROM health_sleep_daily WHERE sleep_date=?",
        (sleep_date,),
    )).fetchone()
    existing = dict(existing_row) if existing_row else None

    clean_note = (note or "").strip()
    if existing and existing.get("source") == "mi_band_7":
        numeric_same = (
            _same_optional_float(existing.get("main_start_at"), main_start_at)
            and _same_optional_float(existing.get("main_end_at"), main_end_at)
            and int(existing.get("total_min") or 0) == int(total_min)
            and int(existing.get("deep_min") or 0) == int(deep_min)
            and int(existing.get("light_min") or 0) == int(light_min)
            and int(existing.get("rem_min") or 0) == int(rem_min)
            and int(existing.get("wake_min") or 0) == int(wake_min)
            and int(existing.get("nap_min") or 0) == int(nap_min)
        )
        if numeric_same:
            await db.execute(
                "UPDATE health_sleep_daily SET note=?, updated_at=? WHERE sleep_date=?",
                (clean_note, current, sleep_date),
            )
            saved = await (await db.execute(
                "SELECT * FROM health_sleep_daily WHERE sleep_date=?",
                (sleep_date,),
            )).fetchone()
            return serialize_sleep_row(saved)

    main_min = max(0, int(total_min) - int(nap_min))
    wake_count = 1 if int(wake_min) > 0 else 0
    sessions = []
    if main_start_at is not None and main_end_at is not None and main_min > 0:
        sessions.append({
            "kind": "main",
            "startAt": float(main_start_at),
            "endAt": float(main_end_at),
            "totalMin": main_min,
            "deepMin": int(deep_min),
            "lightMin": int(light_min),
            "remMin": int(rem_min),
        })
    sessions_json = json.dumps(sessions, ensure_ascii=False)
    created_at = float(existing["created_at"]) if existing else current

    await db.execute(
        """
        INSERT INTO health_sleep_daily (
            sleep_date, main_start_at, main_end_at, total_min, main_min,
            deep_min, light_min, rem_min, wake_min, wake_count, nap_min,
            sessions_json, source, note, created_at, updated_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(sleep_date) DO UPDATE SET
            main_start_at=excluded.main_start_at,
            main_end_at=excluded.main_end_at,
            total_min=excluded.total_min,
            main_min=excluded.main_min,
            deep_min=excluded.deep_min,
            light_min=excluded.light_min,
            rem_min=excluded.rem_min,
            wake_min=excluded.wake_min,
            wake_count=excluded.wake_count,
            nap_min=excluded.nap_min,
            sessions_json=excluded.sessions_json,
            source=excluded.source,
            note=excluded.note,
            updated_at=excluded.updated_at
        """,
        (
            sleep_date,
            main_start_at,
            main_end_at,
            int(total_min),
            main_min,
            int(deep_min),
            int(light_min),
            int(rem_min),
            int(wake_min),
            wake_count,
            int(nap_min),
            sessions_json,
            "manual",
            clean_note,
            created_at,
            current,
        ),
    )
    saved = await (await db.execute(
        "SELECT * FROM health_sleep_daily WHERE sleep_date=?",
        (sleep_date,),
    )).fetchone()
    return serialize_sleep_row(saved)


async def delete_sleep_daily(db, sleep_date: str) -> None:
    await ensure_sleep_daily_table(db)
    await db.execute("DELETE FROM health_sleep_daily WHERE sleep_date=?", (sleep_date,))
