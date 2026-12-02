"""Message emoji reactions and autonomous no-reply (read-without-reply) support.

Shared across Aion private chat, Connor 1v1 chat, and 3-person group chat.
"""

from __future__ import annotations

import inspect
import re
import time
import unicodedata
from dataclasses import dataclass
from typing import Any, AsyncIterable, Awaitable, Callable

from database import get_db

EMOJI_REACTION_CAPABILITY_KEY = "message_emoji_reaction"
AUTONOMOUS_NO_REPLY_CAPABILITY_KEY = "autonomous_no_reply"

REACTION_CMD_PATTERN = re.compile(
    r"[\[［【]\s*贴表情\s*[：:]\s*([^\]］】]+?)\s*[\]］】]"
)
NO_REPLY_CMD_PATTERN = re.compile(r"[\[［【]\s*不回复\s*[\]］】]")

_OPEN_BRACKETS = ("[", "［", "【")
_CLOSE_FOR_OPEN = {"[": "]", "［": "］", "【": "】"}
_MAX_PREFIX_BUFFER_CHARS = 96

# Base emoji codepoints (astral pictographs/symbols + common BMP emoji symbols).
_BMP_EMOJI_EXTRA = frozenset({
    0x00A9, 0x00AE, 0x203C, 0x2049, 0x2122, 0x2139,
    0x2194, 0x2195, 0x2196, 0x2197, 0x2198, 0x2199,
    0x21A9, 0x21AA, 0x231A, 0x231B, 0x2328, 0x23CF,
    0x23E9, 0x23EA, 0x23EB, 0x23EC, 0x23ED, 0x23EE, 0x23EF,
    0x23F0, 0x23F1, 0x23F2, 0x23F3, 0x23F8, 0x23F9, 0x23FA,
    0x24C2, 0x25AA, 0x25AB, 0x25B6, 0x25C0, 0x25FB, 0x25FC,
    0x25FD, 0x25FE, 0x2934, 0x2935, 0x2B05, 0x2B06, 0x2B07,
    0x2B1B, 0x2B1C, 0x2B50, 0x2B55, 0x3030, 0x303D, 0x3297, 0x3299,
})


def _is_emoji_base_char(ch: str) -> bool:
    cp = ord(ch)
    if 0x1F000 <= cp <= 0x1FAFF:
        return True
    if 0x2600 <= cp <= 0x27BF:
        return True
    if cp in _BMP_EMOJI_EXTRA:
        return True
    return False


def _is_regional_indicator(ch: str) -> bool:
    cp = ord(ch)
    return 0x1F1E6 <= cp <= 0x1F1FF


def _is_skin_tone(ch: str) -> bool:
    cp = ord(ch)
    return 0x1F3FB <= cp <= 0x1F3FF


def _is_tag_char(ch: str) -> bool:
    cp = ord(ch)
    return 0xE0020 <= cp <= 0xE007F


def extract_single_emoji(raw: str) -> str:
    """Extract the first valid standard emoji cluster from raw text, or '' if invalid."""
    text = (raw or "").strip()
    if not text:
        return ""
    # Reject plain words / descriptions without any emoji codepoints.
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        # Keycap sequence: [0-9#*] + optional FE0F + 20E3
        if ch in "0123456789#*":
            j = i + 1
            if j < n and text[j] == "\ufe0f":
                j += 1
            if j < n and text[j] == "\u20e3":
                return text[i : j + 1]
            i += 1
            continue

        # Regional indicator flag pair (two consecutive RI chars)
        if _is_regional_indicator(ch) and i + 1 < n and _is_regional_indicator(text[i + 1]):
            return text[i : i + 2]

        if _is_emoji_base_char(ch):
            j = i + 1
            while j < n:
                nxt = text[j]
                if nxt in ("\ufe0f", "\ufe0e") or _is_skin_tone(nxt) or _is_tag_char(nxt):
                    j += 1
                    continue
                if nxt == "\u200d" and j + 1 < n:
                    after = text[j + 1]
                    if _is_emoji_base_char(after) or _is_regional_indicator(after):
                        j += 2
                        continue
                break
            candidate = text[i:j]
            if len(candidate) <= 16 and not any(
                unicodedata.category(c).startswith(("L", "N")) and c not in "0123456789"
                for c in candidate
            ):
                return candidate
        i += 1
    return ""


