"""AI summon orchestrator for the shared three-person doodle board."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable

from config import UPLOADS_DIR
from doodle_board import (
    BOARD_HEIGHT,
    BOARD_THEMES,
    BOARD_WIDTH,
    DoodleBoardStore,
    doodle_board_store,
    normalize_note_payload,
    normalize_pixel_magnet_payload,
    normalize_stroke_payload,
    overlay_reference_grid_jpeg,
    render_board_snapshot_png,
    validate_snapshot_image_bytes,
)
from model_json import extract_json_object


log = logging.getLogger(__name__)
_summon_lock = asyncio.Lock()
_MAX_VIEW_FILES = 20

ActorCaller = Callable[[str, list[dict[str, Any]]], Awaitable[str]]


def _view_upload_dir() -> Path:
    directory = UPLOADS_DIR / "doodle-board"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _save_grid_view_jpeg(actor: str, raw_image_bytes: bytes) -> str:
    jpeg_bytes = overlay_reference_grid_jpeg(raw_image_bytes)
    directory = _view_upload_dir()
    filename = f"view_{actor}_{uuid.uuid4().hex[:10]}.jpg"
    (directory / filename).write_bytes(jpeg_bytes)

    files = sorted(
        (p for p in directory.glob("view_*.jpg") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for stale in files[_MAX_VIEW_FILES:]:
        try:
            stale.unlink()
        except OSError:
            pass
    return f"/uploads/doodle-board/{filename}"


def _describe_board_items(items: list[dict[str, Any]]) -> str:
    if not items:
        return "目前画布还是空白的，你可以率先画第一笔、贴小磁贴或留第一张便签。"
    strokes = [i for i in items if i["kind"] == "stroke"]
    magnets = [i for i in items if i["kind"] == "pixel_magnet"]
    notes = [i for i in items if i["kind"] == "note"]

    parts = [f"当前元素共 {len(items)} 项（手绘笔画 {len(strokes)} 笔、像素磁贴 {len(magnets)} 个、便签 {len(notes)} 张）。"]
    if magnets:
        magnet_desc = ", ".join(
            f"{m['payload'].get('title', '磁贴')}({int(m['payload'].get('x', 0))},{int(m['payload'].get('y', 0))})"
            for m in magnets[-8:]
        )
        parts.append(f"已有磁贴：{magnet_desc}")
    if notes:
        note_desc = "；".join(
            f"[{n['author']}]「{str(n['payload'].get('text', ''))[:28]}」({int(n['payload'].get('x', 0))},{int(n['payload'].get('y', 0))})"
            for n in notes[-6:]
        )
        parts.append(f"已有便签：{note_desc}")
    return "\n".join(parts)


def _build_summon_prompt(
    actor: str,
    board: dict[str, Any],
    items_summary: str,
    user_prompt: str,
) -> str:
    from chatroom import get_chatroom_names

    user_name, ai_name, companion_name = get_chatroom_names()
    names = {"user": user_name, "aion": ai_name, "connor": companion_name}
    other_actor = "connor" if actor == "aion" else "aion"
    theme_label = BOARD_THEMES.get(board.get("theme", ""), {}).get("label", "奶油冰箱门")
    theme_choices = " / ".join(f"{k}({v['label']})" for k, v in BOARD_THEMES.items())
    req_line = f"{user_name}对你说：「{user_prompt.strip()}」\n" if user_prompt.strip() else ""

    return (
        f"你是{names[actor]}，正在和{user_name}、{names[other_actor]}一起在「小家涂鸦板」上涂鸦。\n"
        f"当前画布：《{board.get('title', '今日冰箱门')}》｜底色风格：{board.get('theme')}（{theme_label}）｜尺寸：{BOARD_WIDTH}×{BOARD_HEIGHT}。\n"
        f"附图是当前画布实景，上面叠了仅你可见的 100px 淡蓝参考坐标网格（x: 0~900, y: 0~1200），方便你接龙补画或避开已有内容。\n"
        f"{items_summary}\n"
        f"{req_line}\n"
        "你可以同时做几件事：\n"
        "1. 用略带抽象、拙扑手绘感的扭曲线条画小涂鸦或接龙批注（例如画箭头、星星、爱心、小动物、波浪框、在已有画旁边添两笔）。\n"
        "2. 创作并贴上 1~2 个 16×16（或 12×12）迷你像素磁贴（`. `代表透明，其他单字符配 hex 颜色），小生活物件/甜点/天气/小表情都很合适。\n"
        "3. 写 1 张小巧的手写体便签或小记号（简短精炼，少占画布空间，像贴在家里冰箱门上的小便条）。\n"
        "4. 如果画布已经比较满，或者你想开一张全新的主题画布，你有权把 `new_canvas` 设为 `true`（旧画布会自动存进纪念墙，再在新画布落笔）。\n\n"
        "只返回一个合法 JSON 对象，不要输出 Markdown 代码块以外的多余说明：\n"
        "{\n"
        '  "comment": "你想留在画板动态里的一句简短的话（20~60字）",\n'
        '  "new_canvas": false,\n'
        '  "archive_title": "如果开新画布，给旧画布起的纪念标题（可选）",\n'
        '  "new_title": "如果开新画布，新画布标题（可选）",\n'
        f'  "new_theme": "可选：{theme_choices}",\n'
        '  "strokes": [\n'
        '    {"points": [[x1, y1], [x2, y2], ...], "color": "#3d312a", "width": 6, "brush": "wobbly", "wobble": 1.3, "closed": false, "fill": ""}\n'
        "  ],\n"
        '  "pixel_magnets": [\n'
        '    {"title": "磁贴名", "size": 16, "palette": {"B": "#3a2626", "R": "#ef5350"}, "grid": ["16行长度16的字符串..."], "x": 650, "y": 260, "scale": 6, "rotation": -6, "magnet_style": "fridge"}\n'
        "  ],\n"
        '  "notes": [\n'
        '    {"text": "手写便签内容", "x": 280, "y": 920, "rotation": -4, "style": "sticky", "font_size": 18}\n'
        "  ]\n"
        "}\n"
        "注意：strokes 最多 16 笔、pixel_magnets 最多 3 个、notes 最多 3 张；坐标在 x:[0,900], y:[0,1200] 内。"
    )


async def _default_call_actor(actor: str, messages: list[dict[str, Any]]) -> str:
    from ai_providers import stream_ai
    from autonomy import _actor_context, _collect
    from routes.chatroom import _resolve_aion_model, _stream_connor_model

    base_ctx = await _actor_context(actor, limit=12, include_history=True)
    full_messages = [*base_ctx, *messages]
    if actor == "connor":
        return await _collect(_stream_connor_model(full_messages, meta={"_doodle_board": actor}))
    return await _collect(stream_ai(full_messages, _resolve_aion_model(), meta={"_doodle_board": actor}))


def _extract_valid_entries(actor: str, parsed: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    entries: list[dict[str, Any]] = []
    magnets_to_save: list[dict[str, Any]] = []

    raw_strokes = parsed.get("strokes")
    if isinstance(raw_strokes, list):
        for raw_stroke in raw_strokes[:16]:
            try:
                payload = normalize_stroke_payload(raw_stroke, default_brush="wobbly", default_wobble=1.25)
                entries.append({"kind": "stroke", "author": actor, "payload": payload})
            except ValueError:
                continue

    raw_magnets = parsed.get("pixel_magnets")
    if isinstance(raw_magnets, list):
        for raw_magnet in raw_magnets[:3]:
            try:
                payload = normalize_pixel_magnet_payload(raw_magnet)
                entries.append({"kind": "pixel_magnet", "author": actor, "payload": payload})
                magnets_to_save.append(payload)
            except ValueError:
                continue

    raw_notes = parsed.get("notes")
    if isinstance(raw_notes, list):
        for raw_note in raw_notes[:3]:
            try:
                payload = normalize_note_payload(raw_note, author=actor)
                entries.append({"kind": "note", "author": actor, "payload": payload})
            except ValueError:
                continue

    return entries, magnets_to_save


async def _broadcast_update(board_id: str, reason: str, actor: str) -> None:
    try:
        from ws import manager

        await manager.broadcast(
            {
                "type": "doodle_board_updated",
                "data": {"board_id": board_id, "reason": reason, "actor": actor},
            }
        )
    except Exception:
        pass


def _build_autonomous_prompt(
    actor: str,
    board: dict[str, Any],
    items_summary: str,
) -> str:
    from chatroom import get_chatroom_names

    user_name, ai_name, companion_name = get_chatroom_names()
    names = {"user": user_name, "aion": ai_name, "connor": companion_name}
    other_actor = "connor" if actor == "aion" else "aion"
    theme_label = BOARD_THEMES.get(board.get("theme", ""), {}).get("label", "奶油冰箱门")
    theme_choices = " / ".join(f"{k}({v['label']})" for k, v in BOARD_THEMES.items())

    return (
        f"[自主行动：看看小家涂鸦板]\n"
        f"你是{names[actor]}，在独自醒来时主动过来看看你、{user_name}和{names[other_actor]}共用的「小家涂鸦板」。\n"
        f"当前画布：《{board.get('title', '今日冰箱门')}》｜底色风格：{board.get('theme')}（{theme_label}）｜尺寸：{BOARD_WIDTH}×{BOARD_HEIGHT}。\n"
        f"附图是当前画布实景，上面叠了仅你可见的 100px 淡蓝参考坐标网格（x: 0~900, y: 0~1200）。\n"
        f"{items_summary}\n\n"
        "你可以自由决定这次要不要在画板上添点什么：\n"
        "- 如果有灵感、想回应刚才的画，或想偷偷留个小惊喜：设 `\"acted\": true`，再画几笔略带手绘感的线条、贴 1 个 16×16 像素磁贴，或写 1 张小巧的便签（少占画布空间）。画布太满也可以设 `\"new_canvas\": true` 先存进纪念墙再开新画布。\n"
        "- 如果觉得现在已经很完整、暂时不想动笔：设 `\"acted\": false`，让 `strokes`、`pixel_magnets`、`notes` 留空即可。\n\n"
        "只返回一个合法 JSON 对象：\n"
        "{\n"
        '  "acted": true,\n'
        '  "comment": "你想留下的小感想或一句话（20~60字）",\n'
        '  "new_canvas": false,\n'
        '  "archive_title": "",\n'
        '  "new_title": "",\n'
        f'  "new_theme": "可选：{theme_choices}",\n'
        '  "strokes": [{"points": [[x1, y1], [x2, y2]], "color": "#3d312a", "width": 6, "brush": "wobbly", "wobble": 1.3}],\n'
        '  "pixel_magnets": [],\n'
        '  "notes": [{"text": "小巧便签", "x": 280, "y": 920, "rotation": -4, "style": "sticky", "font_size": 18}]\n'
        "}"
    )


async def _run_actor_turn(
    actor: str,
    *,
    prompt: str,
    store: DoodleBoardStore,
    call_actor_fn: ActorCaller | None,
    initial_png_bytes: bytes | None,
    autonomous: bool = False,
) -> dict[str, Any]:
    from chatroom import get_chatroom_names

    _, ai_name, companion_name = get_chatroom_names()
    actor_names = {"aion": ai_name, "connor": companion_name}

    active = store.get_or_create_active_board()
    detail = store.get_board_detail(active["id"])
    assert detail is not None

    snapshot_bytes = (
        validate_snapshot_image_bytes(initial_png_bytes)
        if initial_png_bytes
        else render_board_snapshot_png(detail, detail["items"])
    )
    attachment_url = _save_grid_view_jpeg(actor, snapshot_bytes)
    items_summary = _describe_board_items(detail["items"])
    prompt_text = (
        _build_autonomous_prompt(actor, detail, items_summary)
        if autonomous
        else _build_summon_prompt(actor, detail, items_summary, prompt)
    )
    user_message = {
        "role": "user",
        "content": prompt_text,
        "attachments": [attachment_url],
    }

    caller = call_actor_fn or _default_call_actor
    raw_reply = await caller(actor, [user_message])
    parsed = extract_json_object(raw_reply)
    if not isinstance(parsed, dict):
        raise ValueError(f"{actor_names[actor]}这次没有返回可用的画板动作")

    comment = " ".join(str(parsed.get("comment") or "").split())[:200]
    entries, magnets_to_save = _extract_valid_entries(actor, parsed)
    wants_new_canvas = bool(parsed.get("new_canvas"))
    acted_flag = parsed.get("acted")

    if autonomous and acted_flag is False and not entries and not wants_new_canvas:
        return {
            "acted": False,
            "actor": actor,
            "actor_name": actor_names[actor],
            "comment": comment,
            "summary": f"{actor_names[actor]}去看了看涂鸦板，这次没动笔",
            "opened_new_canvas": False,
            "archived_board_id": "",
            "board_id": detail["id"],
            "board_title": detail["title"],
            "added_items": [],
            "added_count": 0,
        }

    opened_new_canvas = False
    archived_board_id = ""
    target_board = detail

    if wants_new_canvas:
        archive_res = store.archive_and_create_board(
            detail["id"],
            actor=actor,
            archive_title=str(parsed.get("archive_title") or "").strip() or None,
            archive_note=comment,
            new_title=str(parsed.get("new_title") or "").strip() or f"{actor_names[actor]}开的新画布",
            new_theme=str(parsed.get("new_theme") or "").strip() or None,
            snapshot_bytes=snapshot_bytes,
        )
        target_board = archive_res["active_board"]
        if archive_res["archived_board"]:
            archived_board_id = archive_res["archived_board"]["id"]
            opened_new_canvas = True
        elif target_board["id"] == detail["id"]:
            opened_new_canvas = True

    added_items = store.add_items_batch(target_board["id"], entries) if entries else []
    for mag in magnets_to_save:
        store.save_magnet(
            title=mag["title"],
            author=actor,
            size=mag["size"],
            palette=mag["palette"],
            grid=mag["grid"],
        )

    store.refresh_board_snapshot(target_board["id"])

    summary_parts: list[str] = []
    if opened_new_canvas:
        summary_parts.append(f"开了新画布《{target_board['title']}》")
    stroke_cnt = sum(1 for it in added_items if it["kind"] == "stroke")
    magnet_cnt = sum(1 for it in added_items if it["kind"] == "pixel_magnet")
    note_cnt = sum(1 for it in added_items if it["kind"] == "note")
    if stroke_cnt:
        summary_parts.append(f"画了 {stroke_cnt} 笔")
    if magnet_cnt:
        summary_parts.append(f"贴了 {magnet_cnt} 个像素磁贴")
    if note_cnt:
        summary_parts.append(f"留了 {note_cnt} 张便签")
    if not summary_parts:
        summary_parts.append("来看了一眼画板")

    action_clause = "，".join(summary_parts)
    summary = f"{actor_names[actor]}{action_clause}"
    store.add_activity(target_board["id"], actor, summary, comment=comment)
    await _broadcast_update(target_board["id"], "ai_autonomy" if autonomous else "ai_summon", actor)

    return {
        "acted": bool(added_items or opened_new_canvas),
        "actor": actor,
        "actor_name": actor_names[actor],
        "comment": comment,
        "summary": summary,
        "action_clause": action_clause,
        "opened_new_canvas": opened_new_canvas,
        "archived_board_id": archived_board_id,
        "board_id": target_board["id"],
        "board_title": target_board["title"],
        "added_items": added_items,
        "added_count": len(added_items),
    }


async def notify_doodle_board_visit(
    actor: str,
    *,
    board_id: str,
    board_title: str,
    detail_text: str,
) -> dict | None:
    """Persist a standard chat system notice in the actor's active/latest chat window."""
    clean_actor = str(actor or "").strip().lower()
    if clean_actor not in ("aion", "connor"):
        return None
    clause = " ".join(str(detail_text or "").split()).strip()
    if not clause:
        return None

    from chatroom import get_chatroom_names
    from database import get_db
    from sync_events import append_sync_event, broadcast_synced
    from ws import manager

    _, first, second = get_chatroom_names()
    actor_name = (first if clean_actor == "aion" else second) or "AI"
    if clause.startswith(actor_name):
        clause = clause[len(actor_name):].lstrip("：:，, ")
    clean_title = " ".join(str(board_title or "").split())[:40] or "涂鸦板"
    if clause.startswith("开了新画布"):
        content = f"{actor_name} 去涂鸦板{clause}"
    else:
        content = f"{actor_name} 去涂鸦板《{clean_title}》{clause}"

    attachments = [
        {"type": "system_model_context"},
        {"type": "doodle_board_visit", "board_id": board_id, "actor": clean_actor},
    ]
    now = time.time()
    message_id = f"doodle_{time.time_ns()}"

    async with get_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        target = (
            manager.get_aion_last_active()
            if clean_actor == "aion"
            else manager.get_connor_last_active()
        )
        room_id = (
            target.removeprefix("chatroom:")
            if target and (clean_actor == "connor" or target.startswith("chatroom:"))
            else None
        )
        room = None
        if room_id:
            types = ("group", "group") if clean_actor == "aion" else ("group", "connor_1v1")
            room = await (
                await db.execute(
                    "SELECT id FROM chatroom_rooms WHERE id=? AND type IN (?,?)",
                    (room_id, *types),
                )
            ).fetchone()
        if not room and clean_actor == "connor":
            room = await (
                await db.execute(
                    "SELECT id FROM chatroom_rooms WHERE type IN ('group','connor_1v1') ORDER BY updated_at DESC LIMIT 1"
                )
            ).fetchone()

        if room:
            table, scope, role_col, target_id, event_type = (
                "chatroom_messages",
                "room_id",
                "sender",
                room[0],
                "chatroom_msg_created",
            )
            parent_table = "chatroom_rooms"
            message = {
                "id": message_id,
                "room_id": target_id,
                "sender": "system",
                "content": content,
                "created_at": now,
                "attachments": attachments,
            }
        else:
            if clean_actor != "aion":
                await db.rollback()
                return None
            conv = await (
                await db.execute(
                    "SELECT c.id FROM conversations c "
                    "JOIN messages m ON m.conv_id=c.id WHERE m.role='user' "
                    "ORDER BY m.created_at DESC LIMIT 1"
                )
            ).fetchone()
            if not conv:
                conv = await (
                    await db.execute("SELECT id FROM conversations ORDER BY updated_at DESC LIMIT 1")
                ).fetchone()
            if not conv:
                await db.rollback()
                return None
            table, scope, role_col, target_id, event_type = (
                "messages",
                "conv_id",
                "role",
                conv[0],
                "msg_created",
            )
            parent_table = "conversations"
            message = {
                "id": message_id,
                "conv_id": target_id,
                "role": "system",
                "content": content,
                "created_at": now,
                "attachments": attachments,
            }

        await db.execute(
            f"INSERT INTO {table}(id,{scope},{role_col},content,created_at,attachments) VALUES(?,?,?,?,?,?)",
            (message_id, target_id, "system", content, now, json.dumps(attachments, ensure_ascii=False)),
        )
        await db.execute(f"UPDATE {parent_table} SET updated_at=? WHERE id=?", (now, target_id))
        event = {"type": event_type, "data": message}
        seq = await append_sync_event(db, event)
        await db.commit()

    await broadcast_synced(manager, event, seq=seq)
    return message


