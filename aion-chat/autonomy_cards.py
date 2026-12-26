"""Compact chat cards for autonomous activities, with durable delivery and model context."""

from __future__ import annotations

import json
import re
import time
from typing import Any

from active_window_state import last_user_private_conversation
from database import get_db
from link_preview import strip_urls_for_message
from sync_events import append_sync_event, broadcast_synced
from ws import manager

CARD_TYPE = "autonomy_activity_card"
VALID_ACTORS = frozenset({"aion", "connor"})
VALID_ACTIONS = frozenset({"web_roam", "book_read", "album_browse", "doodle_board"})
_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9_-]+")
_BOOK_ANNOTATIONS_RE = re.compile(r"(?:\r?\n|^)随手批注[：:][\s\S]*$")
CONTEXT_BODY_LIMIT = 600

_ACTION_META = {
    "web_roam": {
        "badge": "网上冲浪",
        "page_url": "/family-dynamics",
        "page_label": "去私人空间看看",
    },
    "book_read": {
        "badge": "陪伴阅读",
        "page_url": "/reading",
        "page_label": "去陪伴阅读看看",
    },
    "album_browse": {
        "badge": "翻看相册",
        "page_url": "/album",
        "page_label": "去家庭相册看看",
    },
    "doodle_board": {
        "badge": "小家涂鸦板",
        "page_url": "/doodle-board",
        "page_label": "去小家涂鸦板看看",
    },
}


def _clip(value: Any, limit: int) -> str:
    text = str(value or "").strip()
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)].rstrip() + "…"