@dataclass(frozen=True)
class ReactionDirective:
    emoji: str = ""
    no_reply: bool = False
    cleaned_text: str = ""


def strip_reaction_commands(text: str) -> str:
    """Remove all [贴表情：...] and [不回复] tags from text."""
    if not text:
        return ""
    cleaned = REACTION_CMD_PATTERN.sub("", text)
    cleaned = NO_REPLY_CMD_PATTERN.sub("", cleaned)
    return cleaned.strip()


def _parse_leading_tags(text: str) -> tuple[list[tuple[str, str]], str]:
    """Scan leading whitespace + [贴表情：...]/[不回复] tags.

    Returns ([(kind, value), ...], remainder_text).
    """
    tags: list[tuple[str, str]] = []
    pos = 0
    n = len(text)
    while pos < n:
        while pos < n and text[pos].isspace():
            pos += 1
        if pos >= n:
            break
        m_react = REACTION_CMD_PATTERN.match(text, pos)
        if m_react:
            tags.append(("emoji", m_react.group(1)))
            pos = m_react.end()
            continue
        m_no_reply = NO_REPLY_CMD_PATTERN.match(text, pos)
        if m_no_reply:
            tags.append(("no_reply", ""))
            pos = m_no_reply.end()
            continue
        break
    return tags, text[pos:]


def parse_message_reaction_commands(
    text: str,
    *,
    allow_emoji: bool,
    allow_no_reply: bool,
) -> ReactionDirective:
    """Parse leading reaction / no-reply commands and strip all such tags."""
    raw = text or ""
    leading_tags, remainder = _parse_leading_tags(raw)

    emoji = ""
    leading_no_reply = False
    for kind, val in leading_tags:
        if kind == "emoji" and allow_emoji and not emoji:
            extracted = extract_single_emoji(val)
            if extracted:
                emoji = extracted
        elif kind == "no_reply":
            leading_no_reply = True

    # Fallback: if the model placed [贴表情：...] slightly later when enabled, capture first valid emoji.
    if allow_emoji and not emoji:
        for match in REACTION_CMD_PATTERN.finditer(raw):
            extracted = extract_single_emoji(match.group(1))
            if extracted:
                emoji = extracted
                break

    has_any_no_reply = leading_no_reply or bool(NO_REPLY_CMD_PATTERN.search(raw))
    cleaned = strip_reaction_commands(remainder if leading_tags else raw)

    # Hard enforcement of autonomous_no_reply:
    # 1. If [不回复] was emitted at the start (or anywhere with no remaining text), drop trailing text.
    # 2. If only [贴表情：emoji] was emitted with no body text at all, treat as emoji-only no-reply.
    no_reply = False
    if allow_no_reply:
        if leading_no_reply or (has_any_no_reply and not cleaned):
            no_reply = True
            cleaned = ""
        elif emoji and not cleaned:
            no_reply = True

    return ReactionDirective(emoji=emoji, no_reply=no_reply, cleaned_text=cleaned)


def build_emoji_reaction_ability_text(user_name: str, *, allow_no_reply: bool = False) -> str:
    extra = "可以搭配正常文字回复使用，也可以搭配 [不回复] 只贴表情不回文字。" if allow_no_reply else "正常回复文字时也可以顺手先贴一个，不影响正文回复。"
    return (
        f"[贴表情：emoji] — 给{user_name}最后一条消息贴一个表情（如 [贴表情：💗]），必须放在输出最开头。"
        f"常态可选，{extra}每次最多一个，且只能是单个标准 emoji，不要写文字描述。"
    )


def build_no_reply_ability_text(user_name: str, *, allow_emoji: bool = False) -> str:
    combo = "（或 [贴表情：emoji][不回复]）" if allow_emoji else ""
    return (
        f"[不回复] — 根据上下文和当下情绪主动选择这次不发文字回复，必须放在输出最开头。"
        f"决定不回复时只输出 [不回复]{combo}，不要输出任何正文、内心旁白或解释。"
        f"适合自然收尾（告别、晚安、汇报去向）、群聊里对方明显只找另一人说话、或赌气冷战不想搭理时。"
    )


