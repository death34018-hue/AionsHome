"""User mood/status badge storage and prompt formatting."""

from __future__ import annotations

import time
import uuid
from typing import Any

import aiosqlite

from config import DB_PATH, SETTINGS, save_settings

HISTORY_LIMIT = 20
MAX_TEXT_CHARS = 80
MAX_LABEL_CHARS = 20
MAX_EMOJI_CHARS = 16
DEFAULT_DURATION_HOURS = 12.0
MIN_DURATION_HOURS = 0.5
MAX_DURATION_HOURS = 168.0
DEFAULT_HOURS_SETTING_KEY = "mood_status_default_hours"


async def ensure_mood_status_tables(db: aiosqlite.Connection) -> None:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS user_mood_statuses (
            id TEXT PRIMARY KEY,
            emoji TEXT NOT NULL DEFAULT '',
            mood_label TEXT NOT NULL DEFAULT '',
            text TEXT NOT NULL DEFAULT '',
            duration_hours REAL NOT NULL DEFAULT 12,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL,
            cleared_at REAL,
            responded_at REAL
        )
        """
    )
    await db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_user_mood_statuses_created_at
        ON user_mood_statuses(created_at DESC)
        """
    )


def normalize_duration_hours(value: Any, *, fallback: float | None = None) -> float:
    default_val = fallback if fallback is not None else get_default_duration_hours()
    if value is None or value == "":
        return default_val
    try:
        hours = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("持续时长必须是数字") from exc
    if hours != hours or hours < MIN_DURATION_HOURS or hours > MAX_DURATION_HOURS:
        raise ValueError(f"持续时长需在 {MIN_DURATION_HOURS:g}～{int(MAX_DURATION_HOURS)} 小时之间")
    return round(hours, 2)


def get_default_duration_hours() -> float:
    raw = SETTINGS.get(DEFAULT_HOURS_SETTING_KEY, DEFAULT_DURATION_HOURS)
    try:
        hours = float(raw)
        if MIN_DURATION_HOURS <= hours <= MAX_DURATION_HOURS:
            return round(hours, 2)
    except (TypeError, ValueError):
        pass
    return DEFAULT_DURATION_HOURS


def set_default_duration_hours(hours: Any) -> float:
    normalized = normalize_duration_hours(hours, fallback=DEFAULT_DURATION_HOURS)
    SETTINGS[DEFAULT_HOURS_SETTING_KEY] = normalized
    save_settings(SETTINGS)
    return normalized


def _serialize_row(row: aiosqlite.Row, now: float) -> dict[str, Any]:
    created_at = float(row["created_at"])
    expires_at = float(row["expires_at"])
    cleared_at = float(row["cleared_at"]) if row["cleared_at"] is not None else None
    responded_at = float(row["responded_at"]) if row["responded_at"] is not None else None
    is_active = cleared_at is None and expires_at > now
    return {
        "id": str(row["id"]),
        "emoji": str(row["emoji"] or ""),
        "mood_label": str(row["mood_label"] or ""),
        "text": str(row["text"] or ""),
        "duration_hours": round(float(row["duration_hours"] or DEFAULT_DURATION_HOURS), 2),
        "created_at": created_at,
        "expires_at": expires_at,
        "cleared_at": cleared_at,
        "responded_at": responded_at,
        "active": is_active,
        "remaining_seconds": max(0, int(expires_at - now)) if is_active else 0,
    }


def _format_relative_age(created_at: float, now: float) -> str:
    diff = max(0, int(now - created_at))
    if diff < 60:
        return "刚刚更新"
    minutes = diff // 60
    if minutes < 60:
        return f"{minutes}分钟前更新"
    hours = minutes // 60
    rem_minutes = minutes % 60
    if rem_minutes:
        return f"{hours}小时{rem_minutes}分钟前更新"
    return f"{hours}小时前更新"


def _format_status_summary(item: dict[str, Any]) -> str:
    head_parts = [part for part in (item.get("emoji", "").strip(), item.get("mood_label", "").strip()) if part]
    head = " ".join(head_parts)
    text = str(item.get("text") or "").strip()
    if head and text:
        return f"{head} · {text}"
    return head or text