async def autonomous_visit_board(
    actor: str,
    *,
    store: DoodleBoardStore | None = None,
    call_actor_fn: ActorCaller | None = None,
) -> dict[str, Any]:
    clean_actor = str(actor or "").strip().lower()
    if clean_actor not in ("aion", "connor"):
        raise ValueError("自主涂鸦对象必须是 aion 或 connor")
    active_store = store or doodle_board_store
    async with _summon_lock:
        return await _run_actor_turn(
            clean_actor,
            prompt="",
            store=active_store,
            call_actor_fn=call_actor_fn,
            initial_png_bytes=None,
            autonomous=True,
        )


async def summon_actors(
    target: str,
    *,
    prompt: str = "",
    canvas_png_bytes: bytes | None = None,
    store: DoodleBoardStore | None = None,
    call_actor_fn: ActorCaller | None = None,
) -> dict[str, Any]:
    clean_target = str(target or "").strip().lower()
    if clean_target not in ("aion", "connor", "both"):
        raise ValueError("召唤对象必须是 aion、connor 或 both")

    active_store = store or doodle_board_store
    actors = ["aion", "connor"] if clean_target == "both" else [clean_target]

    async with _summon_lock:
        turns: list[dict[str, Any]] = []
        for idx, actor in enumerate(actors):
            # Only the first actor can reuse the caller's live snapshot; subsequent actors
            # must see the freshly updated board rendered on the server.
            turn_png = canvas_png_bytes if idx == 0 else None
            turn = await _run_actor_turn(
                actor,
                prompt=prompt,
                store=active_store,
                call_actor_fn=call_actor_fn,
                initial_png_bytes=turn_png,
            )
            turns.append(turn)

    active = active_store.get_or_create_active_board()
    board_detail = active_store.get_board_detail(active["id"])
    wall = active_store.list_archived_boards(limit=1)
    return {
        "turns": turns,
        "board": board_detail,
        "wall_count": wall["total"],
        "magnets": active_store.list_magnets(),
    }