def _could_still_be_prefix_tag(buf: str) -> bool:
    """Return True if a non-empty buffer (starting at a bracket) can still become [贴表情...] or [不回复]."""
    if not buf or buf[0] not in _OPEN_BRACKETS:
        return False
    close_ch = _CLOSE_FOR_OPEN[buf[0]]
    inner = buf[1:].lstrip()
    if not inner:
        return True
    if close_ch in inner:
        return False
    for keyword in ("贴表情", "不回复"):
        if keyword.startswith(inner) or inner.startswith(keyword):
            return True
    return False


async def intercept_reaction_stream(
    source: AsyncIterable[Any],
    *,
    allow_emoji: bool,
    allow_no_reply: bool,
    on_emoji: Callable[[str], Any | Awaitable[Any]] | None = None,
):
    """Wrap a model chunk stream to fire leading emoji reactions early and suppress text after [不回复].

    Preserves leading [贴表情：...] / [不回复] tags in yielded chunks so downstream
    KnownCommandStreamFilter hides them from UI/TTS while committed_text retains them.
    """
    from stream_safety import StreamActivity

    buf = ""
    accepted_tags: list[str] = []
    emitted_emoji = False
    done_prefix = False
    suppressed = False

    async def _fire_emoji(emoji_val: str) -> None:
        nonlocal emitted_emoji
        if not emoji_val or emitted_emoji or on_emoji is None:
            return
        emitted_emoji = True
        res = on_emoji(emoji_val)
        if inspect.isawaitable(res):
            await res

    async for chunk in source:
        if isinstance(chunk, StreamActivity):
            yield chunk
            continue
        if not isinstance(chunk, str) or not chunk:
            continue
        if suppressed:
            # Drain upstream cleanly while suppressing all trailing text.
            continue
        if done_prefix:
            yield chunk
            continue

        buf += chunk
        while buf and not done_prefix and not suppressed:
            stripped = buf.lstrip()
            if not stripped:
                # Only whitespace so far; keep waiting for first token.
                if len(buf) > _MAX_PREFIX_BUFFER_CHARS:
                    done_prefix = True
                    yield "".join(accepted_tags) + buf
                    buf = ""
                break

            m_react = REACTION_CMD_PATTERN.match(stripped)
            if m_react:
                tag_raw = m_react.group(0)
                accepted_tags.append(tag_raw)
                if allow_emoji:
                    emoji_val = extract_single_emoji(m_react.group(1))
                    if emoji_val:
                        await _fire_emoji(emoji_val)
                buf = stripped[m_react.end():]
                continue

            m_no_reply = NO_REPLY_CMD_PATTERN.match(stripped)
            if m_no_reply:
                tag_raw = m_no_reply.group(0)
                accepted_tags.append(tag_raw)
                buf = stripped[m_no_reply.end():]
                if allow_no_reply:
                    # Wait briefly? No: if emoji already seen or not, still allow an immediately
                    # following [贴表情：...] in the same buffer before suppressing!
                    rest_stripped = buf.lstrip()
                    m_react_after = REACTION_CMD_PATTERN.match(rest_stripped)
                    if m_react_after:
                        accepted_tags.append(m_react_after.group(0))
                        if allow_emoji:
                            emoji_val = extract_single_emoji(m_react_after.group(1))
                            if emoji_val:
                                await _fire_emoji(emoji_val)
                    suppressed = True
                    buf = ""
                    yield "".join(accepted_tags)
                    break
                continue

            if len(stripped) <= _MAX_PREFIX_BUFFER_CHARS and _could_still_be_prefix_tag(stripped):
                # Incomplete potential leading tag; wait for more chunks.
                buf = stripped
                break

            # First real non-reaction token reached; flush collected tags + clean remainder.
            done_prefix = True
            prefix_str = "".join(accepted_tags)
            remainder = stripped if accepted_tags else buf
            buf = ""
            yield prefix_str + remainder

    # Stream ended while still in prefix buffer.
    if not done_prefix and not suppressed:
        prefix_str = "".join(accepted_tags)
        tail = buf.lstrip() if accepted_tags else buf
        combined = prefix_str + tail
        if combined:
            yield combined