async def get_mood_status_snapshot(now: float | None = None) -> dict[str, Any]:
    current_ts = float(now if now is not None else time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await ensure_mood_status_tables(db)
        cur = await db.execute(
            """
            SELECT id, emoji, mood_label, text, duration_hours,
                   created_at, expires_at, cleared_at, responded_at
            FROM user_mood_statuses
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (HISTORY_LIMIT,),
        )
        rows = await cur.fetchall()

    history = [_serialize_row(row, current_ts) for row in rows]
    active = next((item for item in history if item["active"]), None)
    return {
        "active": active,
        "history": history,
        "default_duration_hours": get_default_duration_hours(),
        "history_limit": HISTORY_LIMIT,
    }


async def get_active_mood_status(now: float | None = None) -> dict[str, Any] | None:
    current_ts = float(now if now is not None else time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await ensure_mood_status_tables(db)
        cur = await db.execute(
            """
            SELECT id, emoji, mood_label, text, duration_hours,
                   created_at, expires_at, cleared_at, responded_at
            FROM user_mood_statuses
            WHERE cleared_at IS NULL AND expires_at > ?
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (current_ts,),
        )
        row = await cur.fetchone()
    return _serialize_row(row, current_ts) if row else None


async def set_mood_status(
    *,
    emoji: str = "",
    mood_label: str = "",
    text: str = "",
    duration_hours: Any = None,
    remember_default: bool = True,
    now: float | None = None,
) -> dict[str, Any]:
    clean_emoji = str(emoji or "").strip()[:MAX_EMOJI_CHARS]
    clean_label = str(mood_label or "").strip()[:MAX_LABEL_CHARS]
    clean_text = " ".join(str(text or "").strip().splitlines()).strip()[:MAX_TEXT_CHARS]
    if not (clean_emoji or clean_label or clean_text):
        raise ValueError("表情或状态文案至少填写一项")

    hours = normalize_duration_hours(duration_hours)
    current_ts = float(now if now is not None else time.time())
    expires_at = current_ts + hours * 3600.0
    status_id = f"mood_{int(current_ts * 1000)}_{uuid.uuid4().hex[:8]}"

    async with aiosqlite.connect(DB_PATH) as db:
        await ensure_mood_status_tables(db)
        await db.execute(
            """
            UPDATE user_mood_statuses
            SET cleared_at = ?
            WHERE cleared_at IS NULL AND expires_at > ?
            """,
            (current_ts, current_ts),
        )
        await db.execute(
            """
            INSERT INTO user_mood_statuses (
                id, emoji, mood_label, text, duration_hours,
                created_at, expires_at, cleared_at, responded_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL)
            """,
            (
                status_id,
                clean_emoji,
                clean_label,
                clean_text,
                hours,
                current_ts,
                expires_at,
            ),
        )
        await db.execute(
            """
            DELETE FROM user_mood_statuses
            WHERE id NOT IN (
                SELECT id FROM user_mood_statuses
                ORDER BY created_at DESC
                LIMIT ?
            )
            """,
            (HISTORY_LIMIT,),
        )
        await db.commit()

    if remember_default and duration_hours is not None:
        set_default_duration_hours(hours)

    return await get_mood_status_snapshot(now=current_ts)


async def clear_mood_status(now: float | None = None) -> dict[str, Any]:
    current_ts = float(now if now is not None else time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        await ensure_mood_status_tables(db)
        await db.execute(
            """
            UPDATE user_mood_statuses
            SET cleared_at = ?
            WHERE cleared_at IS NULL AND expires_at > ?
            """,
            (current_ts, current_ts),
        )
        await db.commit()
    return await get_mood_status_snapshot(now=current_ts)


async def mark_mood_status_responded(
    status_id: str | None = None,
    now: float | None = None,
) -> bool:
    current_ts = float(now if now is not None else time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        await ensure_mood_status_tables(db)
        if status_id:
            cur = await db.execute(
                """
                UPDATE user_mood_statuses
                SET responded_at = COALESCE(responded_at, ?)
                WHERE id = ?
                """,
                (current_ts, status_id),
            )
        else:
            cur = await db.execute(
                """
                UPDATE user_mood_statuses
                SET responded_at = COALESCE(responded_at, ?)
                WHERE id = (
                    SELECT id FROM user_mood_statuses
                    WHERE cleared_at IS NULL AND expires_at > ?
                    ORDER BY created_at DESC
                    LIMIT 1
                )
                """,
                (current_ts, current_ts),
            )
        await db.commit()
        return bool(cur.rowcount)


async def build_mood_status_prompt_block(
    *,
    now: float | None = None,
    for_sentinel: bool = False,
    for_autonomy: bool = False,
    last_user_chat_at: float | None = None,
) -> str:
    current_ts = float(now if now is not None else time.time())
    active = await get_active_mood_status(now=current_ts)
    if not active:
        return ""

    summary = _format_status_summary(active)
    if not summary:
        return ""

    age_text = _format_relative_age(active["created_at"], current_ts)
    if for_sentinel:
        responded = bool(active.get("responded_at")) or bool(
            last_user_chat_at and float(last_user_chat_at) > float(active["created_at"])
        )
        state_note = "此前已回应过" if responded else "尚未回应"
        return f"[用户当前状态]\n{summary}（{age_text}，{state_note}）"

    if for_autonomy:
        return (
            f"[用户当前状态]\n{summary}（{age_text}）\n"
            "若状态偏低落、委屈、不适或需要陪伴，可优先考虑 private_chat 主动关心。"
        )

    return f"[用户当前状态]\n{summary}（{age_text}）"