def _clean_line(value: Any, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return _clip(text, limit)


def _safe_id(raw: Any, fallback_prefix: str = "card") -> str:
    cleaned = _SAFE_ID_RE.sub("_", str(raw or "")).strip("_-")
    if not cleaned:
        cleaned = f"{fallback_prefix}_{time.time_ns()}"
    return cleaned[:96]


def _safe_local_image(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw or ".." in raw or "//" in raw:
        return ""
    if raw.startswith("/uploads/") or raw.startswith("/api/doodle-board/snapshots/"):
        return raw
    return ""


def _safe_images(values: Any, limit: int = 2) -> list[str]:
    result: list[str] = []
    for item in values or []:
        url = _safe_local_image(item)
        if url and url not in result:
            result.append(url)
        if len(result) >= limit:
            break
    return result


def _safe_texts(values: Any, *, count: int, length: int) -> list[str]:
    result: list[str] = []
    for item in values or []:
        text = _clean_line(item, length)
        if text and text not in result:
            result.append(text)
        if len(result) >= count:
            break
    return result


def _safe_sources(values: Any, limit: int = 3) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in values or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not (url.startswith("http://") or url.startswith("https://")) or url in seen:
            continue
        seen.add(url)
        title = _clean_line(item.get("title"), 120) or "相关链接"
        result.append({"title": title, "url": url[:800]})
        if len(result) >= limit:
            break
    return result


def _base_card(
    *,
    action: str,
    actor: str,
    actor_name: str,
    card_id: str,
    title: str,
    subtitle: str = "",
    body: str = "",
    excerpt: str = "",
    tags: Any = None,
    images: Any = None,
    trace: Any = None,
    sources: Any = None,
    niche_card_id: str = "",
) -> dict[str, Any]:
    meta = _ACTION_META[action]
    clean_body = _clip(body, 2400)
    clean_excerpt = _clean_line(excerpt or clean_body, 140)
    return {
        "type": CARD_TYPE,
        "card_id": _safe_id(card_id, fallback_prefix=action),
        "action": action,
        "actor": actor,
        "actor_name": _clean_line(actor_name, 40) or actor,
        "badge": meta["badge"],
        "title": _clean_line(title, 120) or meta["badge"],
        "subtitle": _clean_line(subtitle, 120),
        "excerpt": clean_excerpt,
        "body": clean_body,
        "tags": _safe_texts(tags, count=3, length=24),
        "images": _safe_images(images, limit=2),
        "trace": _safe_texts(trace, count=3, length=180),
        "sources": _safe_sources(sources, limit=3),
        "page_url": meta["page_url"],
        "page_label": meta["page_label"],
        "niche_card_id": str(niche_card_id or "").strip()[:120],
    }


def build_web_roam_card(
    actor: str,
    actor_name: str,
    *,
    session_id: str,
    card: dict | None,
    trace: list[str] | None = None,
) -> dict[str, Any] | None:
    if actor not in VALID_ACTORS or not isinstance(card, dict):
        return None
    title = str(card.get("title") or "").strip()
    reflection = str(card.get("reflection") or "").strip()
    photo_path = str(card.get("photo_path") or "").strip()
    if not (reflection or photo_path or title):
        return None
    card_trace = card.get("action_trace") or trace or []
    tags = card.get("tags") or []
    subtitle = ""
    if tags:
        subtitle = " · ".join(f"#{_clean_line(t, 20)}" for t in list(tags)[:3] if str(t).strip())
    elif card_trace:
        subtitle = _clean_line(card_trace[0], 100)
    card_id = str(card.get("id") or session_id or "").strip()
    return _base_card(
        action="web_roam",
        actor=actor,
        actor_name=actor_name,
        card_id=card_id,
        title=title or "网上冲浪小记",
        subtitle=subtitle,
        body=reflection,
        tags=tags,
        images=[photo_path] if photo_path else [],
        trace=card_trace,
        sources=card.get("sources") or [],
        niche_card_id=str(card.get("id") or ""),
    )


def build_book_read_card(
    actor: str,
    actor_name: str,
    *,
    session_id: str,
    reading: dict | None,
) -> dict[str, Any] | None:
    if actor not in VALID_ACTORS or not isinstance(reading, dict):
        return None
    title = str(reading.get("title") or "").strip()
    summary = str(reading.get("summary") or "").strip()
    if not title or not summary:
        return None
    chapter = str(reading.get("chapter") or "").strip()
    try:
        seg_index = int(reading.get("index", 0)) + 1
    except (TypeError, ValueError):
        seg_index = 1
    try:
        seg_total = max(seg_index, int(reading.get("total", 1)))
    except (TypeError, ValueError):
        seg_total = seg_index
    subtitle_parts = [p for p in (chapter, f"第{seg_index}/{seg_total}段") if p]
    body_parts = [summary]
    annotations = reading.get("annotations") or []
    clean_annos = [_clean_line(a, 240) for a in annotations if _clean_line(a, 240)][:3]
    if clean_annos:
        body_parts.append("随手批注：\n" + "\n".join(f"• {a}" for a in clean_annos))
    return _base_card(
        action="book_read",
        actor=actor,
        actor_name=actor_name,
        card_id=session_id,
        title=f"《{title}》",
        subtitle=" · ".join(subtitle_parts),
        excerpt=summary,
        body="\n\n".join(body_parts),
    )


def build_album_browse_card(
    actor: str,
    actor_name: str,
    *,
    session_id: str,
    photos: list[dict] | None,
    reflection: str,
    niche_card_id: str = "",
) -> dict[str, Any] | None:
    if actor not in VALID_ACTORS:
        return None
    clean_photos = [p for p in (photos or []) if isinstance(p, dict) and p.get("url")]
    clean_reflection = str(reflection or "").strip()
    if not clean_photos or not clean_reflection:
        return None
    labels: list[str] = []
    for photo in clean_photos[:2]:
        label = str(photo.get("title") or photo.get("taken_on") or "").strip()
        if label:
            labels.append(_clean_line(label, 30))
    return _base_card(
        action="album_browse",
        actor=actor,
        actor_name=actor_name,
        card_id=niche_card_id or session_id,
        title=f"翻看了 {len(clean_photos)} 张家庭照片",
        subtitle=" · ".join(labels),
        body=clean_reflection,
        images=[p.get("url") for p in clean_photos[:2]],
        niche_card_id=niche_card_id,
    )


def build_doodle_board_card(
    actor: str,
    actor_name: str,
    *,
    session_id: str,
    result: dict | None,
) -> dict[str, Any] | None:
    if actor not in VALID_ACTORS or not isinstance(result, dict):
        return None
    if not result.get("acted"):
        return None
    summary = str(result.get("summary") or f"{actor_name}在涂鸦板留下了新痕迹").strip()
    board_title = str(result.get("board_title") or "小家涂鸦板").strip()
    comment = str(result.get("comment") or "").strip()
    action_clause = str(result.get("action_clause") or "").strip()
    note_texts: list[str] = []
    magnet_titles: list[str] = []
    for item in result.get("added_items") or []:
        if not isinstance(item, dict):
            continue
        payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
        if item.get("kind") == "note":
            text = _clean_line(payload.get("text"), 160)
            if text:
                note_texts.append(text)
        elif item.get("kind") == "pixel_magnet":
            title = _clean_line(payload.get("title"), 40)
            if title:
                magnet_titles.append(title)
    body_parts: list[str] = []
    if comment:
        body_parts.append(comment)
    elif action_clause:
        body_parts.append(action_clause)
    if note_texts:
        body_parts.append("便签：" + "；".join(note_texts[:3]))
    if magnet_titles:
        body_parts.append("像素磁贴：" + "、".join(magnet_titles[:3]))
    snapshot_url = str(result.get("snapshot_url") or "").strip()
    return _base_card(
        action="doodle_board",
        actor=actor,
        actor_name=actor_name,
        card_id=session_id,
        title=summary,
        subtitle=f"画布《{board_title}》",
        excerpt=comment or action_clause or summary,
        body="\n".join(body_parts),
        images=[snapshot_url] if snapshot_url else [],
    )


def default_notice_text(actor_name: str, card: dict[str, Any]) -> str:
    action = str(card.get("action") or "")
    name = _clean_line(actor_name or card.get("actor_name") or "AI", 40)
    if action == "web_roam":
        return f"{name} 去网上冲浪回来，带回了一张小记"
    if action == "book_read":
        return f"{name} 刚读完一段书，留了张阅读小记"
    if action == "album_browse":
        return f"{name} 翻看了家庭相册，记下一点感想"
    if action == "doodle_board":
        return f"{name} 刚去小家涂鸦板留了新画"
    return f"{name} 留了一张小记"


def _get_chatroom_names():
    from chatroom import get_chatroom_names
    return get_chatroom_names()


async def deliver_autonomy_card(
    actor: str,
    card: dict[str, Any] | None,
    *,
    notice_text: str = "",
    message_id: str | None = None,
) -> dict[str, Any] | None:
    """Persist a silent system card preferring the latest group room."""
    if actor not in VALID_ACTORS or not isinstance(card, dict) or card.get("type") != CARD_TYPE:
        return None
    card_id = _safe_id(card.get("card_id"), fallback_prefix=actor)
    msg_id = str(message_id or f"autocard_{card_id}").strip()
    if not msg_id:
        return None

    _, first_name, second_name = _get_chatroom_names()
    actor_name = (first_name if actor == "aion" else second_name) or card.get("actor_name") or "AI"
    content = str(notice_text or "").strip() or default_notice_text(actor_name, card)
    attachments = [card, {"type": "system_model_context"}]
    now = time.time()

    event = None
    seq = None
    message: dict[str, Any] | None = None

    async with get_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        for table in ("messages", "chatroom_messages"):
            if await (await db.execute(f"SELECT 1 FROM {table} WHERE id=?", (msg_id,))).fetchone():
                return None

        # Prefer the latest group room so both actors and the user can see and discuss the card.
        room = await (
            await db.execute(
                "SELECT id FROM chatroom_rooms WHERE type='group' ORDER BY updated_at DESC LIMIT 1"
            )
        ).fetchone()
        if not room and actor == "connor":
            target = manager.get_connor_last_active() or ""
            room_id = target.removeprefix("chatroom:") if target else ""
            if room_id:
                room = await (
                    await db.execute(
                        "SELECT id FROM chatroom_rooms WHERE id=? AND type IN ('group','connor_1v1')",
                        (room_id,),
                    )
                ).fetchone()
            if not room:
                room = await (
                    await db.execute(
                        "SELECT id FROM chatroom_rooms WHERE type IN ('group','connor_1v1') ORDER BY updated_at DESC LIMIT 1"
                    )
                ).fetchone()

        if room:
            target_id = room[0]
            table, scope, role_col, event_type, parent_table = (
                "chatroom_messages", "room_id", "sender", "chatroom_msg_created", "chatroom_rooms"
            )
            message = {
                "id": msg_id,
                "room_id": target_id,
                "sender": "system",
                "content": content,
                "created_at": now,
                "attachments": attachments,
            }
        else:
            if actor != "aion":
                return None
            conv = None
            try:
                conv = await last_user_private_conversation(db)
            except Exception:
                conv = None
            if not conv:
                conv = await (
                    await db.execute(
                        """SELECT c.id FROM conversations c
                        JOIN messages m ON m.conv_id=c.id WHERE m.role='user'
                        ORDER BY m.created_at DESC LIMIT 1"""
                    )
                ).fetchone()
            if not conv:
                conv = await (
                    await db.execute("SELECT id FROM conversations ORDER BY updated_at DESC LIMIT 1")
                ).fetchone()
            if not conv:
                return None
            target_id = conv["id"] if hasattr(conv, "keys") else conv[0]
            table, scope, role_col, event_type, parent_table = (
                "messages", "conv_id", "role", "msg_created", "conversations"
            )
            message = {
                "id": msg_id,
                "conv_id": target_id,
                "role": "system",
                "content": content,
                "created_at": now,
                "attachments": attachments,
            }

        await db.execute(
            f"INSERT INTO {table}(id,{scope},{role_col},content,created_at,attachments) VALUES(?,?,?,?,?,?)",
            (msg_id, target_id, "system", content, now, json.dumps(attachments, ensure_ascii=False)),
        )
        await db.execute(f"UPDATE {parent_table} SET updated_at=? WHERE id=?", (now, target_id))
        event = {"type": event_type, "data": message}
        seq = await append_sync_event(db, event)
        await db.commit()

    await broadcast_synced(manager, event, seq=seq)
    return message


def activity_card(attachments: Any) -> dict[str, Any] | None:
    if not isinstance(attachments, list):
        return None
    for item in attachments:
        if isinstance(item, dict) and item.get("type") == CARD_TYPE:
            return item
    return None


def render_activity_card_context(card: dict[str, Any], names: dict[str, str] | None = None) -> str:
    actor = str(card.get("actor") or "")
    actor_name = (names or {}).get(actor) or str(card.get("actor_name") or "AI")
    badge = str(card.get("badge") or "自主行动")
    title = _clean_line(strip_urls_for_message(str(card.get("title") or "")), 120) or badge
    subtitle = _clean_line(strip_urls_for_message(str(card.get("subtitle") or "")), 120)
    if card.get("action") == "web_roam" and subtitle.startswith("搜索了「"):
        subtitle = ""
    raw_body = str(card.get("body") or card.get("excerpt") or "")
    if card.get("action") == "book_read":
        raw_body = _BOOK_ANNOTATIONS_RE.sub("", raw_body).strip()
    body = _clip(strip_urls_for_message(raw_body), CONTEXT_BODY_LIMIT)
    lines = [f"[{badge}卡片] {actor_name}：{title}" + (f"（{subtitle}）" if subtitle else "")]
    if body:
        lines.append(body)
    return "\n".join(lines)