# ── Database storage ──


async def ensure_message_reaction_tables(db) -> None:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS message_reactions (
            scope TEXT NOT NULL,
            msg_id TEXT NOT NULL,
            actor TEXT NOT NULL,
            emoji TEXT NOT NULL,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            PRIMARY KEY (scope, msg_id, actor)
        )
        """
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_message_reactions_lookup "
        "ON message_reactions(scope, msg_id)"
    )
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS message_reads (
            scope TEXT NOT NULL,
            msg_id TEXT NOT NULL,
            actor TEXT NOT NULL,
            read_at REAL NOT NULL,
            silent_skip INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (scope, msg_id, actor)
        )
        """
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_message_reads_lookup "
        "ON message_reads(scope, msg_id)"
    )


def _normalize_scope(scope: str) -> str:
    value = (scope or "").strip().lower()
    return "private" if value in ("private", "aion_private", "conversation") else "chatroom"


def _normalize_actor(actor: str) -> str:
    value = (actor or "").strip().lower()
    if value == "user":
        return "user"
    return "connor" if value == "connor" else "aion"


async def _fetch_state_for_msg(db, scope: str, msg_id: str) -> dict[str, list[dict[str, Any]]]:
    cur_r = await db.execute(
        "SELECT actor, emoji, updated_at FROM message_reactions "
        "WHERE scope=? AND msg_id=? ORDER BY updated_at ASC",
        (scope, msg_id),
    )
    reactions = [
        {"actor": r[0], "emoji": r[1], "updated_at": float(r[2])}
        for r in await cur_r.fetchall()
    ]
    cur_rd = await db.execute(
        "SELECT actor, read_at, silent_skip FROM message_reads "
        "WHERE scope=? AND msg_id=? ORDER BY read_at ASC",
        (scope, msg_id),
    )
    read_receipts = [
        {"actor": r[0], "read_at": float(r[1]), "silent_skip": bool(r[2])}
        for r in await cur_rd.fetchall()
    ]
    return {"reactions": reactions, "read_receipts": read_receipts}


async def upsert_message_reaction(
    scope: str,
    msg_id: str,
    actor: str,
    emoji: str,
    *,
    now: float | None = None,
) -> dict[str, list[dict[str, Any]]]:
    scope = _normalize_scope(scope)
    actor = _normalize_actor(actor)
    clean_emoji = extract_single_emoji(emoji)
    ts = float(time.time() if now is None else now)
    async with get_db() as db:
        await ensure_message_reaction_tables(db)
        if clean_emoji and msg_id:
            await db.execute(
                """
                INSERT INTO message_reactions (scope, msg_id, actor, emoji, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(scope, msg_id, actor)
                DO UPDATE SET emoji=excluded.emoji, updated_at=excluded.updated_at
                """,
                (scope, msg_id, actor, clean_emoji, ts, ts),
            )
            await db.commit()
        return await _fetch_state_for_msg(db, scope, msg_id)


async def record_message_read(
    scope: str,
    msg_id: str,
    actor: str,
    *,
    silent_skip: bool = False,
    now: float | None = None,
) -> dict[str, list[dict[str, Any]]]:
    scope = _normalize_scope(scope)
    actor = _normalize_actor(actor)
    ts = float(time.time() if now is None else now)
    flag = 1 if silent_skip else 0
    async with get_db() as db:
        await ensure_message_reaction_tables(db)
        if msg_id:
            await db.execute(
                """
                INSERT INTO message_reads (scope, msg_id, actor, read_at, silent_skip)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(scope, msg_id, actor)
                DO UPDATE SET read_at=excluded.read_at, silent_skip=excluded.silent_skip
                """,
                (scope, msg_id, actor, ts, flag),
            )
            await db.commit()
        return await _fetch_state_for_msg(db, scope, msg_id)


async def remove_message_reaction(
    scope: str,
    msg_id: str,
    actor: str,
) -> dict[str, list[dict[str, Any]]]:
    scope = _normalize_scope(scope)
    actor = _normalize_actor(actor)
    async with get_db() as db:
        await ensure_message_reaction_tables(db)
        if msg_id:
            await db.execute(
                "DELETE FROM message_reactions WHERE scope=? AND msg_id=? AND actor=?",
                (scope, msg_id, actor),
            )
            await db.commit()
        return await _fetch_state_for_msg(db, scope, msg_id)


async def remove_message_read(
    scope: str,
    msg_id: str,
    actor: str,
) -> dict[str, list[dict[str, Any]]]:
    scope = _normalize_scope(scope)
    actor = _normalize_actor(actor)
    async with get_db() as db:
        await ensure_message_reaction_tables(db)
        if msg_id:
            await db.execute(
                "DELETE FROM message_reads WHERE scope=? AND msg_id=? AND actor=?",
                (scope, msg_id, actor),
            )
            await db.commit()
        return await _fetch_state_for_msg(db, scope, msg_id)


async def clear_message_reactions_and_reads(db, scope: str, msg_ids: list[str]) -> None:
    scope = _normalize_scope(scope)
    clean_ids = [str(mid) for mid in msg_ids if mid]
    if not clean_ids:
        return
    await ensure_message_reaction_tables(db)
    placeholders = ",".join("?" for _ in clean_ids)
    await db.execute(
        f"DELETE FROM message_reactions WHERE scope=? AND msg_id IN ({placeholders})",
        [scope, *clean_ids],
    )
    await db.execute(
        f"DELETE FROM message_reads WHERE scope=? AND msg_id IN ({placeholders})",
        [scope, *clean_ids],
    )


def _is_reactable_message(m: dict[str, Any]) -> bool:
    return bool(
        m.get("id")
        and (
            m.get("role") in ("user", "assistant")
            or m.get("sender") in ("user", "assistant", "aion", "connor")
        )
    )


async def attach_reactions_to_messages(
    db,
    scope: str,
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Populate `reactions` and `read_receipts` on message dicts in place."""
    if not messages:
        return messages
    scope = _normalize_scope(scope)
    ids = [str(m["id"]) for m in messages if _is_reactable_message(m)]
    if not ids:
        return messages

    await ensure_message_reaction_tables(db)
    placeholders = ",".join("?" for _ in ids)
    reactions_by_id: dict[str, list[dict[str, Any]]] = {}
    cur_r = await db.execute(
        f"SELECT msg_id, actor, emoji, updated_at FROM message_reactions "
        f"WHERE scope=? AND msg_id IN ({placeholders}) ORDER BY updated_at ASC",
        [scope, *ids],
    )
    for row in await cur_r.fetchall():
        reactions_by_id.setdefault(str(row[0]), []).append({
            "actor": row[1],
            "emoji": row[2],
            "updated_at": float(row[3]),
        })

    reads_by_id: dict[str, list[dict[str, Any]]] = {}
    cur_rd = await db.execute(
        f"SELECT msg_id, actor, read_at, silent_skip FROM message_reads "
        f"WHERE scope=? AND msg_id IN ({placeholders}) ORDER BY read_at ASC",
        [scope, *ids],
    )
    for row in await cur_rd.fetchall():
        reads_by_id.setdefault(str(row[0]), []).append({
            "actor": row[1],
            "read_at": float(row[2]),
            "silent_skip": bool(row[3]),
        })

    for m in messages:
        if not _is_reactable_message(m):
            continue
        mid = str(m.get("id") or "")
        if mid in reactions_by_id:
            m["reactions"] = reactions_by_id[mid]
        if mid in reads_by_id:
            m["read_receipts"] = reads_by_id[mid]
    return messages


async def attach_reactions_to_timeline(db, timeline_messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Batch-load reactions and read receipts for mixed private/chatroom timeline items."""
    if not timeline_messages:
        return timeline_messages
    private_msgs = [
        m for m in timeline_messages
        if m.get("source") == "private" and _is_reactable_message(m)
    ]
    chatroom_msgs = [
        m for m in timeline_messages
        if m.get("source") in ("group", "connor_1v1") and _is_reactable_message(m)
    ]
    if private_msgs:
        await attach_reactions_to_messages(db, "private", private_msgs)
    if chatroom_msgs:
        await attach_reactions_to_messages(db, "chatroom", chatroom_msgs)
    return timeline_messages


def format_reaction_context_note(
    msg: dict[str, Any],
    *,
    ai_name: str,
    connor_name: str,
    user_name: str = "用户",
) -> str:
    """Format reaction / silent read-no-reply / user stamp metadata for model context."""
    reactions = msg.get("reactions") or []
    reads = msg.get("read_receipts") or []
    if not reactions and not reads:
        return ""

    is_user_msg = msg.get("role") == "user" or msg.get("sender") == "user"
    react_by_actor = {str(r.get("actor")): str(r.get("emoji") or "") for r in reactions if r.get("emoji")}
    silent_by_actor = {str(r.get("actor")): bool(r.get("silent_skip")) for r in reads}

    if not is_user_msg:
        u_label = user_name or "用户"
        emoji = react_by_actor.get("user", "")
        stamped = silent_by_actor.get("user", False)
        if emoji and stamped:
            return f"[{u_label}对这条消息贴了表情 {emoji}，并盖上了「已阅」章，未回复文字]"
        if stamped:
            return f"[{u_label}对这条消息盖上了「已阅」章，未回复文字]"
        if emoji:
            return f"[{u_label}对这条消息贴了表情 {emoji}]"
        return ""

    label_for = {"aion": ai_name or "Aion", "connor": connor_name or "Connor"}
    ordered_actors: list[str] = []
    for actor in ("aion", "connor"):
        if actor in react_by_actor or silent_by_actor.get(actor):
            ordered_actors.append(actor)

    notes: list[str] = []
    for actor in ordered_actors:
        name = label_for.get(actor, actor)
        emoji = react_by_actor.get(actor, "")
        silent = silent_by_actor.get(actor, False)
        if emoji and silent:
            notes.append(f"{name}对这条消息贴了表情 {emoji}，未发文字回复")
        elif emoji:
            notes.append(f"{name}对这条消息贴了表情 {emoji}")
        elif silent:
            notes.append(f"{name}对这条消息已读未回")
    return f"[{'；'.join(notes)}]" if notes else ""


def build_user_read_stamp_notice(
    user_name: str,
    msg_content: str,
    *,
    emoji: str = "",
) -> str:
    """Concise prompt event injected when the user stamps '已阅' on an AI message."""
    excerpt = re.sub(r"\s+", " ", (msg_content or "").strip())
    if len(excerpt) > 60:
        excerpt = excerpt[:60].rstrip() + "…"
    target_part = f"“{excerpt}”" if excerpt else "刚发的那条消息"
    emoji_part = f"（顺手贴了表情 {emoji}）" if emoji else ""
    return (
        f"[已阅通知] {user_name or '用户'}对你发的消息（{target_part}）"
        f"盖上了「已阅」章{emoji_part}，已读不回、没有发文字回复。"
    )


async def broadcast_reaction_update(
    scope: str,
    target_id: str,
    msg_id: str,
    state: dict[str, list[dict[str, Any]]],
    *,
    queue=None,
) -> None:
    """Emit reaction/read state to both active SSE queue (if any) and synced WebSocket."""
    payload = {
        "scope": _normalize_scope(scope),
        "target_id": str(target_id or ""),
        "msg_id": str(msg_id or ""),
        "reactions": list(state.get("reactions") or []),
        "read_receipts": list(state.get("read_receipts") or []),
    }
    if queue is not None:
        await queue.put({"type": "msg_reaction_updated", **payload})
    from sync_events import broadcast_synced
    from ws import manager
    await broadcast_synced(manager, {"type": "msg_reaction_updated", "data": payload})


def latest_user_msg_id(messages: list[dict[str, Any]]) -> str:
    """Return the id of the most recent user message in an ascending list."""
    for m in reversed(messages or []):
        if m.get("role") == "user" or m.get("sender") == "user":
            mid = str(m.get("id") or "")
            if mid:
                return mid
    return ""
