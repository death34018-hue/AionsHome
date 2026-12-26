from toy_profiles import allow_legacy as allow_legacy_toy, state as toy_selection_state
"""
聊天核心路由：对话 CRUD、消息 CRUD、send_message、regenerate
"""

import json, time, asyncio, re, shutil
from datetime import datetime
from dataclasses import replace
from pathlib import Path
from urllib.parse import unquote, urlparse

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from typing import Optional, List, Any

from config import DEFAULT_MODEL, MODELS, load_worldbook, SETTINGS, UPLOADS_DIR, ALBUM_IMAGES_DIR, CODEX_UPLOADS_DIR, PUBLIC_DIR, resolve_model_key, resolve_model_transport_mode
from capabilities import is_capability_enabled
from message_reactions import (
    AUTONOMOUS_NO_REPLY_CAPABILITY_KEY,
    EMOJI_REACTION_CAPABILITY_KEY,
    attach_reactions_to_messages,
    broadcast_reaction_update,
    build_user_read_stamp_notice,
    clear_message_reactions_and_reads,
    extract_single_emoji,
    intercept_reaction_stream,
    latest_user_msg_id,
    parse_message_reaction_commands,
    record_message_read,
    remove_message_reaction,
    remove_message_read,
    upsert_message_reaction,
)
from database import get_db
from ws import manager
from chatroom import pick_random_model_from_pool
from system_logs import emit_chat_debug


def _resolve_private_chat_model(fixed_model: str | None, *, allow_random: bool = True) -> tuple[str, bool]:
    resolved_fixed = resolve_model_key(fixed_model)
    if allow_random:
        picked = pick_random_model_from_pool("aion", available_models=MODELS)
        if picked:
            return resolve_model_key(picked), True
    return resolved_fixed, False


async def _insert_private_assistant_message(db, *, msg_id: str, conv_id: str, content: str, created_at: float, attachments_json: str, reasoning_content: str, model_key: str = "") -> None:
    col_cur = await db.execute("PRAGMA table_info(messages)")
    cols = {r[1] for r in await col_cur.fetchall()}
    if "model_key" in cols:
        await db.execute(
            "INSERT INTO messages (id, conv_id, role, content, created_at, attachments, reasoning_content, model_key) VALUES (?,?,?,?,?,?,?,?)",
            (msg_id, conv_id, "assistant", content, created_at, attachments_json, reasoning_content, model_key or ""),
        )
    else:
        await db.execute(
            "INSERT INTO messages (id, conv_id, role, content, created_at, attachments, reasoning_content) VALUES (?,?,?,?,?,?,?)",
            (msg_id, conv_id, "assistant", content, created_at, attachments_json, reasoning_content),
        )
from reply_timing import model_started
from generation_control import (current_generation, cancellable, cancel_generation, generation_status, GenerationQueue, spawn_generation_task, stream_generation_queue)
from cancelled_reply import save_cancelled_replies
from active_window_state import record_aion_private_active
from ai_providers import stream_ai, CLI_STATUS_PREFIX, with_current_device_context, model_chat_idle_timeout
from chat_web_cards import chat_stream as kitchen_stream, finish_reply as finish_kitchen_reply
from memory import recall_memories, instant_digest, fetch_source_details, build_surfacing_memories, get_embedding, _pack_embedding, format_recalled_memories_for_prompt
from camera import cam, CAM_CHECK_CMD, perform_cam_check, build_monitor_alert_data
from activity import get_activity_summary_for_prompt, get_user_dynamics_for_prompt
from message_dedup import build_message_dedupe_key, reserve_message_ingress
from routes.files import export_conversation
from book import ReadingContextRef, load_reading_selection_context
from routes.music import MUSIC_CMD_PATTERN
from music_station import record_music_request
from song_gen import SONG_CMD_PATTERN, clean_song_visible_reply
from stream_reply import resolve_stream_failure
from widget_control import process_widget_control_commands
from stream_safety import (
    CHAT_STREAM_POLICY,
    StreamActivity,
    StreamSafetyResult,
    consume_safe_stream,
)
from safe_live_stream import consume_safe_live_stream
from realtime_stream_transport import consume_realtime_transport
from tts import TTSStreamer
from wechat_bridge import (
    dispatch_wechat_message,
    process_wechat_outbound_commands,
    record_wechat_route,
)
from band_commands import process_band_vibration, with_band_vibration_attachment
from hug_pillow_commands import process_hug_pillow_commands
from capabilities import process_pat_commands
from game_invites import process_game_invites
from chat_ambience import process_ambience_commands
from desktop_presence import process_desktop_commands, maybe_play_desktop_music
from agy_handoff import process_agy_handoff_commands
from compositions import process_compositions
from rps import process_rps_commands, notification_message, attach_to_message, validate_send, reply_round_id
from app_supervision_ai import (
    queue_app_supervision_reply_command,
    broadcast_app_supervision_command,
)
from capabilities import is_capability_enabled
from intimacy_skill import (
    build_play_prompt,
    get_card_preview as get_intimacy_preview,
    get_state as get_intimacy_state,
    set_enabled as set_intimacy_enabled,
    start_session as start_intimacy_session,
)
from active_memory_search import (
    continue_memory_search,
    MemorySearchRequest,
    extract_memory_search_requests,
    format_memory_search_context,
    search_actor_memories,
)

MOMENT_CMD_PATTERN = re.compile(r'\[MOMENT:(.+?)(?:\|(true|false))?\]')
MEMORY_CMD_PATTERN = re.compile(
    r'\[\s*M[\u200b\u200c\u200d\ufeff]*E[\u200b\u200c\u200d\ufeff]*M[\u200b\u200c\u200d\ufeff]*O[\u200b\u200c\u200d\ufeff]*R[\u200b\u200c\u200d\ufeff]*Y\s*[：:]\s*([^\]]+)\]',
    re.IGNORECASE,
)
ACTIVITY_CHECK_PATTERN = re.compile(r'\[查看动态:(\d+)\]')
SELFIE_CMD_PATTERN = re.compile(r'\[SELFIE:\s*([^\]]+)\]')
DRAW_CMD_PATTERN = re.compile(r'\[DRAW:\s*([^\]]+)\]')
TRANSFER_CMD_PATTERN = re.compile(r'\[转账[：:]\s*(-?\d+(?:\.\d+)?)\s*元\]')


def _private_memory_search_requests(text: str) -> list[MemorySearchRequest]:
    """Return memory requests even when the model adds a natural preface."""
    _cleaned, requests = extract_memory_search_requests(
        text, enabled=is_capability_enabled("memory_search")
    )
    return requests


def _private_memory_search_parse(
    text: str,
) -> tuple[str, list[MemorySearchRequest]]:
    return extract_memory_search_requests(
        text, enabled=is_capability_enabled("memory_search")
    )

# ── 活跃生成任务（用于 abort 取消） ──
active_generations: dict[str, asyncio.Event] = {}  # conv_id → cancel_event
VIDEO_CALL_CMD = '[视频电话]'
THEATER_STAT_PATTERN = re.compile(r'\[剧场属性[：:]([^\s]+)\s*([+\-＋－]\d+)\]')
THEATER_ITEM_PATTERN = re.compile(r'\[剧场道具[：:]([^\]]+)\]')

# 允许进入上下文的 system 消息关键词（点歌、查看监控、查看动态）
_SYSTEM_MSG_CONTEXT_KEYWORDS = ('查看了监控', '搜索了', '点歌', '点了一首', '推荐了', '查看了动态', '视频通话', '本条为微信消息')
from context_builder import (
    fetch_merged_timeline, render_merged_timeline, with_family_dynamics, build_health_summary,
    build_ability_block, split_ability_block, WISH_CMD_PATTERN, _build_recall_query, strip_tool_commands,
    BAND_VIBRATE_CMD_PATTERN, collect_user_reference_images, append_message_meta,
)
from music import search_songs, get_audio_url
from schedule import (
    ALARM_CMD, MONITOR_CMD, REMINDER_CMD, SCHEDULE_DEL_CMD, SCHEDULE_LIST_CMD,
    process_schedule_commands,
)
from mcp_client import mcp_manager
from luckin import (
    LuckinOrderError,
    handle_luckin_commands,
    luckin_payment_attachments,
    query_luckin_order_detail,
)
from link_preview import build_link_preview_attachments, strip_urls_for_message
from web_search import (
    WEB_EXTRACT_CMD_PATTERN,
    WEB_SEARCH_CMD_PATTERN,
    WebCommandStreamFilter,
    clean_web_command_text,
    format_web_system_message,
    run_web_commands,
)
from lounge_visit_commands import (
    LoungeVisitCommandStreamFilter,
    handle_lounge_visit_commands,
    is_chat_visit_friend_allowed,
)


def _process_voice_attachments_in_history(history: list, keep_idx: int = -1):
    """处理历史消息中的语音/视频附件：
    - 所有语音/视频消息的转写文本注入 content
    - keep_idx 位置的消息保留媒体 URL（-1 表示最新一条用户消息）
    - 其他消息移除所有附件
    """
    if keep_idx < 0:
        for i in range(len(history) - 1, -1, -1):
            if history[i].get("role") == "user":
                keep_idx = i
                break
    for i, msg in enumerate(history):
        atts = msg.get("attachments", [])
        if not atts:
            if i != keep_idx:
                msg["attachments"] = []
            continue
        is_kept = (i == keep_idx)
        media_transcripts = []
        non_media_atts = []
        for att in atts:
            if isinstance(att, dict) and att.get("type") == "voice":
                transcript = att.get("transcript", "")
                if transcript:
                    media_transcripts.append(f"[语音消息] {transcript}")
                if is_kept:
                    non_media_atts.append(att)  # Preserve voice type for WebM/MP4 audio containers.
            elif isinstance(att, dict) and att.get("type") == "video_clip":
                transcript = att.get("transcript", "")
                if transcript:
                    media_transcripts.append(f"[视频通话] {transcript}")
                if is_kept:
                    non_media_atts.append(att.get("url", ""))
            else:
                non_media_atts.append(att)
        if media_transcripts:
            vt = "\n".join(media_transcripts)
            orig = msg["content"].strip() if msg["content"] else ""
            msg["content"] = vt + (f"\n{orig}" if orig else "")
        msg["attachments"] = non_media_atts


async def _insert_private_ability_block(
    history: list,
    cap_idx: int,
    inject_offset: int,
    *,
    user_name: str,
    ai_name: str,
    model_key: str,
    whisper_mode: bool = False,
    conv_id: str = "",
    excluded_capabilities: set[str] | None = None,
) -> int:
    ability_block = await build_ability_block(
        user_name,
        whisper_mode=whisper_mode,
        model_key=model_key,
        profile_query=next((m.get('content', '') for m in reversed(history)
                            if m.get('role') == 'user' and m.get('_timeline_source') != 'peer_dm'), ''),
        include_kitchen=True,
        include_web_cards=True,
        excluded_capabilities=excluded_capabilities,
    )
    static_ability, dynamic_ability = split_ability_block(ability_block)
    if static_ability:
        history.insert(cap_idx + inject_offset, {"role": "user", "content": static_ability})
        history.insert(cap_idx + inject_offset + 1, {"role": "assistant", "content": "好的，需要时我会使用这些指令。"})
        inject_offset += 2

    if conv_id:
        play_prompt = build_play_prompt(
            "private",
            conv_id,
            "private",
            actor="aion",
            user_name=user_name,
            actor_names=(ai_name, ""),
        )
        if play_prompt:
            history.insert(cap_idx + inject_offset, {"role": "user", "content": play_prompt})
            history.insert(
                cap_idx + inject_offset + 1,
                {"role": "assistant", "content": "收到，我会顺着当前上下文自然发挥。"},
            )
            inject_offset += 2

    if dynamic_ability:
        history.insert(cap_idx + inject_offset, {"role": "user", "content": f"[当前实时状态]\n{dynamic_ability}"})
        history.insert(cap_idx + inject_offset + 1, {"role": "assistant", "content": "收到，我会留意当前状态。"})
        inject_offset += 2

    before_count = len(history)
    history[:] = with_current_device_context(
        history,
        insert_at=cap_idx + inject_offset,
        add_acknowledgement=True,
    )
    return inject_offset + (len(history) - before_count)

async def _finalize_private_reactions(
    full_text: str,
    *,
    conv_id: str,
    target_user_msg_id: str,
    allow_emoji: bool,
    allow_no_reply: bool,
    queue,
    ai_msg_id: str,
    tts_streamer=None,
    emitted_emoji: list[str] | None = None,
) -> str | None:
    directive = parse_message_reaction_commands(
        full_text,
        allow_emoji=allow_emoji,
        allow_no_reply=allow_no_reply,
    )
    if directive.emoji and target_user_msg_id:
        already = emitted_emoji[0] if emitted_emoji else ""
        if already != directive.emoji:
            state = await upsert_message_reaction("private", target_user_msg_id, "aion", directive.emoji)
            await broadcast_reaction_update("private", conv_id, target_user_msg_id, state, queue=queue)
    if directive.no_reply:
        if target_user_msg_id:
            state = await record_message_read("private", target_user_msg_id, "aion", silent_skip=True)
            await broadcast_reaction_update("private", conv_id, target_user_msg_id, state, queue=queue)
        if tts_streamer is not None:
            await tts_streamer.abort()
        await queue.put({"type": "silent_done", "id": ai_msg_id})
        return None
    return directive.cleaned_text


router = APIRouter()

POI_SEARCH_PATTERN = re.compile(r'\[POI_SEARCH:([^\]]+)\]')
TOY_CMD_PATTERN = re.compile(r'\[TOY:(\d|STOP)\]')
PET_CMD_PATTERN = re.compile(r'\[PET:([a-z_\-]+)\]', re.IGNORECASE)
HOME_CMD_PATTERN = re.compile(r'\[HOME:([^\]]+)\]', re.IGNORECASE)
META_TAG_PATTERN = re.compile(r'\s*<meta>.*?</meta>', re.DOTALL)
ORPHAN_HOME_ARGS_PATTERN = re.compile(
    r'(?im)^\s*[^\n\[]+\|(?:mode|hvac_mode|temperature|temp|fan_mode|fan|swing_mode|swing)\s*=[^\n\]]*\]?\s*$'
)
_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
_MD_IMAGE_PATTERN = re.compile(r'!\[[^\]]*\]\(([^)]+)\)')
_MD_LINK_PATTERN = re.compile(r'(?<!!)\[[^\]]+\]\(([^)]+)\)')
_BARE_HTTP_IMAGE_PATTERN = re.compile(r'(?<!["\'(])https?://[^\s<>"\']+\.(?:png|jpe?g|gif|webp)(?:\?[^\s<>"\']*)?', re.I)
_BARE_LOCAL_IMAGE_PATTERN = re.compile(r'(?<![\w/])(?:[A-Za-z]:[\\/][^\s<>"\']+\.(?:png|jpe?g|gif|webp))', re.I)

TOY_PRESET_NAMES = {1:'微风轻拂',2:'春水初生',3:'暗流涌动',4:'如梦似幻',5:'情潮渐涨',6:'烈焰焚身',7:'极乐之巅',8:'魂飞魄散',9:'失控'}

HOME_ASSISTANT_SERVER_NAME = "Home Assistant"


def _visible_ai_text(text: str) -> str:
    """Clean local tool protocol tags from text that is shown/saved as a chat reply."""
    if not text:
        return ""

    transfers: list[str] = []

    def _hold_transfer(match: re.Match) -> str:
        transfers.append(match.group(0))
        return f"__AION_TRANSFER_{len(transfers) - 1}__"

    cleaned = TRANSFER_CMD_PATTERN.sub(_hold_transfer, text)
    cleaned = strip_tool_commands(cleaned)
    for pat in (ALARM_CMD, REMINDER_CMD, MONITOR_CMD, SCHEDULE_DEL_CMD, SCHEDULE_LIST_CMD):
        cleaned = pat.sub("", cleaned)
    cleaned = ORPHAN_HOME_ARGS_PATTERN.sub("", cleaned)
    cleaned = META_TAG_PATTERN.sub("", cleaned).strip()

    for idx, transfer in enumerate(transfers):
        cleaned = cleaned.replace(f"__AION_TRANSFER_{idx}__", transfer)
    return cleaned.strip()


def _extract_mi_band_commands(text: str) -> tuple[str, list[str]]:
    """Extract supported vibration commands before the visible reply is cleaned."""
    commands = [value.lower() for value in BAND_VIBRATE_CMD_PATTERN.findall(text or "")]
    return BAND_VIBRATE_CMD_PATTERN.sub("", text or "").strip(), commands


def _chat_stream_event(model_key: str, full_text: str, chunk: str) -> dict[str, str]:
    provider = (MODELS.get(model_key) or {}).get("provider", "")
    if provider == "antigravity_cli":
        return {"type": "replace", "content": _visible_ai_text(full_text)}
    return {"type": "chunk", "content": chunk}


async def _emit_chat_visible_chunk(
    _q: asyncio.Queue,
    model_key: str,
    visible_text: str,
    visible_chunk: str,
    tts_streamer: TTSStreamer | None = None,
):
    if not visible_chunk:
        return
    await _q.put(_chat_stream_event(model_key, visible_text, visible_chunk))
    if tts_streamer:
        await tts_streamer.feed_async(visible_chunk)


async def _consume_chat_stream(
    source,
    queue,
    *,
    model_key: str,
    tts_streamer: TTSStreamer | None = None,
) -> tuple[StreamSafetyResult, str]:
    visible_text = ""
    stream_filter = WebCommandStreamFilter()
    lounge_filter = LoungeVisitCommandStreamFilter()

    async def on_commit(chunk: str) -> None:
        nonlocal visible_text
        visible_chunk = lounge_filter.feed(stream_filter.feed(chunk))
        if visible_chunk:
            visible_text += visible_chunk
            await _emit_chat_visible_chunk(
                queue,
                model_key,
                visible_text,
                visible_chunk,
                tts_streamer,
            )

    idle_timeout = model_chat_idle_timeout(model_key)
    policy = replace(CHAT_STREAM_POLICY, idle_timeout=idle_timeout) if idle_timeout is not None else CHAT_STREAM_POLICY
    result = await consume_safe_stream(source, policy, on_commit)
    visible_tail = lounge_filter.feed(stream_filter.flush()) + lounge_filter.flush()
    if visible_tail:
        visible_text += visible_tail
        await _emit_chat_visible_chunk(
            queue,
            model_key,
            visible_text,
            visible_tail,
            tts_streamer,
        )
    if result.notice:
        notice = f"\n\n[{result.notice}]"
        visible_text += notice
        await queue.put(_chat_stream_event(model_key, visible_text, notice))
    return result, visible_text


async def _consume_safe_chat_stream(
    source,
    queue,
    *,
    model_key: str,
    tts_streamer: TTSStreamer | None = None,
) -> tuple[StreamSafetyResult, str]:
    """Independent safe-live consumer; the legacy consumer above stays intact."""
    visible_text = ""
    stream_filter = WebCommandStreamFilter()
    lounge_filter = LoungeVisitCommandStreamFilter()

    async def on_commit(chunk: str) -> None:
        nonlocal visible_text
        visible_chunk = lounge_filter.feed(stream_filter.feed(chunk))
        if visible_chunk:
            visible_text += visible_chunk
            await _emit_chat_visible_chunk(
                queue,
                model_key,
                visible_text,
                visible_chunk,
                tts_streamer,
            )

    result = await consume_safe_live_stream(source, on_commit, idle_timeout=model_chat_idle_timeout(model_key))
    if result.stop_reason is None:
        visible_tail = lounge_filter.feed(stream_filter.flush()) + lounge_filter.flush()
        if visible_tail:
            visible_text += visible_tail
            await _emit_chat_visible_chunk(
                queue,
                model_key,
                visible_text,
                visible_tail,
                tts_streamer,
            )
    return result, visible_text


async def _consume_chat_realtime_stream(
    source_factory,
    queue,
    *,
    model_key: str,
    tts_streamer: TTSStreamer | None = None,
    transport_mode: str | None = None,
) -> tuple[StreamSafetyResult, str, bool, bool]:
    mode = transport_mode or resolve_model_transport_mode(model_key)

    async def safe_consumer(source):
        return await _consume_safe_chat_stream(
            source,
            queue,
            model_key=model_key,
            tts_streamer=tts_streamer,
        )

    async def legacy_consumer(source):
        return await _consume_chat_stream(
            source,
            queue,
            model_key=model_key,
            tts_streamer=tts_streamer,
        )

    async def reset_visible():
        await queue.put({"type": "stream_reset"})

    outcome = await consume_realtime_transport(
        mode=mode,
        source_factory=source_factory,
        safe_consumer=safe_consumer,
        legacy_consumer=legacy_consumer,
        reset_visible=reset_visible,
        tts_streamer=tts_streamer,
    )
    return (
        outcome.result,
        outcome.visible_text,
        outcome.used_fallback,
        outcome.manual_retry_required,
    )


async def _save_stopped_chat_reply(conv_id, msg_id, visible_text, result, queue):
    """Persist the checked prefix without executing its unfinished commands."""
    notice = result.notice or "回复已停止，可重试。"
    content = f"{visible_text.strip()}\n\n[{notice}]".strip()
    now = time.time()
    async with get_db() as db:
        await db.execute(
            "INSERT INTO messages (id, conv_id, role, content, created_at) VALUES (?,?,?,?,?)",
            (msg_id, conv_id, "assistant", content, now),
        )
        await db.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, conv_id))
        await db.commit()
    scope = current_generation()
    if scope and msg_id in scope.partials:
        scope.partials[msg_id]["saved"] = True
    message = {"id": msg_id, "conv_id": conv_id, "role": "assistant",
               "content": content, "created_at": now, "attachments": []}
    await queue.put({"type": "stream_error", "content": notice, "message": message})
    await manager.broadcast({"type": "msg_created", "data": message})


_AI_ERROR_PREFIXES = (
    "[GrokCLI错误",
    "[CodexCLI错误",
    "[Gemini错误",
    "[AntigravityCLI错误",
    "[硅基流动错误",
    "[中转站错误",
    "[错误]",
)


def _is_ai_error_text(text: str) -> bool:
    stripped = (text or "").strip()
    if not stripped:
        return True
    if stripped.startswith(_AI_ERROR_PREFIXES):
        return True
    if stripped.startswith("{"):
        try:
            payload = json.loads(stripped)
        except Exception:
            return False
        return isinstance(payload, dict) and bool(payload.get("error"))
    return False


def _conversation_dict(row) -> dict:
    data = dict(row)
    data["model"] = resolve_model_key(data.get("model"))
    return data


def _decode_message_attachments(raw: Any) -> list:
    try:
        return json.loads(raw or "[]") if raw else []
    except Exception:
        return []


def _message_dict_from_row(row) -> dict:
    data = dict(row)
    data["attachments"] = _decode_message_attachments(data.get("attachments"))
    return data


def _done_streaming_response() -> StreamingResponse:
    async def generate():
        if False:
            yield ""

    return StreamingResponse(generate(), media_type="text/event-stream")


def _parse_home_args(parts: list[str]) -> dict[str, str]:
    args: dict[str, str] = {}
    for part in parts:
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        key = key.strip().lower()
        value = value.strip()
        if key:
            args[key] = value
    return args


def _decode_mcp_text(contents: Any) -> dict[str, Any]:
    if not isinstance(contents, list):
        return {"ok": False, "message": f"Unexpected MCP response: {contents!r}"}
    for item in contents:
        if not isinstance(item, dict) or item.get("type") != "text":
            continue
        text = item.get("text", "")
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                return data
        except Exception:
            return {"ok": True, "message": text}
    return {"ok": False, "message": "MCP response did not contain text JSON."}


async def _call_home_tool(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if not mcp_manager.is_connected(HOME_ASSISTANT_SERVER_NAME):
        await mcp_manager.connect(HOME_ASSISTANT_SERVER_NAME)
    contents = await mcp_manager.call_tool(HOME_ASSISTANT_SERVER_NAME, tool_name, arguments)
    return _decode_mcp_text(contents)


def _state_brief(entity: dict[str, Any]) -> str:
    state = entity.get("state", "unknown")
    attrs = entity.get("attributes") or {}
    bits = [f"状态 {state}"]
    temp = attrs.get("temperature")
    current_temp = attrs.get("current_temperature")
    unit = attrs.get("unit_of_measurement") or attrs.get("temperature_unit") or ""
    if current_temp is not None:
        bits.append(f"当前 {current_temp}{unit}")
    if temp is not None:
        bits.append(f"目标 {temp}{unit}")
    return "，".join(bits)


def _home_summary(action: str, alias: str, data: dict[str, Any]) -> str:
    if not data.get("ok"):
        return f"（智能家居：{alias} 操作失败：{data.get('message', '未知错误')}）"

    group_aliases = data.get("group_aliases") if isinstance(data.get("group_aliases"), list) else None
    entity = data.get("entity") if isinstance(data.get("entity"), dict) else None
    if action in {"state", "status", "read", "查看", "查询"} and group_aliases:
        return f"（智能家居：已读取 {alias}，共 {len(group_aliases)} 项。）"
    if action in {"state", "status", "read", "查看", "查询"} and entity:
        return f"（智能家居：{alias} 当前{_state_brief(entity)}。）"
    if action in {"on", "turn_on", "open", "打开", "开启"}:
        return f"（智能家居：已打开 {alias}。）"
    if action in {"off", "turn_off", "close", "关闭", "关掉"}:
        return f"（智能家居：已关闭 {alias}。）"
    if action in {"climate", "temperature", "temp", "set", "空调", "温度"}:
        if entity:
            return f"（智能家居：已调整 {alias}，现在{_state_brief(entity)}。）"
        return f"（智能家居：已调整 {alias}。）"
    return f"（智能家居：已处理 {alias}。）"


async def _process_home_commands(text: str) -> str:
    matches = HOME_CMD_PATTERN.findall(text)
    if not matches:
        return text

    cleaned = HOME_CMD_PATTERN.sub("", text).strip()
    summaries: list[str] = []

    for raw in matches:
        parts = [part.strip() for part in raw.split("|") if part.strip()]
        if len(parts) < 2:
            summaries.append("（智能家居：指令格式不完整，需要像 [HOME:on|客厅灯] 这样写。）")
            continue

        action = parts[0].lower()
        alias = parts[1]
        args = _parse_home_args(parts[2:])

        try:
            if action in {"state", "status", "read", "查看", "查询"}:
                data = await _call_home_tool("get_alias_state", {"alias": alias})
            elif action in {"on", "turn_on", "open", "打开", "开启"}:
                data = await _call_home_tool("turn_on_alias", {"alias": alias})
            elif action in {"off", "turn_off", "close", "关闭", "关掉"}:
                data = await _call_home_tool("turn_off_alias", {"alias": alias})
            elif action in {"climate", "temperature", "temp", "set", "空调", "温度"}:
                data = await _call_home_tool(
                    "set_climate_alias",
                    {
                        "alias": alias,
                        "hvac_mode": args.get("mode", args.get("hvac_mode", "")),
                        "temperature": args.get("temperature", args.get("temp", "")),
                        "fan_mode": args.get("fan_mode", args.get("fan", "")),
                        "swing_mode": args.get("swing_mode", args.get("swing", "")),
                    },
                )
            else:
                data = {
                    "ok": False,
                    "message": f"不支持的智能家居动作：{parts[0]}",
                }
        except Exception as exc:
            data = {"ok": False, "message": str(exc)}

        summaries.append(_home_summary(action, alias, data))

    if summaries:
        cleaned = (cleaned + "\n\n" if cleaned else "") + "\n".join(summaries)
    return cleaned.strip()


async def _process_wish_commands(text: str, *, author: str, source_type: str, source_ref: str = "") -> str:
    matches = WISH_CMD_PATTERN.findall(text)
    if not matches:
        return text
    cleaned = WISH_CMD_PATTERN.sub("", text).strip()
    try:
        from wish_pool import create_wish
    except Exception as exc:
        print(f"[WISH_CMD] load failed: {exc}")
        return cleaned
    for raw_content in matches:
        content = raw_content.strip()
        if not content:
            continue
        try:
            await create_wish(
                author=author,
                content=content,
                visibility="shared",
                origin="chat_command",
                source_type=source_type,
                source_ref=source_ref,
            )
            print(f"[WISH_CMD] {author} wished: {content[:80]}")
        except Exception as exc:
            print(f"[WISH_CMD] create failed: {exc}")
    return cleaned


def _is_pet_available() -> bool:
    return bool(SETTINGS.get("pet_enabled", False) and manager.has_active_pet())

def _dedupe_attachments(items: list) -> list:
    seen = set()
    out = []
    for item in items:
        key = json.dumps(item, ensure_ascii=False, sort_keys=True) if isinstance(item, dict) else str(item)
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


async def _with_link_previews(content: str, attachments: list | None, *, resolve_xhs: bool = False) -> list:
    att_list = _dedupe_attachments(list(attachments or []))
    if resolve_xhs:
        try:
            import xhs_lite
            xhs_cards = await xhs_lite.build_xhs_share_attachments(content, att_list, shared_by="user")
            if xhs_cards:
                att_list = _dedupe_attachments(att_list + xhs_cards)
        except Exception as exc:
            print(f"[xhs_lite] private share resolve failed: {exc}")
    previews = await build_link_preview_attachments(content, att_list)
    return _dedupe_attachments(att_list + previews)

def _clean_image_ref(ref: str) -> str:
    ref = (ref or "").strip().strip("<>").strip()
    if (ref.startswith('"') and ref.endswith('"')) or (ref.startswith("'") and ref.endswith("'")):
        ref = ref[1:-1].strip()
    if " " in ref and not ref.lower().startswith(("http://", "https://", "file://")):
        first, rest = ref.split(" ", 1)
        if rest.lstrip().startswith(('"', "'")):
            ref = first
    return ref

def _path_url_for_local_image(ref: str) -> str | None:
    raw = _clean_image_ref(ref).replace("\\", "/")
    lower = raw.lower()
    if lower.startswith(("http://", "https://")):
        path = urlparse(raw).path
        return raw if Path(path).suffix.lower() in _IMAGE_EXTS else None
    if raw.startswith("/uploads/") or raw.startswith("/cr-uploads/") or raw.startswith("/public/"):
        return raw
    if lower.startswith("file://"):
        parsed = urlparse(raw)
        local = unquote(parsed.path)
        if re.match(r"^/[A-Za-z]:/", local):
            local = local[1:]
        src = Path(local)
    else:
        src = Path(raw)
    if not src.exists() or src.suffix.lower() not in _IMAGE_EXTS:
        return None
    try:
        resolved = src.resolve()
    except Exception:
        resolved = src
    try:
        rel = resolved.relative_to(ALBUM_IMAGES_DIR.resolve())
        return "/uploads/album/" + rel.as_posix()
    except Exception:
        pass
    try:
        rel = resolved.relative_to(UPLOADS_DIR.resolve())
        return "/uploads/" + rel.as_posix()
    except Exception:
        pass
    try:
        rel = resolved.relative_to(CODEX_UPLOADS_DIR.resolve())
        return "/cr-uploads/" + rel.as_posix()
    except Exception:
        pass
    try:
        rel = resolved.relative_to(PUBLIC_DIR.resolve())
        return "/public/" + rel.as_posix()
    except Exception:
        pass
    dest_name = f"inline_{int(time.time()*1000)}_{src.name}"
    dest = UPLOADS_DIR / dest_name
    counter = 1
    while dest.exists():
        dest = UPLOADS_DIR / f"inline_{int(time.time()*1000)}_{counter}_{src.name}"
        counter += 1
    shutil.copy2(resolved, dest)
    return f"/uploads/{dest.name}"

def _extract_reply_image_attachments(text: str) -> tuple[str, list]:
    """Turn image refs in AI text into message attachments so mobile clients render them."""
    attachments = []
    ref_cache = {}

    def collect(ref: str):
        key = _clean_image_ref(ref).replace("\\", "/")
        if key in ref_cache:
            url = ref_cache[key]
        else:
            url = _path_url_for_local_image(ref)
            ref_cache[key] = url
        if url:
            attachments.append(url)

    def strip_md_image(match):
        collect(match.group(1))
        return ""

    def strip_md_link(match):
        ref = match.group(1)
        before = len(attachments)
        collect(ref)
        return "" if len(attachments) > before else match.group(0)

    cleaned = _MD_IMAGE_PATTERN.sub(strip_md_image, text or "")
    cleaned = _MD_LINK_PATTERN.sub(strip_md_link, cleaned)
    for match in _BARE_HTTP_IMAGE_PATTERN.finditer(cleaned):
        collect(match.group(0))
    for match in _BARE_LOCAL_IMAGE_PATTERN.finditer(cleaned):
        collect(match.group(0))
    cleaned = _BARE_HTTP_IMAGE_PATTERN.sub("", cleaned)
    cleaned = _BARE_LOCAL_IMAGE_PATTERN.sub("", cleaned)
    cleaned = re.sub(r'\n{3,}', '\n\n', cleaned).strip()
    return cleaned, _dedupe_attachments(attachments)


def _extract_song_gen_prompt(text: str) -> tuple[str, str | None]:
    match = SONG_CMD_PATTERN.search(text or "")
    cleaned = SONG_CMD_PATTERN.sub("", text or "").strip()
    if not match or not SETTINGS.get("song_gen_enabled", False):
        return cleaned, None
    prompt = match.group(1).strip()
    return cleaned, prompt or None

async def _toy_sys_msg(conv_id: str, commands: list):
    """为玩具指令插入系统消息"""
    wb = load_worldbook()
    ai_name = wb.get("ai_name", "AI")
    for cmd in commands:
        if cmd == 'STOP':
            text = f"❤️ {ai_name} 停止了玩具"
        else:
            n = int(cmd)
            name = TOY_PRESET_NAMES.get(n, f'档位{n}')
            text = f"❤️ {ai_name} · 心动{n} · {name}"
        now = time.time()
        msg_id = f"msg_{int(now*1000)}_toy"
        async with get_db() as db:
            await db.execute(
                "INSERT INTO messages (id, conv_id, role, content, created_at, attachments) VALUES (?,?,?,?,?,?)",
                (msg_id, conv_id, "system", text, now, "[]"),
            )
            await db.commit()
        msg = {"id": msg_id, "conv_id": conv_id, "role": "system",
               "content": text, "created_at": now, "attachments": []}
        await manager.broadcast({"type": "msg_created", "data": msg})

async def _video_call_incoming_sys_msg(conv_id: str):
    """AI 发起视频通话时插入系统消息"""
    wb = load_worldbook()
    ai_name = wb.get("ai_name", "AI")
    text = f"📹 {ai_name}打来了视频电话"
    now = time.time()
    msg_id = f"msg_{int(now*1000)}_vc_in"
    async with get_db() as db:
        await db.execute(
            "INSERT INTO messages (id, conv_id, role, content, created_at, attachments) VALUES (?,?,?,?,?,?)",
            (msg_id, conv_id, "system", text, now, "[]"),
        )
        await db.commit()
    msg = {"id": msg_id, "conv_id": conv_id, "role": "system",
           "content": text, "created_at": now, "attachments": []}
    await manager.broadcast({"type": "msg_created", "data": msg})

async def _video_call_outgoing_sys_msg(conv_id: str):
    """用户主动发起视频通话时插入系统消息"""
    text = "📹 你拨打了视频电话"
    now = time.time()
    msg_id = f"msg_{int(now*1000)}_vc_out"
    async with get_db() as db:
        await db.execute(
            "INSERT INTO messages (id, conv_id, role, content, created_at, attachments) VALUES (?,?,?,?,?,?)",
            (msg_id, conv_id, "system", text, now, "[]"),
        )
        await db.commit()
    msg = {"id": msg_id, "conv_id": conv_id, "role": "system",
           "content": text, "created_at": now, "attachments": []}
    await manager.broadcast({"type": "msg_created", "data": msg})

async def _video_call_sys_msg(conv_id: str, duration: int):
    """为视频通话插入系统消息，显示通话时长"""
    wb = load_worldbook()
    ai_name = wb.get("ai_name", "AI")
    mins = duration // 60
    secs = duration % 60
    dur_str = f"{mins:02d}:{secs:02d}"
    text = f"📹【{ai_name}视频通话 {dur_str}】"
    now = time.time()
    msg_id = f"msg_{int(now*1000)}_vc"
    async with get_db() as db:
        await db.execute(
            "INSERT INTO messages (id, conv_id, role, content, created_at, attachments) VALUES (?,?,?,?,?,?)",
            (msg_id, conv_id, "system", text, now, "[]"),
        )
        await db.commit()
    msg = {"id": msg_id, "conv_id": conv_id, "role": "system",
           "content": text, "created_at": now, "attachments": []}
    await manager.broadcast({"type": "msg_created", "data": msg})

async def _music_sys_msg(conv_id: str, music_cards: list):
    """为点歌操作插入系统消息，使后续上下文能看到点歌信息"""
    wb = load_worldbook()
    ai_name = wb.get("ai_name", "AI")
    parts = [f"《{s['name']}》- {s['artist']}" for s in music_cards]
    text = f"🎵 {ai_name}点了一首{' / '.join(parts)}"
    now = time.time()
    msg_id = f"msg_{int(now*1000)}_music"
    async with get_db() as db:
        await db.execute(
            "INSERT INTO messages (id, conv_id, role, content, created_at, attachments) VALUES (?,?,?,?,?,?)",
            (msg_id, conv_id, "system", text, now, "[]"),
        )
        await db.commit()
    for song in music_cards:
        try:
            await record_music_request(
                song,
                requester_identity="aion",
                requester_name=ai_name,
                source_type="private",
                source_id=conv_id,
                source_message_id=msg_id,
            )
        except Exception as exc:
            print(f"[music_station] 私聊点歌记录失败: {exc}")
    msg = {"id": msg_id, "conv_id": conv_id, "role": "system",
           "content": text, "created_at": now, "attachments": []}
    await manager.broadcast({"type": "msg_created", "data": msg})

async def _wechat_sys_msg(conv_id: str, text: str, after_msg_id: str = None):
    """插入微信跨通道系统消息，保留给后续上下文。"""
    now = time.time()
    msg_id = f"msg_{time.time_ns()}_wechat"
    order_atts = [{"type": "system_notice_order", "after_msg_id": after_msg_id}] if after_msg_id else []
    att_json = json.dumps(order_atts, ensure_ascii=False) if order_atts else "[]"
    async with get_db() as db:
        await db.execute(
            "INSERT INTO messages (id, conv_id, role, content, created_at, attachments) VALUES (?,?,?,?,?,?)",
            (msg_id, conv_id, "system", text, now, att_json),
        )
        await db.commit()
    msg = {"id": msg_id, "conv_id": conv_id, "role": "system",
           "content": text, "created_at": now, "attachments": order_atts}
    await manager.broadcast({"type": "msg_created", "data": msg})


async def _hug_pillow_sys_msg(conv_id: str, text: str, after_msg_id: str = None):
    """Insert a hug-pillow action notice that remains visible to later models."""
    now = time.time()
    msg_id = f"msg_{time.time_ns()}_hug"
    order_atts = [{"type": "system_model_context"}]
    if after_msg_id:
        order_atts.append({"type": "system_notice_order", "after_msg_id": after_msg_id})
    att_json = json.dumps(order_atts, ensure_ascii=False)
    async with get_db() as db:
        await db.execute(
            "INSERT INTO messages (id, conv_id, role, content, created_at, attachments) VALUES (?,?,?,?,?,?)",
            (msg_id, conv_id, "system", text, now, att_json),
        )
        await db.commit()
    msg = {
        "id": msg_id,
        "conv_id": conv_id,
        "role": "system",
        "content": text,
        "created_at": now,
        "attachments": order_atts,
    }
    await manager.broadcast({"type": "msg_created", "data": msg})


async def _desktop_presence_sys_msg(conv_id: str, text: str, after_msg_id: str = None):
    """Insert a desktop interaction notice that remains visible to later models."""
    now = time.time()
    msg_id = f"msg_{time.time_ns()}_dp"
    order_atts = [{"type": "system_model_context"}]
    if after_msg_id:
        order_atts.append({"type": "system_notice_order", "after_msg_id": after_msg_id})
    att_json = json.dumps(order_atts, ensure_ascii=False)
    async with get_db() as db:
        await db.execute(
            "INSERT INTO messages (id, conv_id, role, content, created_at, attachments) VALUES (?,?,?,?,?,?)",
            (msg_id, conv_id, "system", text, now, att_json),
        )
        await db.commit()
    msg = {
        "id": msg_id,
        "conv_id": conv_id,
        "role": "system",
        "content": text,
        "created_at": now,
        "attachments": order_atts,
    }
    await manager.broadcast({"type": "msg_created", "data": msg})


async def _process_private_wechat_commands(full_text: str, conv_id: str, ai_msg_id: str) -> str:
    async def _save_system(system_text: str):
        await _wechat_sys_msg(conv_id, system_text, after_msg_id=ai_msg_id)

    cleaned, _ = await process_wechat_outbound_commands(
        full_text,
        source_type="aion_private",
        source_id=conv_id,
        sender="aion",
        source_msg_id=ai_msg_id,
        save_system_message=_save_system,
        send_wechat_message=dispatch_wechat_message,
        record_route=record_wechat_route,
    )
    return cleaned


async def _start_private_lounge_visit(
    actor_id: str,
    friend_id: str,
    topic: str,
    *,
    conv_id: str,
    ai_msg_id: str,
) -> str:
    """Validate an explicit command, then publish its background homecoming report."""
    from lounge_visit import LoungeVisitCoordinator
    from lounge_visit_reporting import publish_outbound_report
    from lounge_visit_status import (
        create_private_status,
        downgrade_status,
        remove_status,
    )
    from routes.lounge_friends import (
        compose_lounge_message,
        configured_actors,
        friend_store,
        lounge_repository_provider,
    )

    try:
        friend = friend_store.get_owned(actor_id, friend_id)
    except KeyError:
        return ""
    if not is_chat_visit_friend_allowed(friend) or not topic:
        return ""

    def actor_name(known_actor_id: str) -> str:
        return next(
            (
                actor["display_name"]
                for actor in configured_actors()
                if actor["id"] == known_actor_id
            ),
            "",
        )

    status_handle = None
    try:
        async with get_db() as db:
            status_handle, status_message = await create_private_status(
                db,
                conv_id,
                actor_name(actor_id),
                friend.display_name,
                ai_msg_id,
            )
        await manager.broadcast({"type": "msg_created", "data": status_message})
    except Exception:
        status_handle = None

    async def run() -> None:
        report_message = None
        try:
            async with lounge_repository_provider() as repository:
                result = await LoungeVisitCoordinator(
                    friend_store,
                    repository,
                    mcp_manager,
                    actor_name_resolver=actor_name,
                ).run_visit(actor_id, friend_id, "chat", topic, compose_lounge_message)
                report_message = await publish_outbound_report(
                    actor_id,
                    friend.display_name,
                    result,
                    repository,
                    status_id=status_handle.status_id if status_handle else "",
                )
        except Exception:
            report_message = None
        if status_handle is None:
            return
        try:
            async with get_db() as db:
                if report_message:
                    removed = await remove_status(db, status_handle)
                    if removed:
                        await manager.broadcast(
                            {
                                "type": "msg_deleted",
                                "data": {
                                    "id": status_handle.message_id,
                                    "conv_id": status_handle.scope_id,
                                },
                            }
                        )
                else:
                    updated = await downgrade_status(db, status_handle)
                    if updated:
                        await manager.broadcast(
                            {"type": "msg_updated", "data": updated}
                        )
        except Exception:
            pass

    spawn_generation_task(run())
    return friend.id

# ── Pydantic 模型 ─────────────────────────────────
class ConvCreate(BaseModel):
    title: str = "新对话"
    model: str = DEFAULT_MODEL

class ConvUpdate(BaseModel):
    title: Optional[str] = None
    model: Optional[str] = None


class IntimacyToggle(BaseModel):
    enabled: bool

class MsgCreate(BaseModel):
    content: str
    rps_event_id: str = ""
    rps_round_id: str = ""
    context_limit: int = 30
    attachments: List[Any] = []
    whisper_mode: bool = False
    fast_mode: bool = False
    temperature: Optional[float] = None
    max_tokens: Optional[int] = None
    tts_enabled: bool = False
    tts_voice: str = ""
    client_id: str = ""
    theater_session_id: str = ""
    reading_ref: Optional[ReadingContextRef] = None

class MsgUpdate(BaseModel):
    content: str

class MessageFeedbackUpdate(BaseModel):
    rating: str
    reason: str

class MsgEditResend(BaseModel):
    content: str
    context_limit: int = 30
    whisper_mode: bool = False
    temperature: Optional[float] = None
    max_tokens: Optional[int] = None
    tts_enabled: bool = False
    tts_voice: str = ""
    client_id: str = ""

# ── 对话 CRUD ─────────────────────────────────────
@router.get("/api/conversations/{conv_id}/intimacy")
async def get_private_intimacy(conv_id: str):
    return get_intimacy_state("private", conv_id)


@router.get("/api/conversations/{conv_id}/intimacy/preview")
async def get_private_intimacy_preview(conv_id: str):
    return get_intimacy_preview("private", conv_id)


@router.put("/api/conversations/{conv_id}/intimacy")
async def update_private_intimacy(conv_id: str, body: IntimacyToggle):
    return set_intimacy_enabled("private", conv_id, body.enabled)


@router.post("/api/conversations/{conv_id}/intimacy/start")
async def start_private_intimacy(conv_id: str):
    try:
        return start_intimacy_session("private", conv_id, "private")
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.get("/api/conversations")
async def list_conversations():
    async with get_db() as db:
        db.row_factory = __import__('aiosqlite').Row
        cur = await db.execute(
            "SELECT c.*, (SELECT COUNT(*) FROM messages m WHERE m.conv_id = c.id AND m.role IN ('user','assistant')) AS message_count "
            "FROM conversations c ORDER BY c.updated_at DESC"
        )
        rows = await cur.fetchall()
        return [_conversation_dict(r) for r in rows]

@router.post("/api/conversations")
async def create_conversation(body: ConvCreate):
    now = time.time()
    conv_id = f"conv_{int(now*1000)}"
    model = resolve_model_key(body.model)
    async with get_db() as db:
        await db.execute(
            "INSERT INTO conversations (id, title, model, created_at, updated_at) VALUES (?,?,?,?,?)",
            (conv_id, body.title, model, now, now)
        )
        await db.commit()
    conv = {"id": conv_id, "title": body.title, "model": model, "created_at": now, "updated_at": now}
    await manager.broadcast({"type": "conv_created", "data": conv})
    await export_conversation(conv_id)
    return conv

@router.put("/api/conversations/{conv_id}")
async def update_conversation(conv_id: str, body: ConvUpdate):
    model = resolve_model_key(body.model) if body.model is not None else None
    async with get_db() as db:
        if body.title is not None:
            await db.execute("UPDATE conversations SET title=?, updated_at=? WHERE id=?",
                             (body.title, time.time(), conv_id))
        if model is not None:
            await db.execute("UPDATE conversations SET model=?, updated_at=? WHERE id=?",
                             (model, time.time(), conv_id))
        await db.commit()
    payload = body.dict(exclude_none=True)
    if model is not None:
        payload["model"] = model
    await manager.broadcast({"type": "conv_updated", "data": {"id": conv_id, **payload}})
    await export_conversation(conv_id)
    return {"ok": True}


@router.get("/api/luckin/order/{order_id}")
async def get_luckin_order_detail(order_id: str):
    try:
        return await query_luckin_order_detail(order_id)
    except LuckinOrderError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.delete("/api/conversations/{conv_id}")
async def delete_conversation(conv_id: str):
    from routes.files import delete_exported_file
    import antigravity_acp
    antigravity_acp.bump_session_epoch(f"private:{conv_id}")
    async with get_db() as db:
        await db.execute("PRAGMA foreign_keys = ON")
        await db.execute("DELETE FROM conversations WHERE id=?", (conv_id,))
        await db.commit()
    await antigravity_acp.invalidate_session(f"private:{conv_id}")
    await manager.broadcast({"type": "conv_deleted", "data": {"id": conv_id}})
    delete_exported_file(conv_id)
    return {"ok": True}

# ── 消息 CRUD ─────────────────────────────────────
@router.get("/api/conversations/{conv_id}/messages")
async def list_messages(conv_id: str, limit: int = Query(50, ge=1, le=500), before: Optional[float] = Query(None)):
    """获取消息，支持分页。limit=条数，before=时间戳(加载更早的消息)"""
    async with get_db() as db:
        db.row_factory = __import__('aiosqlite').Row
        if before:
            cur = await db.execute(
                "SELECT * FROM messages WHERE conv_id=? AND created_at<? ORDER BY created_at DESC LIMIT ?",
                (conv_id, before, limit)
            )
        else:
            cur = await db.execute(
                "SELECT * FROM messages WHERE conv_id=? ORDER BY created_at DESC LIMIT ?",
                (conv_id, limit)
            )
        rows = await cur.fetchall()
        rows = list(reversed(rows))  # 按时间正序返回
        result = []
        for r in rows:
            d = dict(r)
            d["attachments"] = json.loads(d.get("attachments") or "[]") if d.get("attachments") else []
            d["starred"] = d.get("starred") or 0
            result.append(d)
        await attach_reactions_to_messages(db, "private", result)
        return result

@router.delete("/api/messages/{msg_id}")
async def delete_message(msg_id: str):
    conv_id = None
    async with get_db() as db:
        db.row_factory = __import__('aiosqlite').Row
        cur = await db.execute("SELECT * FROM messages WHERE id=?", (msg_id,))
        msg = await cur.fetchone()
        if msg:
            conv_id = msg["conv_id"]
            await db.execute("DELETE FROM messages WHERE id=?", (msg_id,))
            await clear_message_reactions_and_reads(db, "private", [msg_id])
            await db.commit()
            await manager.broadcast({"type": "msg_deleted", "data": {"id": msg_id, "conv_id": conv_id}})
    if conv_id:
        import antigravity_acp
        antigravity_acp.bump_session_epoch(f"private:{conv_id}")
        await export_conversation(conv_id)
    return {"ok": True}

@router.put("/api/messages/{msg_id}")
async def update_message(msg_id: str, body: MsgUpdate):
    if not body.content.strip():
        raise HTTPException(status_code=400, detail="内容不能为空")
    async with get_db() as db:
        db.row_factory = __import__('aiosqlite').Row
        cur = await db.execute("SELECT * FROM messages WHERE id=?", (msg_id,))
        msg = await cur.fetchone()
        if not msg:
            raise HTTPException(status_code=404, detail="消息不存在")
        if msg["role"] not in ("user", "assistant"):
            raise HTTPException(status_code=400, detail="只能编辑聊天消息")
        await db.execute("UPDATE messages SET content=? WHERE id=?", (body.content, msg_id))
        await db.commit()
        d = _message_dict_from_row(msg)
        d["content"] = body.content
    import antigravity_acp
    antigravity_acp.bump_session_epoch(f"private:{d['conv_id']}")
    await manager.broadcast({"type": "msg_updated", "data": d})
    await export_conversation(d["conv_id"])
    return {"ok": True, "message": d}

# ── 星标消息 ─────────────────────────────────────
@router.patch("/api/messages/{msg_id}/star")
async def toggle_star_message(msg_id: str):
    """切换消息星标状态"""
    async with get_db() as db:
        db.row_factory = __import__('aiosqlite').Row
        cur = await db.execute("SELECT starred FROM messages WHERE id=?", (msg_id,))
        row = await cur.fetchone()
        if not row:
            return {"error": "message not found"}
        new_val = 0 if row["starred"] else 1
        await db.execute("UPDATE messages SET starred=? WHERE id=?", (new_val, msg_id))
        await db.commit()
        cur2 = await db.execute("SELECT * FROM messages WHERE id=?", (msg_id,))
        msg = await cur2.fetchone()
        d = dict(msg)
        try: d["attachments"] = json.loads(d.get("attachments") or "[]") if d.get("attachments") else []
        except: d["attachments"] = []
        await manager.broadcast({"type": "msg_updated", "data": d})
    return {"ok": True, "starred": new_val}

@router.patch("/api/messages/{msg_id}/feedback")
async def update_message_feedback(msg_id: str, body: MessageFeedbackUpdate):
    rating = (body.rating or "").strip().lower()
    reason = (body.reason or "").strip()
    if rating not in ("like", "dislike"):
        raise HTTPException(status_code=400, detail="rating must be like or dislike")
    if not reason:
        raise HTTPException(status_code=400, detail="reason is required")
    now = time.time()
    async with get_db() as db:
        db.row_factory = __import__('aiosqlite').Row
        cur = await db.execute("SELECT * FROM messages WHERE id=?", (msg_id,))
        row = await cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="message not found")
        if row["role"] != "assistant":
            raise HTTPException(status_code=400, detail="only assistant messages can be rated")
        created_at = row["ai_feedback_created_at"] or now
        await db.execute(
            "UPDATE messages SET ai_feedback_rating=?, ai_feedback_reason=?, "
            "ai_feedback_created_at=?, ai_feedback_updated_at=? WHERE id=?",
            (rating, reason, created_at, now, msg_id),
        )
        await db.commit()
        cur2 = await db.execute("SELECT * FROM messages WHERE id=?", (msg_id,))
        msg = await cur2.fetchone()
        d = dict(msg)
        try:
            d["attachments"] = json.loads(d.get("attachments") or "[]") if d.get("attachments") else []
        except:
            d["attachments"] = []
        await manager.broadcast({"type": "msg_updated", "data": d})
    return {"ok": True, "message": d}

@router.get("/api/starred-messages")
async def list_starred_messages():
    """获取所有星标消息，按时间倒序，附带对话标题"""
    async with get_db() as db:
        db.row_factory = __import__('aiosqlite').Row
        cur = await db.execute(
            "SELECT m.*, c.title AS conv_title FROM messages m "
            "LEFT JOIN conversations c ON m.conv_id = c.id "
            "WHERE m.starred = 1 ORDER BY m.created_at DESC"
        )
        rows = await cur.fetchall()
        result = []
        for r in rows:
            d = dict(r)
            try: d["attachments"] = json.loads(d.get("attachments") or "[]") if d.get("attachments") else []
            except: d["attachments"] = []
            result.append(d)
        await attach_reactions_to_messages(db, "private", result)
        return result

@router.get("/api/conversations/{conv_id}/messages-around/{msg_id}")
async def messages_around(conv_id: str, msg_id: str, limit: int = Query(25, ge=1, le=100)):
    """获取指定消息前后各 limit 条消息，用于跳转定位"""
    async with get_db() as db:
        db.row_factory = __import__('aiosqlite').Row
        cur = await db.execute("SELECT created_at FROM messages WHERE id=?", (msg_id,))
        target = await cur.fetchone()
        if not target:
            return []
        ts = target["created_at"]
        # 取目标消息之前（含自身）的 limit 条
        cur_before = await db.execute(
            "SELECT * FROM messages WHERE conv_id=? AND created_at<=? ORDER BY created_at DESC LIMIT ?",
            (conv_id, ts, limit)
        )
        before = list(reversed(await cur_before.fetchall()))
        # 取目标消息之后的 limit 条
        cur_after = await db.execute(
            "SELECT * FROM messages WHERE conv_id=? AND created_at>? ORDER BY created_at ASC LIMIT ?",
            (conv_id, ts, limit)
        )
        after = await cur_after.fetchall()
        rows = before + list(after)
        result = []
        for r in rows:
            d = dict(r)
            try: d["attachments"] = json.loads(d.get("attachments") or "[]") if d.get("attachments") else []
            except: d["attachments"] = []
            result.append(d)
        await attach_reactions_to_messages(db, "private", result)
        return result

async def _save_cancelled_reply(scope):
    return await save_cancelled_replies(scope, _visible_ai_text)


# ── 中止 AI 生成 ─────────────────────────────────
@router.get("/api/conversations/{conv_id}/generation-status")
async def get_generation_status(conv_id: str, generation_id: str = Query(..., max_length=128)):
    return generation_status("private", conv_id, generation_id)


@router.post("/api/conversations/{conv_id}/abort")
async def abort_generation(conv_id: str, generation_id: str | None = Query(None, max_length=128)):
    # Older callers have no generation id; keep their event-based stop usable.
    if not generation_id:
        evt = active_generations.get(conv_id)
        if evt:
            evt.set()
    return await cancel_generation("private", conv_id, generation_id)

# ── 编辑重新发送（更新消息 + 删后续 + AI 重新回复） ──
@router.post("/api/messages/{msg_id}/edit-resend")
@cancellable("private", _save_cancelled_reply)
async def edit_resend_message(msg_id: str, body: MsgEditResend):
    """编辑用户消息后重新发送：更新内容 → 删除后续消息 → AI 重新回复"""
    if body.client_id:
        manager.set_last_sender(body.client_id)
    # Aion 侧：用户在 Aion 私聊发消息

    # 1. 查出原消息信息
    async with get_db() as db:
        db.row_factory = __import__('aiosqlite').Row
        cur = await db.execute("SELECT * FROM messages WHERE id=?", (msg_id,))
        orig = await cur.fetchone()
        if not orig:
            return {"error": "message not found"}
        conv_id = orig["conv_id"]
        msg_created_at = orig["created_at"]
        resent_at = time.time()

        # 2. 先按原发送时间删除后续消息
        cur2 = await db.execute(
            "SELECT id FROM messages WHERE conv_id=? AND created_at>?",
            (conv_id, msg_created_at)
        )
        later_msgs = await cur2.fetchall()
        if later_msgs:
            await db.execute(
                "DELETE FROM messages WHERE conv_id=? AND created_at>?",
                (conv_id, msg_created_at)
            )
        # 3. 编辑确认等同重新发送，内容和发送时间一起更新
        await db.execute(
            "UPDATE messages SET content=?, created_at=? WHERE id=?",
            (body.content, resent_at, msg_id),
        )
        await db.execute(
            "UPDATE conversations SET updated_at=? WHERE id=?",
            (resent_at, conv_id),
        )
        cleared_ids = [msg_id] + [lm["id"] for lm in later_msgs]
        await clear_message_reactions_and_reads(db, "private", cleared_ids)
        await db.commit()

    # 广播更新和删除事件
    await record_aion_private_active()
    updated_d = dict(orig)
    updated_d["content"] = body.content
    updated_d["created_at"] = resent_at
    updated_d["reactions"] = []
    updated_d["read_receipts"] = []
    try: updated_d["attachments"] = json.loads(updated_d.get("attachments") or "[]") if updated_d.get("attachments") else []
    except: updated_d["attachments"] = []
    import antigravity_acp
    antigravity_acp.bump_session_epoch(f"private:{conv_id}")
    await manager.broadcast({"type": "msg_updated", "data": updated_d})
    await broadcast_reaction_update("private", conv_id, msg_id, {"reactions": [], "read_receipts": []})
    for lm in later_msgs:
        await manager.broadcast({"type": "msg_deleted", "data": {"id": lm["id"], "conv_id": conv_id}})

    # 4. 重新构建上下文并调用 AI（复用 send_message 的逻辑）
    async with get_db() as db:
        db.row_factory = __import__('aiosqlite').Row
        cur = await db.execute("SELECT model FROM conversations WHERE id=?", (conv_id,))
        conv = await cur.fetchone()
        model_key, aion_from_pool = _resolve_private_chat_model(conv["model"] if conv else DEFAULT_MODEL, allow_random=True)

    # ── 合并私聊 + 群聊消息为统一时间线 ──
    merged = await fetch_merged_timeline("aion", body.context_limit, conv_id=conv_id)
    history = render_merged_timeline(await with_family_dynamics(merged), "aion")
    user_ref_images = collect_user_reference_images(history)

    # 图片保留最近一轮用户上下文 + 语音消息处理
    _process_voice_attachments_in_history(history)

    actual_recent = [m for m in history if m["role"] in ("user", "assistant")
                     and not m.get("_family_dynamic") and m.get("_timeline_source") != "peer_dm"][-3:]

    wb = load_worldbook()
    ai_name = wb.get("ai_name") or "AI"
    user_name = wb.get("user_name") or "用户"
    prefix = []
    if wb.get("ai_persona"):
        prefix.append({"role": "system", "content": f"[系统设定 - {ai_name}人设]\n{wb['ai_persona']}"})
    if wb.get("user_persona"):
        prefix.append({"role": "system", "content": f"[系统设定 - {user_name}信息]\n{wb['user_persona']}"})
    if wb.get("system_prompt") and wb.get("system_prompt_enabled", True):
        prefix.append({"role": "system", "content": f"[系统提示]\n{wb['system_prompt']}"})
    if prefix:
        history = prefix + history

    cap_idx = len(prefix) if prefix else 0
    inject_offset = 0

    allow_emoji = is_capability_enabled(EMOJI_REACTION_CAPABILITY_KEY)
    allow_no_reply = is_capability_enabled(AUTONOMOUS_NO_REPLY_CAPABILITY_KEY)
    private_excluded_caps = (
        {AUTONOMOUS_NO_REPLY_CAPABILITY_KEY} if not allow_no_reply else None
    )

    inject_offset = await _insert_private_ability_block(
        history,
        cap_idx,
        inject_offset,
        user_name=user_name,
        ai_name=ai_name,
        model_key=model_key,
        whisper_mode=body.whisper_mode,
        conv_id=conv_id,
        excluded_capabilities=private_excluded_caps,
    )

    # RAG 记忆召回
    recall_keywords_str = ""
    recalled = []
    detail_text = ""
    topic = ""
    is_search_needed = False
    recall_query = ""
    debug_top6 = []
    debug_top6_data = []
    debug_recalled = []

    digest_result = await instant_digest(actual_recent)
    recall_keywords = digest_result.get("keywords", [])
    recall_keywords_str = "、".join(recall_keywords) if recall_keywords else ""
    topic = digest_result.get("topic", "")
    is_search_needed = digest_result.get("is_search_needed", False)

    recall_query = _build_recall_query(
        topic,
        recall_keywords,
        query_text=body.content,
        recent_messages=actual_recent,
        status=digest_result.get("status", ""),
    )

    async def _do_surfacing():
        return await build_surfacing_memories(topic, recall_keywords)
    async def _do_recall():
        if recall_query:
            return await recall_memories(recall_query, query_keywords=recall_keywords, min_results=3)
        return [], []

    (surfaced, surfaced_ids), (recalled, debug_top6) = await asyncio.gather(
        _do_surfacing(), _do_recall()
    )

    if recall_query:
        recalled = [r for r in recalled if r["id"] not in surfaced_ids][:5]
        if (is_search_needed or digest_result.get("require_detail")) and recalled:
            detail_text = await fetch_source_details(recalled, recall_keywords)

    debug_recalled = [{"content": m["content"], "type": m["type"], "score": m["score"],
                       "vec_sim": m.get("vec_sim"), "kw_score": m.get("kw_score"),
                       "importance": m.get("importance")} for m in recalled] if recalled else []
    debug_top6_data = [{"content": m["content"], "score": m["score"],
                        "vec_sim": m.get("vec_sim"), "kw_score": m.get("kw_score"),
                        "importance": m.get("importance")} for m in debug_top6] if debug_top6 else []
    if recalled:
        mem_lines = format_recalled_memories_for_prompt(recalled)
        mem_block = f"[相关记忆]\n你脑海中与当前话题相关的记忆：\n{mem_lines}"
        if detail_text:
            mem_block += f"\n\n[记忆来源原文]\n以下是相关记忆挂载的来源原文；旧记忆没有精确来源时才会按时间范围回退筛选原文：\n{detail_text}"
        history.insert(cap_idx + inject_offset, {"role": "user", "content": mem_block})
        history.insert(cap_idx + inject_offset + 1, {"role": "assistant", "content": "收到，我会自然地参考这些记忆。"})
        inject_offset += 2

    now_str = datetime.now().strftime("%Y年%m月%d日  %H:%M:%S")
    bg_block = f"系统当前的准确时间是 {now_str}"
    health_text = await build_health_summary()
    if health_text:
        bg_block += health_text
    if surfaced:
        unresolved_lines = [
            f"📌 {format_recalled_memories_for_prompt([m])[2:]}（还没做/还没去）"
            for m in surfaced
            if m.get("unresolved")
        ]
        normal_lines = [
            format_recalled_memories_for_prompt([m])
            for m in surfaced
            if not m.get("unresolved")
        ]
        mem_text = "\n".join(unresolved_lines + normal_lines)
        bg_block += f"\n\n[背景记忆]\n以下是你记得的近期事件和需要关注的事项，在对话中如果有关联可以自然提起：\n{mem_text}"
    history.insert(cap_idx + inject_offset, {"role": "user", "content": bg_block})
    history.insert(cap_idx + inject_offset + 1, {"role": "assistant", "content": "收到，我会在合适的时候自然提及。"})
    inject_offset += 2


    ai_msg_id = f"msg_{int(time.time()*1000)}"
    usage_meta: dict = {
        "_log_extra": {"model_key": model_key, "random_pool": aion_from_pool},
        "_agy_session": {"key": f"private:{conv_id}", "kind": "chat", "reset": True, "pending_ai_msg_id": ai_msg_id},
    }

    _q: asyncio.Queue = GenerationQueue()

    # 取消事件
    cancel_event = asyncio.Event()
    active_generations[conv_id] = cancel_event

    tts_streamer = None
    if body.tts_enabled and body.tts_voice:
        tts_streamer = TTSStreamer(
            ai_msg_id,
            body.tts_voice,
            manager,
            low_latency_first_chunk=resolve_model_transport_mode(model_key) == "safe_live",
        )
    manager.set_tts_fallback(body.tts_enabled, body.tts_voice)

    allow_emoji = is_capability_enabled(EMOJI_REACTION_CAPABILITY_KEY)
    allow_no_reply = is_capability_enabled(AUTONOMOUS_NO_REPLY_CAPABILITY_KEY)

    async def _bg_generate():
        full_text = ""
        visible_text = ""
        has_error = False
        error_text = None
        emitted_emoji: list[str] = []
        try:
            await _q.put({"id": ai_msg_id, "type": "start"})
            kitchen_state = {}

            async def _on_stream_emoji(emoji_val: str):
                emitted_emoji[:] = [emoji_val]
                state = await upsert_message_reaction("private", msg_id, "aion", emoji_val)
                await broadcast_reaction_update("private", conv_id, msg_id, state, queue=_q)

            async def content_stream():
                async def _raw_stream():
                    _mark_first_text = model_started()
                    async for chunk in kitchen_stream(history,
                            lambda prompts: stream_ai(prompts, model_key, usage_meta, max_tokens=body.max_tokens, cancel_event=cancel_event),
                            actor='aion', scope='private', parent_id=conv_id, query=body.content, queue=_q, state=kitchen_state, model_key=model_key):
                        if chunk.startswith(CLI_STATUS_PREFIX):
                            await _q.put({"type": "cli_status", "text": chunk[len(CLI_STATUS_PREFIX):]})
                            yield StreamActivity()
                            continue
                        _mark_first_text(chunk)
                        yield chunk

                async for out_chunk in intercept_reaction_stream(
                    _raw_stream(),
                    allow_emoji=allow_emoji,
                    allow_no_reply=allow_no_reply,
                    on_emoji=_on_stream_emoji,
                ):
                    yield out_chunk

            stream_result, visible_text, _used_fallback, manual_retry = await _consume_chat_realtime_stream(
                content_stream,
                _q,
                model_key=model_key,
                tts_streamer=tts_streamer,
            )
            if manual_retry:
                await _save_stopped_chat_reply(conv_id, ai_msg_id, visible_text, stream_result, _q)
                return
            full_text = stream_result.committed_text
            safety_notice = stream_result.notice
            has_error = stream_result.stop_reason is not None
            error_text = stream_result.diagnostic_error or stream_result.stop_reason

            stripped = full_text.strip()
            if not has_error and _is_ai_error_text(stripped):
                has_error = True
                error_text = stripped
            if not has_error:
                resolved_text = await _finalize_private_reactions(
                    full_text,
                    conv_id=conv_id,
                    target_user_msg_id=msg_id,
                    allow_emoji=allow_emoji,
                    allow_no_reply=allow_no_reply,
                    queue=_q,
                    ai_msg_id=ai_msg_id,
                    tts_streamer=tts_streamer,
                    emitted_emoji=emitted_emoji,
                )
                if resolved_text is None:
                    return
                full_text = resolved_text
            if safety_notice:
                full_text = f"{full_text}\n\n[{safety_notice}]".strip()

            if not has_error and await _start_private_memory_search_if_requested(
                full_text, conv_id=conv_id, model_key=model_key,
                original_question=body.content, queue=_q, ai_msg_id=ai_msg_id,
            ):
                return

            music_matches = MUSIC_CMD_PATTERN.findall(full_text)
            music_cards = []
            if music_matches:
                for keyword in music_matches:
                    keyword = keyword.strip()
                    try:
                        results = await asyncio.to_thread(search_songs, keyword, limit=5)
                        if results:
                            song = results[0]
                            song["audio_url"] = await asyncio.to_thread(get_audio_url, song["id"])
                            song["candidates"] = results[1:4]
                            music_cards.append(song)
                    except Exception:
                        pass
                full_text = MUSIC_CMD_PATTERN.sub("", full_text).strip()

            full_text = await process_pat_commands(
                full_text, source_type="private", source_id=conv_id,
                sender="aion", source_msg_id=ai_msg_id,
            )
            full_text = await process_rps_commands(
                full_text, source_type="private", source_id=conv_id,
                sender="aion", source_msg_id=ai_msg_id,
            )
            full_text = await process_game_invites(
                full_text, source_type="private", source_id=conv_id,
                sender="aion", source_msg_id=ai_msg_id,
            )
            full_text = await process_ambience_commands(
                full_text,
                sender="aion",
                save_system_message=lambda text: _desktop_presence_sys_msg(
                    conv_id, text, after_msg_id=ai_msg_id
                ),
            )
            full_text = await process_desktop_commands(
                full_text,
                sender="aion",
                save_system_message=lambda text: _desktop_presence_sys_msg(
                    conv_id, text, after_msg_id=ai_msg_id
                ),
            )
            full_text = await process_agy_handoff_commands(
                full_text,
                sender="aion",
                source_type="private",
                source_id=conv_id,
                source_msg_id=ai_msg_id,
                save_system_message=lambda text: _desktop_presence_sys_msg(
                    conv_id, text, after_msg_id=ai_msg_id
                ),
            )
            full_text = await process_compositions(
                full_text, source_type="private", source_id=conv_id,
                sender="aion", source_msg_id=ai_msg_id,
            )
            full_text = await process_band_vibration(
                full_text,
                source_type="private",
                source_id=conv_id,
                source_msg_id=ai_msg_id,
            )
            full_text = await process_hug_pillow_commands(
                full_text,
                source_type="private",
                source_id=conv_id,
                source_msg_id=ai_msg_id,
                sender="aion",
                save_system_message=lambda text: _hug_pillow_sys_msg(
                    conv_id, text, after_msg_id=ai_msg_id
                ),
            )

            from svakom_ai import process_commands as process_svakom_commands
            full_text = await process_svakom_commands(full_text, ai_msg_id, conv_id=conv_id)
            from ankni_ai import process_commands as process_ankni_commands
            full_text = await process_ankni_commands(full_text, ai_msg_id, conv_id=conv_id)
            toy_matches = TOY_CMD_PATTERN.findall(full_text) if allow_legacy_toy() else []
            full_text = TOY_CMD_PATTERN.sub("", full_text)
            if toy_matches and allow_legacy_toy():
                full_text = TOY_CMD_PATTERN.sub("", full_text).strip()

            pet_matches = PET_CMD_PATTERN.findall(full_text)
            if pet_matches:
                full_text = PET_CMD_PATTERN.sub("", full_text).strip()

            cam_triggered = CAM_CHECK_CMD in full_text
            if cam_triggered:
                full_text = full_text.replace(CAM_CHECK_CMD, "").strip()

            activity_match = ACTIVITY_CHECK_PATTERN.search(full_text)
            activity_n = 0
            if activity_match:
                try:
                    activity_n = int(activity_match.group(1))
                except (ValueError, IndexError):
                    activity_n = 6
                activity_n = max(1, min(12, activity_n)) if activity_n > 0 else 6
                full_text = ACTIVITY_CHECK_PATTERN.sub("", full_text).strip()

            web_search_matches = WEB_SEARCH_CMD_PATTERN.findall(full_text)
            web_extract_matches = WEB_EXTRACT_CMD_PATTERN.findall(full_text)
            if web_search_matches or web_extract_matches:
                full_text = clean_web_command_text(full_text)

            poi_matches = POI_SEARCH_PATTERN.findall(full_text)
            if poi_matches:
                full_text = POI_SEARCH_PATTERN.sub("", full_text).strip()

            video_call_triggered = VIDEO_CALL_CMD in full_text
            if video_call_triggered:
                full_text = full_text.replace(VIDEO_CALL_CMD, "").strip()

            selfie_match = SELFIE_CMD_PATTERN.search(full_text)
            draw_match = DRAW_CMD_PATTERN.search(full_text)
            image_gen_prompt = None
            image_gen_is_selfie = False
            if selfie_match:
                image_gen_prompt = selfie_match.group(1).strip()
                image_gen_is_selfie = True
                full_text = SELFIE_CMD_PATTERN.sub("", full_text).strip()
            elif draw_match:
                image_gen_prompt = draw_match.group(1).strip()
                full_text = DRAW_CMD_PATTERN.sub("", full_text).strip()

            full_text, song_gen_prompt = _extract_song_gen_prompt(full_text)
            if song_gen_prompt:
                full_text = clean_song_visible_reply(full_text)

            full_text = await process_schedule_commands(full_text, conv_id, after_msg_id=ai_msg_id)
            full_text = await _process_home_commands(full_text)
            full_text, luckin_results = await handle_luckin_commands(full_text)
            full_text = await _process_private_wechat_commands(full_text, conv_id, ai_msg_id)
            full_text, _lounge_visits = await handle_lounge_visit_commands(
                full_text,
                actor_id="aion",
                user_text=body.content,
                start_visit=lambda actor_id, friend_id, topic: _start_private_lounge_visit(
                    actor_id, friend_id, topic, conv_id=conv_id, ai_msg_id=ai_msg_id
                ),
            )

            moment_matches = MOMENT_CMD_PATTERN.findall(full_text)
            if moment_matches:
                full_text = MOMENT_CMD_PATTERN.sub("", full_text).strip()
                for mt_content, mt_reply in moment_matches:
                    mt_content = mt_content.strip()
                    if mt_content:
                        mt_now = time.time()
                        mt_id = f"mt_{int(mt_now*1000)}"
                        expect = 1 if mt_reply == "true" else 0
                        async with get_db() as mt_db:
                            await mt_db.execute(
                                "INSERT INTO moments (id, author, content, source_conv, source_msg_id, expect_reply, created_at) VALUES (?,?,?,?,?,?,?)",
                                (mt_id, "aion", mt_content, conv_id, ai_msg_id, expect, mt_now)
                            )
                            await mt_db.commit()
                        mt_data = {"type": "moment_new", "data": {
                            "id": mt_id, "author": "aion", "content": mt_content,
                            "expect_reply": expect, "created_at": mt_now,
                            "comments": [], "reactions": [],
                        }}
                        await _q.put(mt_data)
                        await manager.broadcast(mt_data)
                        if expect:
                            from routes.moments import _trigger_ai_replies
                            spawn_generation_task(_trigger_ai_replies(mt_id, exclude_author="aion"), background=True)

            memory_matches = MEMORY_CMD_PATTERN.findall(full_text)
            if memory_matches:
                full_text = MEMORY_CMD_PATTERN.sub("", full_text).strip()
                for mem_content in memory_matches:
                    mem_content = mem_content.strip()
                    if mem_content:
                        mem_now = time.time()
                        mem_id = f"mem_{int(mem_now*1000)}"
                        vec = await get_embedding(mem_content)
                        async with get_db() as mem_db:
                            await mem_db.execute(
                                "INSERT INTO memories (id, content, type, created_at, source_conv, embedding, keywords, importance, source_start_ts, source_end_ts, unresolved) "
                                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                                (mem_id, mem_content, "重要事件", mem_now, conv_id,
                                 _pack_embedding(vec) if vec else None, '', 0.5, None, None, 0)
                            )
                            await mem_db.commit()
                        mem_data = {"id": mem_id, "content": mem_content, "type": "重要事件",
                                    "created_at": mem_now, "keywords": "", "importance": 0.5,
                                    "source_start_ts": None, "source_end_ts": None}
                        await manager.broadcast({"type": "memory_added", "data": mem_data})
                        mr_data = {'type': 'memory_record', 'msg_id': ai_msg_id, 'content': mem_content, 'mem_id': mem_id}
                        await _q.put(mr_data)
                        await manager.broadcast({"type": "memory_record", "data": mr_data})

            full_text = await _process_wish_commands(
                full_text,
                author="aion",
                source_type="chat_command",
                source_ref=f"{conv_id}:{ai_msg_id}",
            )

            full_text, supervision_command = await queue_app_supervision_reply_command(
                full_text,
                source_message_id=ai_msg_id,
                role_id="aion",
                source_kind="private",
                source_ref=conv_id,
            )

            full_text, kitchen_atts = await finish_kitchen_reply(full_text, actor='aion', state=kitchen_state)
            full_text = await process_widget_control_commands(full_text, "aion")
            full_text = _visible_ai_text(full_text)

            # 检测 [转账：N元] 指令 — AI 转账入账（不从 full_text 中剥离，前端渲染卡片需要）
            transfer_matches = TRANSFER_CMD_PATTERN.findall(full_text)
            for t_amount_str in transfer_matches:
                try:
                    t_val = float(t_amount_str)
                    if t_val > 0:
                        _a_n = wb.get('ai_name', 'AI')
                        _u_n = wb.get('user_name', '用户')
                        async with get_db() as t_db:
                            t_now = time.time()
                            t_id = f"wt_{int(t_now*1000)}"
                            await t_db.execute(
                                "INSERT INTO bookkeeping (id, record_type, amount, description, created_at) VALUES (?,?,?,?,?)",
                                (t_id, 'wallet_ai', -t_val, f'{_a_n}转账给{_u_n} {t_val}元', t_now)
                            )
                            await t_db.commit()
                        await manager.broadcast({"type": "wallet_update"})
                        print(f"[WALLET] AI 转账: -{t_val}元")
                except (ValueError, Exception):
                    pass

            music_atts = [{"type": "music", "name": s["name"], "artist": s["artist"], "id": s["id"]} for s in music_cards] if music_cards else []
            full_text, image_atts = _extract_reply_image_attachments(full_text)
            reply_atts = _dedupe_attachments(music_atts + luckin_payment_attachments(luckin_results) + image_atts + kitchen_atts)
            reply_atts = await _with_link_previews(full_text, reply_atts)
            full_text = strip_urls_for_message(full_text)
            reply_atts = await with_band_vibration_attachment(ai_msg_id, reply_atts)
            att_json = json.dumps(reply_atts, ensure_ascii=False) if reply_atts else ""

            now2 = time.time()
            async with get_db() as db2:
                await _insert_private_assistant_message(
                    db2,
                    msg_id=ai_msg_id,
                    conv_id=conv_id,
                    content=full_text,
                    created_at=now2,
                    attachments_json=att_json,
                    reasoning_content=usage_meta.get("reasoning_content", "").strip(),
                    model_key=model_key,
                )
                await db2.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now2, conv_id))
                await db2.commit()

            ai_msg = {"id": ai_msg_id, "conv_id": conv_id, "role": "assistant", "content": full_text, "created_at": now2, "attachments": reply_atts, "reasoning_content": usage_meta.get("reasoning_content", "").strip(), "model_key": model_key}
            await manager.broadcast({"type": "msg_created", "data": ai_msg})
            await broadcast_app_supervision_command(supervision_command)
            await export_conversation(conv_id)

            if toy_matches and allow_legacy_toy():
                toy_data = {'type': 'toy_command', 'commands': toy_matches, 'msg_id': ai_msg_id, 'epoch': toy_selection_state()['epoch']}
                await _q.put(toy_data)
                await manager.broadcast({"type": "toy_command", "data": toy_data})
                await _toy_sys_msg(conv_id, toy_matches)

            if pet_matches and _is_pet_available():
                await manager.broadcast({"type": "pet_command", "data": {"action": pet_matches[-1].lower()}})

            if cam_triggered:
                cam_data = build_monitor_alert_data('监控查看', type='cam_check', conv_id=conv_id, model_key=model_key, msg_id=ai_msg_id)
                await _q.put(cam_data)
                await manager.broadcast({"type": "cam_check", "data": cam_data})
                spawn_generation_task(_delayed_cam_check(conv_id, model_key), background=True)

            if poi_matches:
                poi_data = {'type': 'poi_search', 'conv_id': conv_id, 'categories': poi_matches, 'msg_id': ai_msg_id}
                await _q.put(poi_data)
                await manager.broadcast({"type": "poi_search", "data": poi_data})
                spawn_generation_task(perform_poi_check(conv_id, model_key, poi_matches), background=True)

            if web_search_matches or web_extract_matches:
                web_data = {
                    'type': 'web_search',
                    'conv_id': conv_id,
                    'searches': web_search_matches,
                    'extracts': web_extract_matches,
                    'msg_id': ai_msg_id,
                }
                await _q.put(web_data)
                await manager.broadcast({"type": "web_search", "data": web_data})
                await _web_search_sys_msg(conv_id, web_search_matches, web_extract_matches, after_msg_id=ai_msg_id)
                spawn_generation_task(perform_web_search_check(conv_id, model_key, web_search_matches, web_extract_matches), background=True)

            if activity_n > 0:
                activity_data = {'type': 'activity_check', 'conv_id': conv_id, 'n': activity_n, 'msg_id': ai_msg_id}
                await _q.put(activity_data)
                await manager.broadcast({"type": "activity_check", "data": activity_data})
                spawn_generation_task(perform_activity_check(conv_id, model_key, activity_n), background=True)

            if video_call_triggered:
                vc_data = {'type': 'video_call_incoming', 'conv_id': conv_id, 'msg_id': ai_msg_id}
                await _q.put(vc_data)
                await _video_call_incoming_sys_msg(conv_id)
                spawn_generation_task(_delayed_video_call(vc_data), background=True)

            if music_cards:
                desktop_handled = await maybe_play_desktop_music(music_cards[0], actor="aion", source="music_cmd")
                music_data = {'type': 'music', 'msg_id': ai_msg_id, 'cards': music_cards, 'desktop_handled': desktop_handled}
                await _q.put(music_data)
                await manager.broadcast({"type": "music", "data": music_data})
                await _music_sys_msg(conv_id, music_cards)

            if image_gen_prompt:
                spawn_generation_task(_do_image_gen(conv_id, ai_msg_id, image_gen_prompt, image_gen_is_selfie, user_references=user_ref_images), background=True)

            if song_gen_prompt:
                sg_data = {'type': 'song_gen_start', 'conv_id': conv_id, 'msg_id': ai_msg_id}
                await _q.put(sg_data)
                await manager.broadcast({"type": "song_gen_start", "data": sg_data})
                spawn_generation_task(_do_song_gen(conv_id, ai_msg_id, song_gen_prompt), background=True)

            debug_data = {
                "type": "debug",
                "model": model_key,
                "model_key": model_key,
                "random_pool": aion_from_pool,
                "msg_id": ai_msg_id,
                "recall_keywords": recall_keywords_str,
                "recall_query": recall_query,
                "recall_topic": topic,
                "is_search_needed": is_search_needed,
                "recalled_memories": debug_recalled,
                "debug_top6": debug_top6_data,
                "usage": {k: v for k, v in usage_meta.items() if not k.startswith("_")} or None,
                "has_error": has_error,
                "error_text": error_text if has_error else None,
            }
            await emit_chat_debug(_q, debug_data, manager)
        except Exception:
            import traceback
            traceback.print_exc()
        finally:
            if active_generations.get(conv_id) is cancel_event:
                active_generations.pop(conv_id, None)
            if tts_streamer:
                try:
                    await tts_streamer.flush()
                except Exception:
                    pass
            await _q.put({"type": "done"})

    spawn_generation_task(_bg_generate())

    return StreamingResponse(
        stream_generation_queue(_q),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )

# ── 发送消息 + AI 回复（SSE 流式） ────────────────
@router.post("/api/conversations/{conv_id}/send")
@cancellable("private", _save_cancelled_reply)
async def send_message(conv_id: str, body: MsgCreate):
    await validate_send('private', conv_id, body.rps_round_id)
    # 记录最后发消息的客户端 ID
    if body.client_id:
        manager.set_last_sender(body.client_id)
    # Aion 侧：用户在 Aion 私聊发消息
    now = time.time()
    msg_id = f"msg_{int(now*1000)}"

    if body.rps_event_id:
        user_msg, _ = await notification_message("private", conv_id, body.rps_event_id)
        msg_id, now = user_msg["id"], user_msg["created_at"]
        user_atts = user_msg["attachments"]
        body.content = user_msg["content"]
        duplicate_msg = None
    else:
        user_atts = await _with_link_previews(body.content, body.attachments, resolve_xhs=True)
        import xhs_lite
        saved_user_content = xhs_lite.strip_xhs_share_text(body.content, user_atts)
        if body.theater_session_id:
            user_atts.append({'type':'kitchen_excluded'})
        att_json = json.dumps(user_atts, ensure_ascii=False) if user_atts else "[]"
        dedupe_key = build_message_dedupe_key(
            target_type="private",
            target_id=conv_id,
            sender="user",
            content=body.content,
            attachments=body.attachments + ([{'type': 'rps_dedupe', 'round_id': body.rps_round_id}] if body.rps_round_id else []),
        )
        duplicate_msg = None
        async with get_db() as db:
            db.row_factory = __import__('aiosqlite').Row
            duplicate = await reserve_message_ingress(
                db,
                dedupe_key=dedupe_key,
                target_type="private",
                target_id=conv_id,
                message_id=msg_id,
                now=now,
            )
            if duplicate:
                cur = await db.execute("SELECT * FROM messages WHERE id=?", (duplicate.get("message_id", ""),))
                row = await cur.fetchone()
                if row:
                    duplicate_msg = _message_dict_from_row(row)
                else:
                    await db.execute("DELETE FROM message_ingress_dedupe WHERE dedupe_key=?", (dedupe_key,))
                    duplicate = await reserve_message_ingress(
                        db,
                        dedupe_key=dedupe_key,
                        target_type="private",
                        target_id=conv_id,
                        message_id=msg_id,
                        now=now,
                    )
            if not duplicate_msg:
                await db.execute(
                    "INSERT INTO messages (id, conv_id, role, content, created_at, attachments) VALUES (?,?,?,?,?,?)",
                    (msg_id, conv_id, "user", saved_user_content, now, att_json)
                )
                await db.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, conv_id))
            await db.commit()

    await record_aion_private_active()
    if duplicate_msg:
        duplicate_msg['duplicate'] = True
        await manager.broadcast({"type": "msg_created", "data": duplicate_msg})
        return _done_streaming_response()

    if not body.rps_event_id:
        user_msg = {"id": msg_id, "conv_id": conv_id, "role": "user", "content": saved_user_content,
                    "created_at": now, "attachments": user_atts}
        user_msg, _ = await attach_to_message('private', conv_id, user_msg, body.rps_round_id)
        user_atts = user_msg['attachments']
    await manager.broadcast({"type": "msg_created", "data": user_msg})

    # 用户发消息时重置哨兵巡逻计时器
    cam.reset_patrol_timer()

    # 检测用户消息中的 [转账：N元] → 入账
    user_transfer_matches = TRANSFER_CMD_PATTERN.findall(body.content)
    for t_amount_str in user_transfer_matches:
        try:
            t_val = float(t_amount_str)
            _wb_t = load_worldbook()
            _u_name = _wb_t.get('user_name', '用户')
            _a_name = _wb_t.get('ai_name', 'AI')
            async with get_db() as t_db:
                t_now = time.time()
                t_id = f"wt_{int(t_now*1000)}"
                await t_db.execute(
                    "INSERT INTO bookkeeping (id, record_type, amount, description, created_at) VALUES (?,?,?,?,?)",
                    (t_id, 'wallet_user', t_val, f'{_u_name}转账 {t_val}元', t_now)
                )
                await t_db.commit()
            await manager.broadcast({"type": "wallet_update"})
            print(f"[WALLET] 用户转账: {t_val}元")
        except (ValueError, Exception):
            pass

    async with get_db() as db:
        db.row_factory = __import__('aiosqlite').Row
        cur = await db.execute("SELECT model FROM conversations WHERE id=?", (conv_id,))
        conv = await cur.fetchone()
        model_key, aion_from_pool = _resolve_private_chat_model(
            conv["model"] if conv else DEFAULT_MODEL,
            allow_random=not bool(body.theater_session_id),
        )

    # ── 合并私聊 + 群聊消息为统一时间线 ──
    merged = await fetch_merged_timeline("aion", body.context_limit, conv_id=conv_id)
    history = render_merged_timeline(await with_family_dynamics(merged), "aion")
    user_ref_images = collect_user_reference_images(history)

    # 图片保留最近一轮用户上下文
    # 语音消息处理：历史语音消息用转写文本替代音频文件，当前消息保留音频原件
    _process_voice_attachments_in_history(history)

    # 本地前置路由：取最近实际对话用于记忆查询
    # 语音消息此时 content 已包含转写文本，哨兵直接分析文本
    actual_recent = [m for m in history if m["role"] in ("user", "assistant")
                     and not m.get("_family_dynamic") and m.get("_timeline_source") != "peer_dm"][-3:]

    wb = load_worldbook()
    ai_name = wb.get("ai_name") or "AI"
    user_name = wb.get("user_name") or "用户"
    prefix = []
    if wb.get("ai_persona"):
        prefix.append({"role": "system", "content": f"[系统设定 - {ai_name}人设]\n{wb['ai_persona']}"})
    if wb.get("user_persona"):
        prefix.append({"role": "system", "content": f"[系统设定 - {user_name}信息]\n{wb['user_persona']}"})
    if wb.get("system_prompt") and wb.get("system_prompt_enabled", True):
        prefix.append({"role": "system", "content": f"[系统提示]\n{wb['system_prompt']}"})
    if prefix:
        history = prefix + history

    # ── 构建注入块（顺序：prefix → 系统能力 → 当前时间 → 背景记忆 → 相关记忆 → 上下文）──
    # 人设+系统能力 内容稳定可命中缓存，当前时间为缓存分界点，之后全是动态内容

    cap_idx = len(prefix) if prefix else 0
    inject_offset = 0  # 记录已注入的消息对数，用于计算后续插入位置

    allow_emoji = is_capability_enabled(EMOJI_REACTION_CAPABILITY_KEY)
    allow_no_reply = (
        is_capability_enabled(AUTONOMOUS_NO_REPLY_CAPABILITY_KEY)
        and not body.theater_session_id
        and not body.rps_round_id
        and not body.rps_event_id
        and not body.fast_mode
    )
    private_excluded_caps = (
        {AUTONOMOUS_NO_REPLY_CAPABILITY_KEY} if not allow_no_reply else None
    )

    inject_offset = await _insert_private_ability_block(
        history,
        cap_idx,
        inject_offset,
        user_name=user_name,
        ai_name=ai_name,
        model_key=model_key,
        whisper_mode=body.whisper_mode,
        conv_id=conv_id,
        excluded_capabilities=private_excluded_caps,
    )

    # 1.5 注入剧场·场外求助上下文（如果有）
    theater_session = None
    if body.theater_session_id:
        from ghost_forest import load_session as gf_load_session, build_game_state_summary, save_session as gf_save_session, STAT_LABELS
        theater_session = gf_load_session(body.theater_session_id)
        if theater_session:
            state_summary = build_game_state_summary(theater_session)
            # 最近 1-2 轮剧情
            story = theater_session.get("story", [])
            recent_narration = ""
            for entry in story[-2:]:
                recent_narration += f"【第{entry['round']}轮】\n{entry.get('narration', '')}\n\n"
            # 当前选项
            last_story = story[-1] if story else None
            options_text = ""
            if last_story and last_story.get("options") and not last_story.get("chosen"):
                opts = []
                for opt in last_story["options"]:
                    stat_name = STAT_LABELS.get(opt.get("stat", ""), opt.get("stat", ""))
                    dc = opt.get("dc", 0)
                    opts.append(f"{opt['key']}. {opt['text']}（{stat_name} DC{dc}）" if dc > 0 else f"{opt['key']}. {opt['text']}（幸运裸骰）")
                options_text = "\n".join(opts)

            theater_block = f"""[剧场·场外求助]
你的伴侣正在玩「奥罗斯幽林」TRPG游戏，以下是当前状态：
{state_summary}

【当前剧情】
{recent_narration.strip()}"""
            if options_text:
                theater_block += f"\n\n【当前面临的选项】\n{options_text}"
            theater_block += """

如果你愿意帮助，可以在回复中使用以下指令（可多个）：
- [剧场属性：属性名 +N] 或 [剧场属性：属性名 -N]  修改属性（属性名可以是：hp、力量、敏捷、智力、魅力、幸运）
- [剧场道具：道具名]  赠送道具"""

            history.insert(cap_idx + inject_offset, {"role": "user", "content": theater_block})
            history.insert(cap_idx + inject_offset + 1, {"role": "assistant", "content": "收到，我了解当前的游戏状况了。"})
            inject_offset += 2

    # 2. 本地前置路由 + 记忆召回（fast_mode 时跳过以加快语音聊天响应）
    recall_keywords_str = ""
    recalled = []
    detail_text = ""
    topic = ""
    is_search_needed = False
    recall_query = ""
    debug_top6 = []
    debug_top6_data = []
    debug_recalled = []

    if body.fast_mode:
        # ── 快速模式：仅注入当前时间，跳过哨兵和记忆 ──
        now_str = datetime.now().strftime("%Y年%m月%d日  %H:%M:%S")
        bg_block = f"系统当前的准确时间是 {now_str}"
        health_text = await build_health_summary()
        if health_text:
            bg_block += health_text
        history.insert(cap_idx + inject_offset, {"role": "user", "content": bg_block})
        history.insert(cap_idx + inject_offset + 1, {"role": "assistant", "content": "收到。"})
        inject_offset += 2
    else:
        # ── 正常模式：本地路由 + 完整 RAG 流程 ──
        digest_result = await instant_digest(actual_recent)
        recall_keywords = digest_result.get("keywords", [])
        recall_keywords_str = "、".join(recall_keywords) if recall_keywords else ""
        topic = digest_result.get("topic", "")
        is_search_needed = digest_result.get("is_search_needed", False)

        # 3. 并行执行：背景记忆浮现 + 向量召回（两者都只依赖 instant_digest 的结果，互不依赖）
        recall_query = _build_recall_query(
            topic,
            recall_keywords,
            query_text=body.content,
            recent_messages=actual_recent,
            status=digest_result.get("status", ""),
        )

        async def _do_surfacing():
            return await build_surfacing_memories(topic, recall_keywords)

        async def _do_recall():
            if recall_query:
                return await recall_memories(recall_query, query_keywords=recall_keywords, min_results=3)
            return [], []

        (surfaced, surfaced_ids), (recalled, debug_top6) = await asyncio.gather(
            _do_surfacing(), _do_recall()
        )

        # 4. RAG 精确召回（与背景记忆去重，使用已并行获取的结果）
        if recall_query:
            recalled = [r for r in recalled if r["id"] not in surfaced_ids][:5]
            # 如果需要补充记忆证据
            if (is_search_needed or digest_result.get("require_detail")) and recalled:
                detail_text = await fetch_source_details(recalled, recall_keywords)

        debug_recalled = [{"content": m["content"], "type": m["type"], "score": m["score"],
                           "vec_sim": m.get("vec_sim"), "kw_score": m.get("kw_score"),
                           "importance": m.get("importance")} for m in recalled] if recalled else []
        debug_top6_data = [{"content": m["content"], "score": m["score"],
                            "vec_sim": m.get("vec_sim"), "kw_score": m.get("kw_score"),
                            "importance": m.get("importance")} for m in debug_top6] if debug_top6 else []
        # 5. 注入向量匹配到的相关记忆（位于静态前缀之后、时间块之前）
        if recalled:
            mem_lines = format_recalled_memories_for_prompt(recalled)
            mem_block = f"[相关记忆]\n你脑海中与当前话题相关的记忆：\n{mem_lines}"
            if detail_text:
                mem_block += f"\n\n[记忆来源原文]\n以下是相关记忆挂载的来源原文；旧记忆没有精确来源时才会按时间范围回退筛选原文：\n{detail_text}"
            history.insert(cap_idx + inject_offset, {"role": "user", "content": mem_block})
            history.insert(cap_idx + inject_offset + 1, {"role": "assistant", "content": "收到，我会自然地参考这些记忆。"})
            inject_offset += 2

        # 6. 最后注入动态当前时间 + 健康数据 + 背景记忆（紧贴 30 轮时间线之前）
        now_str = datetime.now().strftime("%Y年%m月%d日  %H:%M:%S")
        bg_block = f"系统当前的准确时间是 {now_str}"
        health_text = await build_health_summary()
        if health_text:
            bg_block += health_text
        if surfaced:
            unresolved_lines = [
                f"📌 {format_recalled_memories_for_prompt([m])[2:]}（还没做/还没去）"
                for m in surfaced
                if m.get("unresolved")
            ]
            normal_lines = [
                format_recalled_memories_for_prompt([m])
                for m in surfaced
                if not m.get("unresolved")
            ]
            mem_text = "\n".join(unresolved_lines + normal_lines)
            bg_block += f"\n\n[背景记忆]\n以下是你记得的近期事件和需要关注的事项，在对话中如果有关联可以自然提起：\n{mem_text}"
        history.insert(cap_idx + inject_offset, {"role": "user", "content": bg_block})
        history.insert(cap_idx + inject_offset + 1, {"role": "assistant", "content": "收到，我会在合适的时候自然提及。"})
        inject_offset += 2

    if body.reading_ref:
        reading_ctx = await load_reading_selection_context(body.reading_ref, actor="aion")
        if reading_ctx:
            history.insert(
                cap_idx + inject_offset,
                {"role": "user", "content": f"[当前共读上下文]\n{reading_ctx}"},
            )
            history.insert(
                cap_idx + inject_offset + 1,
                {"role": "assistant", "content": "收到，我看到这段原文和前后文了。"},
            )
            inject_offset += 2


    ai_msg_id = f"msg_{int(time.time()*1000)}"
    usage_meta: dict = {
        "_log_extra": {"model_key": model_key, "random_pool": aion_from_pool},
        "_agy_session": {"key": f"private:{conv_id}", "kind": "chat", "pending_ai_msg_id": ai_msg_id},
    }

    # ── 后台任务 + SSE 转发：AI 生成和保存在后台任务中完成，即使客户端断开也不丢失 ──
    _q: asyncio.Queue = GenerationQueue()

    # 取消事件
    cancel_event = asyncio.Event()
    active_generations[conv_id] = cancel_event

    # 创建 TTS streamer（如果请求方开了 TTS）
    tts_streamer = None
    if body.tts_enabled and body.tts_voice:
        tts_streamer = TTSStreamer(
            ai_msg_id,
            body.tts_voice,
            manager,
            low_latency_first_chunk=resolve_model_transport_mode(model_key) == "safe_live",
        )
    # 同步备用 TTS 状态，供 cam_check / schedule 等服务端触发场景使用
    manager.set_tts_fallback(body.tts_enabled, body.tts_voice)

    async def _bg_generate():
        """后台任务：AI 流式生成 → 后处理 → 存 DB → WS 广播。始终运行到结束。"""
        full_text = ""
        visible_text = ""
        has_error = False
        error_text = None
        emitted_emoji: list[str] = []
        try:
            await _q.put({"id": ai_msg_id, "type": "start"})
            kitchen_state = {}

            async def _on_stream_emoji(emoji_val: str):
                emitted_emoji[:] = [emoji_val]
                state = await upsert_message_reaction("private", msg_id, "aion", emoji_val)
                await broadcast_reaction_update("private", conv_id, msg_id, state, queue=_q)

            async def content_stream():
                async def _raw_stream():
                    _mark_first_text = model_started()
                    async for chunk in kitchen_stream(history,
                            lambda prompts: stream_ai(prompts, model_key, usage_meta, max_tokens=body.max_tokens, cancel_event=cancel_event),
                            actor='aion', scope='private', parent_id=conv_id, query=body.content, queue=_q, state=kitchen_state, model_key=model_key):
                        if chunk.startswith(CLI_STATUS_PREFIX):
                            await _q.put({"type": "cli_status", "text": chunk[len(CLI_STATUS_PREFIX):]})
                            yield StreamActivity()
                            continue
                        _mark_first_text(chunk)
                        yield chunk

                async for out_chunk in intercept_reaction_stream(
                    _raw_stream(),
                    allow_emoji=allow_emoji,
                    allow_no_reply=allow_no_reply,
                    on_emoji=_on_stream_emoji,
                ):
                    yield out_chunk

            stream_result, visible_text, _used_fallback, manual_retry = await _consume_chat_realtime_stream(
                content_stream,
                _q,
                model_key=model_key,
                tts_streamer=tts_streamer,
            )
            if manual_retry:
                await _save_stopped_chat_reply(conv_id, ai_msg_id, visible_text, stream_result, _q)
                return
            full_text = stream_result.committed_text
            safety_notice = stream_result.notice
            has_error = stream_result.stop_reason is not None
            error_text = stream_result.diagnostic_error or stream_result.stop_reason

            # 检查 AI 返回的错误文本
            stripped = full_text.strip()
            if not has_error and _is_ai_error_text(stripped):
                has_error = True
                error_text = stripped
            if not has_error:
                resolved_text = await _finalize_private_reactions(
                    full_text,
                    conv_id=conv_id,
                    target_user_msg_id=msg_id,
                    allow_emoji=allow_emoji,
                    allow_no_reply=allow_no_reply,
                    queue=_q,
                    ai_msg_id=ai_msg_id,
                    tts_streamer=tts_streamer,
                    emitted_emoji=emitted_emoji,
                )
                if resolved_text is None:
                    return
                full_text = resolved_text
            if safety_notice:
                full_text = f"{full_text}\n\n[{safety_notice}]".strip()

            if not has_error and await _start_private_memory_search_if_requested(
                full_text, conv_id=conv_id, model_key=model_key,
                original_question=body.content, queue=_q, ai_msg_id=ai_msg_id,
            ):
                return

            # 检测 [MUSIC:xxx] 指令 → 搜索歌曲并推送卡片数据
            music_matches = MUSIC_CMD_PATTERN.findall(full_text)
            music_cards = []
            if music_matches:
                for keyword in music_matches:
                    keyword = keyword.strip()
                    try:
                        results = await asyncio.to_thread(search_songs, keyword, limit=5)
                        if results:
                            song = results[0]
                            song["audio_url"] = await asyncio.to_thread(get_audio_url, song["id"])
                            song["candidates"] = results[1:4]
                            music_cards.append(song)
                    except Exception:
                        pass
                full_text = MUSIC_CMD_PATTERN.sub("", full_text).strip()

            full_text = await process_pat_commands(
                full_text, source_type="private", source_id=conv_id,
                sender="aion", source_msg_id=ai_msg_id,
            )
            full_text = await process_rps_commands(
                full_text, source_type="private", source_id=conv_id,
                sender="aion", source_msg_id=ai_msg_id,
            )
            full_text = await process_game_invites(
                full_text, source_type="private", source_id=conv_id,
                sender="aion", source_msg_id=ai_msg_id,
            )
            full_text = await process_ambience_commands(
                full_text,
                sender="aion",
                save_system_message=lambda text: _desktop_presence_sys_msg(
                    conv_id, text, after_msg_id=ai_msg_id
                ),
            )
            full_text = await process_desktop_commands(
                full_text,
                sender="aion",
                save_system_message=lambda text: _desktop_presence_sys_msg(
                    conv_id, text, after_msg_id=ai_msg_id
                ),
            )
            full_text = await process_agy_handoff_commands(
                full_text,
                sender="aion",
                source_type="private",
                source_id=conv_id,
                source_msg_id=ai_msg_id,
                save_system_message=lambda text: _desktop_presence_sys_msg(
                    conv_id, text, after_msg_id=ai_msg_id
                ),
            )
            full_text = await process_compositions(
                full_text, source_type="private", source_id=conv_id,
                sender="aion", source_msg_id=ai_msg_id,
            )
            full_text = await process_band_vibration(
                full_text,
                source_type="private",
                source_id=conv_id,
                source_msg_id=ai_msg_id,
            )
            full_text = await process_hug_pillow_commands(
                full_text,
                source_type="private",
                source_id=conv_id,
                source_msg_id=ai_msg_id,
                sender="aion",
                save_system_message=lambda text: _hug_pillow_sys_msg(
                    conv_id, text, after_msg_id=ai_msg_id
                ),
            )

            # 检测 [TOY:x] 指令
            from svakom_ai import process_commands as process_svakom_commands
            full_text = await process_svakom_commands(full_text, ai_msg_id, conv_id=conv_id)
            from ankni_ai import process_commands as process_ankni_commands
            full_text = await process_ankni_commands(full_text, ai_msg_id, conv_id=conv_id)
            toy_matches = TOY_CMD_PATTERN.findall(full_text) if allow_legacy_toy() else []
            full_text = TOY_CMD_PATTERN.sub("", full_text)
            if toy_matches and allow_legacy_toy():
                full_text = TOY_CMD_PATTERN.sub("", full_text).strip()

            # 检测 [PET:xxx] 桌宠指令
            pet_matches = PET_CMD_PATTERN.findall(full_text)
            if pet_matches:
                full_text = PET_CMD_PATTERN.sub("", full_text).strip()

            # 检测 [CAM_CHECK] 指令
            cam_triggered = CAM_CHECK_CMD in full_text
            if cam_triggered:
                full_text = full_text.replace(CAM_CHECK_CMD, "").strip()

            # 检测 [查看动态:n] 指令
            activity_match = ACTIVITY_CHECK_PATTERN.search(full_text)
            activity_n = 0
            if activity_match:
                try:
                    activity_n = int(activity_match.group(1))
                except (ValueError, IndexError):
                    activity_n = 6
                activity_n = max(1, min(12, activity_n)) if activity_n > 0 else 6
                full_text = ACTIVITY_CHECK_PATTERN.sub("", full_text).strip()

            web_search_matches = WEB_SEARCH_CMD_PATTERN.findall(full_text)
            web_extract_matches = WEB_EXTRACT_CMD_PATTERN.findall(full_text)
            if web_search_matches or web_extract_matches:
                full_text = clean_web_command_text(full_text)

            # 检测 [POI_SEARCH:xxx] 指令 → 标记，后续触发自动搜索+追加回复
            poi_matches = POI_SEARCH_PATTERN.findall(full_text)
            if poi_matches:
                full_text = POI_SEARCH_PATTERN.sub("", full_text).strip()

            # 检测 [视频电话] 指令
            video_call_triggered = VIDEO_CALL_CMD in full_text
            if video_call_triggered:
                full_text = full_text.replace(VIDEO_CALL_CMD, "").strip()

            # 检测 [SELFIE:xxx] / [DRAW:xxx] 生图指令
            selfie_match = SELFIE_CMD_PATTERN.search(full_text)
            draw_match = DRAW_CMD_PATTERN.search(full_text)
            image_gen_prompt = None
            image_gen_is_selfie = False
            if selfie_match:
                image_gen_prompt = selfie_match.group(1).strip()
                image_gen_is_selfie = True
                full_text = SELFIE_CMD_PATTERN.sub("", full_text).strip()
            elif draw_match:
                image_gen_prompt = draw_match.group(1).strip()
                full_text = DRAW_CMD_PATTERN.sub("", full_text).strip()

            # 检测日程指令（[ALARM:...], [REMINDER:...], [Monitor:...], [SCHEDULE_DEL:...], [SCHEDULE_LIST]）
            full_text, song_gen_prompt = _extract_song_gen_prompt(full_text)
            if song_gen_prompt:
                full_text = clean_song_visible_reply(full_text)
            full_text = await process_schedule_commands(full_text, conv_id, after_msg_id=ai_msg_id)
            full_text = await _process_home_commands(full_text)
            full_text, luckin_results = await handle_luckin_commands(full_text)
            full_text = await _process_private_wechat_commands(full_text, conv_id, ai_msg_id)
            full_text, _lounge_visits = await handle_lounge_visit_commands(
                full_text,
                actor_id="aion",
                user_text=body.content,
                start_visit=lambda actor_id, friend_id, topic: _start_private_lounge_visit(
                    actor_id, friend_id, topic, conv_id=conv_id, ai_msg_id=ai_msg_id
                ),
            )

            # 检测 [MOMENT:...] 朋友圈指令
            moment_matches = MOMENT_CMD_PATTERN.findall(full_text)
            if moment_matches:
                full_text = MOMENT_CMD_PATTERN.sub("", full_text).strip()
                for mt_content, mt_reply in moment_matches:
                    mt_content = mt_content.strip()
                    if mt_content:
                        mt_now = time.time()
                        mt_id = f"mt_{int(mt_now*1000)}"
                        expect = 1 if mt_reply == "true" else 0
                        async with get_db() as mt_db:
                            await mt_db.execute(
                                "INSERT INTO moments (id, author, content, source_conv, source_msg_id, expect_reply, created_at) VALUES (?,?,?,?,?,?,?)",
                                (mt_id, "aion", mt_content, conv_id, ai_msg_id, expect, mt_now)
                            )
                            await mt_db.commit()
                        mt_data = {"type": "moment_new", "data": {
                            "id": mt_id, "author": "aion", "content": mt_content,
                            "expect_reply": expect, "created_at": mt_now,
                            "comments": [], "reactions": [],
                        }}
                        await _q.put(mt_data)
                        await manager.broadcast(mt_data)
                        if expect:
                            from routes.moments import _trigger_ai_replies
                            spawn_generation_task(_trigger_ai_replies(mt_id, exclude_author="aion"), background=True)

            # 检测 [MEMORY:xxx] 记忆录入指令
            memory_matches = MEMORY_CMD_PATTERN.findall(full_text)
            if memory_matches:
                full_text = MEMORY_CMD_PATTERN.sub("", full_text).strip()
                for mem_content in memory_matches:
                    mem_content = mem_content.strip()
                    if mem_content:
                        mem_now = time.time()
                        mem_id = f"mem_{int(mem_now*1000)}"
                        vec = await get_embedding(mem_content)
                        async with get_db() as mem_db:
                            await mem_db.execute(
                                "INSERT INTO memories (id, content, type, created_at, source_conv, embedding, keywords, importance, source_start_ts, source_end_ts, unresolved) "
                                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                                (mem_id, mem_content, "重要事件", mem_now, conv_id,
                                 _pack_embedding(vec) if vec else None, '', 0.5, None, None, 0)
                            )
                            await mem_db.commit()
                        mem_data = {"id": mem_id, "content": mem_content, "type": "重要事件",
                                    "created_at": mem_now, "keywords": "", "importance": 0.5,
                                    "source_start_ts": None, "source_end_ts": None}
                        await manager.broadcast({"type": "memory_added", "data": mem_data})
                        mr_data = {'type': 'memory_record', 'msg_id': ai_msg_id, 'content': mem_content, 'mem_id': mem_id}
                        await _q.put(mr_data)
                        await manager.broadcast({"type": "memory_record", "data": mr_data})
                        print(f"[MEMORY] AI 主动录入记忆: {mem_content[:50]}")

            full_text = await _process_wish_commands(
                full_text,
                author="aion",
                source_type="chat_command",
                source_ref=f"{conv_id}:{ai_msg_id}",
            )

            full_text, supervision_command = await queue_app_supervision_reply_command(
                full_text,
                source_message_id=ai_msg_id,
                role_id="aion",
                source_kind="private",
                source_ref=conv_id,
            )

            # 检测 [转账：N元] 指令 — AI 转账入账
            transfer_matches = TRANSFER_CMD_PATTERN.findall(full_text)
            for t_amount_str in transfer_matches:
                try:
                    t_val = float(t_amount_str)
                    if t_val > 0:
                        _a_n = wb.get('ai_name', 'AI')
                        _u_n = wb.get('user_name', '用户')
                        async with get_db() as t_db:
                            t_now = time.time()
                            t_id = f"wt_{int(t_now*1000)}"
                            await t_db.execute(
                                "INSERT INTO bookkeeping (id, record_type, amount, description, created_at) VALUES (?,?,?,?,?)",
                                (t_id, 'wallet_ai', -t_val, f'{_a_n}转账给{_u_n} {t_val}元', t_now)
                            )
                            await t_db.commit()
                        await manager.broadcast({"type": "wallet_update"})
                        print(f"[WALLET] AI 转账: -{t_val}元")
                except (ValueError, Exception):
                    pass

            # 检测剧场指令 [剧场属性：xxx ±N] / [剧场道具：xxx]
            theater_updates = []
            if theater_session:
                stat_name_map = {"hp": "hp", "HP": "hp", "力量": "str", "敏捷": "dex", "智力": "int", "魅力": "cha", "幸运": "lck"}
                theater_stat_matches = THEATER_STAT_PATTERN.findall(full_text)
                for stat_name, val_str in theater_stat_matches:
                    stat_name = stat_name.strip()
                    val = int(val_str.replace('＋', '+').replace('－', '-'))
                    stat_key = stat_name_map.get(stat_name)
                    if stat_key and val != 0:
                        ts = gf_load_session(body.theater_session_id)
                        if ts:
                            if stat_key == "hp":
                                ts["player"]["hp"] = max(0, min(ts["player"]["max_hp"], ts["player"]["hp"] + val))
                            else:
                                ts["player"]["stats"][stat_key] = max(1, ts["player"]["stats"].get(stat_key, 0) + val)
                            gf_save_session(ts)
                            label = stat_name if stat_name != "hp" else "HP"
                            theater_updates.append({"type": "stat", "name": label, "value": val})
                            print(f"[剧场] 属性变更: {label} {'+' if val > 0 else ''}{val}")

                theater_item_matches = THEATER_ITEM_PATTERN.findall(full_text)
                for item_name in theater_item_matches:
                    item_name = item_name.strip()
                    if item_name:
                        ts = gf_load_session(body.theater_session_id)
                        if ts:
                            found = False
                            for inv_item in ts.get("inventory", []):
                                if inv_item["name"] == item_name:
                                    inv_item["count"] += 1
                                    found = True
                                    break
                            if not found:
                                ts.setdefault("inventory", []).append({"name": item_name, "count": 1, "description": "场外援助获得"})
                            gf_save_session(ts)
                            theater_updates.append({"type": "item", "name": item_name})
                            print(f"[剧场] 道具赠送: {item_name}")

            # 清洗 AI 回复中模仿产生的 <meta> 标签
            full_text, kitchen_atts = await finish_kitchen_reply(full_text, actor='aion', state=kitchen_state)
            full_text = await process_widget_control_commands(full_text, "aion")
            full_text = _visible_ai_text(full_text)

            # 将音乐点歌信息存入 attachments，刷新后可显示胶囊
            music_atts = [{"type": "music", "name": s["name"], "artist": s["artist"], "id": s["id"]} for s in music_cards] if music_cards else []
            full_text, image_atts = _extract_reply_image_attachments(full_text)
            reply_atts = _dedupe_attachments(music_atts + luckin_payment_attachments(luckin_results) + image_atts + kitchen_atts)
            reply_atts = await _with_link_previews(full_text, reply_atts)
            full_text = strip_urls_for_message(full_text)
            reply_atts = await with_band_vibration_attachment(ai_msg_id, reply_atts)
            att_json = json.dumps(reply_atts, ensure_ascii=False) if reply_atts else ""

            now2 = time.time()
            async with get_db() as db2:
                await _insert_private_assistant_message(
                    db2,
                    msg_id=ai_msg_id,
                    conv_id=conv_id,
                    content=full_text,
                    created_at=now2,
                    attachments_json=att_json,
                    reasoning_content=usage_meta.get("reasoning_content", "").strip(),
                    model_key=model_key,
                )
                await db2.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now2, conv_id))
                await db2.commit()

            ai_msg = {"id": ai_msg_id, "conv_id": conv_id, "role": "assistant", "content": full_text, "created_at": now2, "attachments": reply_atts, "reasoning_content": usage_meta.get("reasoning_content", "").strip(), "model_key": model_key}
            await manager.broadcast({"type": "msg_created", "data": ai_msg})
            await broadcast_app_supervision_command(supervision_command)
            await export_conversation(conv_id)

            # 推送 [TOY:x] 指令到前端
            if toy_matches and allow_legacy_toy():
                toy_data = {'type': 'toy_command', 'commands': toy_matches, 'msg_id': ai_msg_id, 'epoch': __import__('toy_profiles').state()['epoch']}
                await _q.put(toy_data)
                await manager.broadcast({"type": "toy_command", "data": toy_data})
                await _toy_sys_msg(conv_id, toy_matches)

            # 推送 [PET:xxx] 桌宠指令到前端
            if pet_matches and _is_pet_available():
                await manager.broadcast({"type": "pet_command", "data": {"action": pet_matches[-1].lower()}})

            # [CAM_CHECK] 服务端直接触发，前端只显示 UI 指示器
            if cam_triggered:
                cam_data = build_monitor_alert_data('监控查看', type='cam_check', conv_id=conv_id, model_key=model_key, msg_id=ai_msg_id)
                await _q.put(cam_data)
                await manager.broadcast({"type": "cam_check", "data": cam_data})
                spawn_generation_task(_delayed_cam_check(conv_id, model_key), background=True)

            # [POI_SEARCH] 搜索周边 → 携带结果自动追加一轮 Core 回复
            if poi_matches:
                poi_data = {'type': 'poi_search', 'conv_id': conv_id, 'categories': poi_matches, 'msg_id': ai_msg_id}
                await _q.put(poi_data)
                await manager.broadcast({"type": "poi_search", "data": poi_data})
                spawn_generation_task(perform_poi_check(conv_id, model_key, poi_matches), background=True)

            if web_search_matches or web_extract_matches:
                web_data = {
                    'type': 'web_search',
                    'conv_id': conv_id,
                    'searches': web_search_matches,
                    'extracts': web_extract_matches,
                    'msg_id': ai_msg_id,
                }
                await _q.put(web_data)
                await manager.broadcast({"type": "web_search", "data": web_data})
                await _web_search_sys_msg(conv_id, web_search_matches, web_extract_matches, after_msg_id=ai_msg_id)
                spawn_generation_task(perform_web_search_check(conv_id, model_key, web_search_matches, web_extract_matches), background=True)

            # [查看动态:n] 查看设备活动摘要 → 携带摘要自动追加一轮 Core 回复
            if activity_n > 0:
                activity_data = {'type': 'activity_check', 'conv_id': conv_id, 'n': activity_n, 'msg_id': ai_msg_id}
                await _q.put(activity_data)
                await manager.broadcast({"type": "activity_check", "data": activity_data})
                spawn_generation_task(perform_activity_check(conv_id, model_key, activity_n), background=True)

            # [视频电话] 延迟 10 秒后定向推送到最后发消息的客户端
            if video_call_triggered:
                vc_data = {'type': 'video_call_incoming', 'conv_id': conv_id, 'msg_id': ai_msg_id}
                await _q.put(vc_data)
                await _video_call_incoming_sys_msg(conv_id)
                spawn_generation_task(_delayed_video_call(vc_data), background=True)

            # 推送音乐卡片
            if music_cards:
                desktop_handled = await maybe_play_desktop_music(music_cards[0], actor="aion", source="music_cmd")
                music_data = {'type': 'music', 'msg_id': ai_msg_id, 'cards': music_cards, 'desktop_handled': desktop_handled}
                await _q.put(music_data)
                await manager.broadcast({"type": "music", "data": music_data})
                await _music_sys_msg(conv_id, music_cards)

            if image_gen_prompt:
                spawn_generation_task(_do_image_gen(conv_id, ai_msg_id, image_gen_prompt, image_gen_is_selfie, user_references=user_ref_images), background=True)

            if song_gen_prompt:
                sg_data = {'type': 'song_gen_start', 'conv_id': conv_id, 'msg_id': ai_msg_id}
                await _q.put(sg_data)
                await manager.broadcast({"type": "song_gen_start", "data": sg_data})
                spawn_generation_task(_do_song_gen(conv_id, ai_msg_id, song_gen_prompt), background=True)

            debug_data = {
                "type": "debug",
                "model": model_key,
                "model_key": model_key,
                "random_pool": aion_from_pool,
                "msg_id": ai_msg_id,
                "recall_keywords": recall_keywords_str,
                "recall_query": recall_query,
                "recall_topic": topic,
                "is_search_needed": is_search_needed,
                "recalled_memories": debug_recalled,
                "debug_top6": debug_top6_data,
                "usage": {k: v for k, v in usage_meta.items() if not k.startswith("_")} or None,
                "has_error": has_error,
                "error_text": error_text if has_error else None,
            }

            # 推送剧场指令结果到前端
            if theater_updates:
                tu_data = {'type': 'theater_update', 'updates': theater_updates, 'session_id': body.theater_session_id, 'msg_id': ai_msg_id}
                await _q.put(tu_data)

            await emit_chat_debug(_q, debug_data, manager)
        except Exception:
            import traceback
            traceback.print_exc()
        finally:
            if active_generations.get(conv_id) is cancel_event:
                active_generations.pop(conv_id, None)
            if tts_streamer:
                try:
                    await tts_streamer.flush()
                except Exception:
                    pass
            await _q.put({"type": "done"})

    token = reply_round_id.set(body.rps_round_id or reply_round_id.get())
    try:
        spawn_generation_task(_bg_generate())
    finally:
        reply_round_id.reset(token)

    return StreamingResponse(
        stream_generation_queue(_q),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )

# ── 异步生图任务 ─────────────────────────────────
async def _do_image_gen(conv_id: str, trigger_msg_id: str, prompt: str, is_selfie: bool, user_references=None):
    from chat_image_delivery import deliver_chat_image
    if await deliver_chat_image(conv_id, prompt, is_selfie, user_references=user_references):
        await export_conversation(conv_id)


# ── 服务端延迟触发监控查看（不再依赖前端 API 调用） ─────
async def _do_song_gen(conv_id: str, trigger_msg_id: str, prompt: str):
    """Generate a song with Gemini Lyria and save it as a new assistant message."""
    from song_gen import generate_song

    try:
        result = await generate_song(prompt)
        if result:
            now = time.time()
            song_msg_id = f"msg_{int(now*1000)}_song"
            title = result.get("title") or "AI 生成歌曲"
            attachment = {
                "type": "generated_song",
                "url": result.get("url"),
                "title": title,
                "mime_type": result.get("mime_type", "audio/mpeg"),
                "model": result.get("model", "lyria-3-pro-preview"),
            }
            if result.get("lyrics"):
                attachment["lyrics"] = result["lyrics"]
            if result.get("prompt"):
                attachment["prompt"] = result["prompt"]
            if result.get("text"):
                attachment["description"] = result["text"]
            att_list = [attachment]
            att_json = json.dumps(att_list, ensure_ascii=False)
            content = f"为你写的歌《{title}》"
            async with get_db() as db:
                await db.execute(
                    "INSERT INTO messages (id, conv_id, role, content, created_at, attachments) VALUES (?,?,?,?,?,?)",
                    (song_msg_id, conv_id, "assistant", content, now, att_json)
                )
                await db.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, conv_id))
                await db.commit()
            song_msg = {
                "id": song_msg_id,
                "conv_id": conv_id,
                "role": "assistant",
                "content": content,
                "created_at": now,
                "attachments": att_list,
            }
            await manager.broadcast({"type": "msg_created", "data": song_msg})
            await manager.broadcast({"type": "song_gen_done", "data": {"conv_id": conv_id, "trigger_msg_id": trigger_msg_id, "song_msg_id": song_msg_id}})
            await export_conversation(conv_id)
            print(f"[song_gen] Song message created: {song_msg_id}")
        else:
            await manager.broadcast({"type": "song_gen_failed", "data": {"conv_id": conv_id, "trigger_msg_id": trigger_msg_id}})
            print("[song_gen] Song generation failed")
    except Exception as e:
        print(f"[song_gen] Async song generation error: {e}")
        await manager.broadcast({"type": "song_gen_failed", "data": {"conv_id": conv_id, "trigger_msg_id": trigger_msg_id}})


_cam_check_active: set[str] = set()          # 去重：同一时间只允许一个 cam check

async def _delayed_cam_check(conv_id: str, model_key: str, delay: float = 5.0):
    """服务端延迟后直接执行监控查看，避免多客户端重复触发"""
    await asyncio.sleep(delay)
    if conv_id in _cam_check_active:
        return  # 已有一个在进行中
    _cam_check_active.add(conv_id)
    try:
        await perform_cam_check(conv_id, model_key)
    finally:
        _cam_check_active.discard(conv_id)

# ── [视频电话] 延迟 3 秒后定向推送到最后发消息的客户端 ─────
async def _delayed_video_call(vc_data: dict, delay: float = 3.0):
    """等待用户阅读完回复后，定向推送视频来电到最后发消息的客户端"""
    await asyncio.sleep(delay)
    # 优先定向推送，如果没有记录到最后发送者则广播到所有客户端
    if manager._last_sender_client_id:
        await manager.send_to_last_sender({"type": "video_call_ring", "data": vc_data})
    else:
        await manager.broadcast({"type": "video_call_ring", "data": vc_data})

# ── 视频通话结束系统消息 ─────
class VideoCallSysMsg(BaseModel):
    conv_id: str
    duration: int  # 通话时长（秒）

@router.post("/api/video-call-sys-msg")
async def video_call_sys_msg(body: VideoCallSysMsg):
    await _video_call_sys_msg(body.conv_id, body.duration)
    return {"ok": True}

class VideoCallInitSysMsg(BaseModel):
    conv_id: str
    direction: str = "outgoing"  # outgoing = 用户拨出

@router.post("/api/video-call-init-sys-msg")
async def video_call_init_sys_msg(body: VideoCallInitSysMsg):
    await _video_call_outgoing_sys_msg(body.conv_id)
    return {"ok": True}

# 保留 API 端点兼容旧客户端，但加严格去重
class CamCheckTrigger(BaseModel):
    conv_id: str
    model_key: str

@router.post("/api/cam-check-trigger")
async def cam_check_trigger(body: CamCheckTrigger):
    if body.conv_id in _cam_check_active:
        return {"ok": False, "error": "cam check already in progress"}
    _cam_check_active.add(body.conv_id)
    spawn_generation_task(_guarded_cam_check(body.conv_id, body.model_key))
    return {"ok": True}

async def _guarded_cam_check(conv_id: str, model_key: str):
    try:
        await perform_cam_check(conv_id, model_key)
    finally:
        _cam_check_active.discard(conv_id)


def _private_memory_status_text(worldbook: dict) -> str:
    return f"{worldbook.get('ai_name') or 'AI'}正在翻找记忆……"


def _private_memory_completed_text(worldbook: dict) -> str:
    return f"{worldbook.get('ai_name') or 'AI'}翻找了记忆"


async def _complete_private_memory_search_status(
    conv_id: str, msg_id: str, worldbook: dict
) -> None:
    if not conv_id or not msg_id:
        return
    content = _private_memory_completed_text(worldbook)
    async with get_db() as db:
        await db.execute(
            "UPDATE messages SET content=? WHERE id=? AND conv_id=? AND role='system'",
            (content, msg_id, conv_id),
        )
        cur = await db.execute(
            "SELECT created_at, attachments FROM messages WHERE id=? AND conv_id=? AND role='system'",
            (msg_id, conv_id),
        )
        row = await cur.fetchone()
        await db.commit()
    if not row:
        return
    try:
        attachments = json.loads(row[1] or "[]")
    except (TypeError, json.JSONDecodeError):
        attachments = []
    await manager.broadcast({
        "type": "msg_updated",
        "data": {
            "id": msg_id,
            "conv_id": conv_id,
            "role": "system",
            "content": content,
            "created_at": row[0],
            "attachments": attachments,
        },
    })


async def _save_private_memory_preface(
    conv_id: str, msg_id: str, content: str
) -> None:
    now = time.time()
    async with get_db() as db:
        await db.execute(
            "INSERT INTO messages (id, conv_id, role, content, created_at, attachments) VALUES (?,?,?,?,?,?)",
            (msg_id, conv_id, "assistant", content, now, "[]"),
        )
        await db.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, conv_id))
        await db.commit()
    await manager.broadcast({
        "type": "msg_created",
        "data": {
            "id": msg_id, "conv_id": conv_id, "role": "assistant",
            "content": content, "created_at": now, "attachments": [],
        },
    })


async def _private_memory_search_sys_msg(
    conv_id: str, *, after_msg_id: str | None = None
) -> str:
    wb = load_worldbook()
    text = _private_memory_status_text(wb)
    now = time.time()
    msg_id = f"msg_{time.time_ns()}_memory_search"
    order_atts = (
        [{"type": "system_notice_order", "after_msg_id": after_msg_id}]
        if after_msg_id else []
    )
    att_json = json.dumps(order_atts, ensure_ascii=False) if order_atts else "[]"
    async with get_db() as db:
        await db.execute(
            "INSERT INTO messages (id, conv_id, role, content, created_at, attachments) VALUES (?,?,?,?,?,?)",
            (msg_id, conv_id, "system", text, now, att_json),
        )
        await db.commit()
    msg = {
        "id": msg_id, "conv_id": conv_id, "role": "system",
        "content": text, "created_at": now, "attachments": order_atts,
    }
    await manager.broadcast({"type": "msg_created", "data": msg})
    return msg_id


async def _start_private_memory_search_if_requested(
    full_text: str,
    *,
    conv_id: str,
    model_key: str,
    original_question: str,
    queue: asyncio.Queue,
    ai_msg_id: str,
) -> bool:
    clean_text, requests = _private_memory_search_parse(full_text)
    if not requests:
        return False
    preface = _visible_ai_text(clean_text)
    after_msg_id = None
    if preface:
        await _save_private_memory_preface(conv_id, ai_msg_id, preface)
        after_msg_id = ai_msg_id
    status_id = await _private_memory_search_sys_msg(
        conv_id, after_msg_id=after_msg_id
    )
    await queue.put({
        "type": "memory_search",
        "conv_id": conv_id,
        "queries": [request.query for request in requests],
        "msg_id": status_id,
    })
    spawn_generation_task(
        perform_private_memory_search(
            conv_id,
            model_key,
            requests,
            original_question=original_question,
            status_msg_id=status_id,
        )
    )
    return True


async def _private_memory_recent_messages(conv_id: str, limit: int = 8) -> list[dict]:
    import aiosqlite
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT role, content FROM messages WHERE conv_id=? AND role IN ('user','assistant') "
            "ORDER BY created_at DESC LIMIT ?",
            (conv_id, limit),
        )
        rows = await cur.fetchall()
    return [
        {"role": row["role"], "content": row["content"], "attachments": []}
        for row in reversed(rows)
    ]


async def perform_private_memory_search(
    conv_id: str,
    model_key: str,
    requests: list[MemorySearchRequest],
    *,
    original_question: str,
    status_msg_id: str = "",
):
    try:
        results = await asyncio.wait_for(
            search_actor_memories("aion", requests), timeout=30.0
        )
        memory_context = format_memory_search_context(results, original_question)
    except Exception as exc:
        memory_context = (
            "[主动记忆搜索回执]\n"
            f"原始问题：{original_question[:500]}\n"
            f"系统搜索失败：{type(exc).__name__}。请明确说明暂时无法核实，不要猜测。"
        )

    wb = load_worldbook()
    user_name = wb.get("user_name", "用户")
    ai_name = wb.get("ai_name", "AI")
    messages: list[dict] = []
    if wb.get("ai_persona"):
        messages.extend([
            {"role": "system", "content": f"[系统设定 - {ai_name}人设]\n{wb['ai_persona']}"},
        ])
    if wb.get("user_persona"):
        messages.extend([
            {"role": "system", "content": f"[系统设定 - {user_name}信息]\n{wb['user_persona']}"},
        ])
    if wb.get("system_prompt") and wb.get("system_prompt_enabled", True):
        messages.extend([
            {"role": "system", "content": f"[系统提示]\n{wb['system_prompt']}"},
        ])
    ability_block = await build_ability_block(
        user_name, model_key=model_key, excluded_capabilities={"memory_search"}, profile_query=original_question
    )
    if ability_block:
        messages.extend([
            {"role": "user", "content": ability_block},
            {"role": "assistant", "content": "好的，需要时我会使用这些指令。"},
        ])
    messages.extend(await _private_memory_recent_messages(conv_id))
    messages.append({
        "role": "user",
        "content": (
            f"你刚才为了回答{user_name}的这个原始问题而翻找了自己的记忆：\n"
            f"{original_question[:1000]}\n\n{memory_context}\n\n"
            f"现在请直接、自然地回答{user_name}。不要写成检索报告；如果证据不足或冲突就坦白说明。"
            "需要继续核实时，按后续检索指引查找。"
        ),
    })

    msg_id = f"msg_{int(time.time()*1000)}_memory_reply"
    tts_streamer = None
    if manager.any_tts_enabled():
        voice = manager.get_tts_voice()
        if voice:
            tts_streamer = TTSStreamer(msg_id, voice, manager)
    full_text = ""
    async def generate_search_reply(search_messages):
        nonlocal full_text
        full_text = ''
        meta = {"_agy_session": {"key": f"private:{conv_id}", "kind": "chat", "pending_ai_msg_id": msg_id}}
        async for chunk in stream_ai(search_messages, model_key, meta=meta, temperature=SETTINGS.get("temperature")):
            if chunk.startswith(CLI_STATUS_PREFIX):
                continue
            full_text += chunk
        return full_text

    try:
        full_text = await continue_memory_search('aion', messages, generate_search_reply, original_question)
    except Exception as exc:
        resolution = resolve_stream_failure(full_text, exc, "记忆搜索完成但回复生成失败")
        full_text = resolution.visible_text

    if status_msg_id:
        await _complete_private_memory_search_status(conv_id, status_msg_id, wb)

    full_text, _ignored = extract_memory_search_requests(full_text, enabled=True)
    if not full_text.strip():
        return
    from schedule import _process_background_reply_commands
    full_text = await _process_background_reply_commands(
        full_text,
        target={"type": "private"},
        conv_id=conv_id,
        sender="aion",
        ai_msg_id=msg_id,
    )
    full_text = _visible_ai_text(full_text)
    if tts_streamer:
        tts_streamer.feed(full_text)
    now = time.time()
    reply_atts = await with_band_vibration_attachment(msg_id, [])
    att_json = json.dumps(reply_atts, ensure_ascii=False) if reply_atts else "[]"
    async with get_db() as db:
        await _insert_private_assistant_message(
            db,
            msg_id=msg_id,
            conv_id=conv_id,
            content=full_text,
            created_at=now,
            attachments_json=att_json,
            reasoning_content="",
            model_key=model_key,
        )
        await db.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, conv_id))
        await db.commit()
    await manager.broadcast({
        "type": "msg_created",
        "data": {
            "id": msg_id, "conv_id": conv_id, "role": "assistant",
            "content": full_text, "created_at": now, "attachments": reply_atts,
            "model_key": model_key or "",
        },
    })
    if tts_streamer:
        try:
            await tts_streamer.flush()
        except Exception:
            pass
    await export_conversation(conv_id)


async def _web_search_sys_msg(
    conv_id: str,
    searches: list[str],
    extracts: list[str],
    *,
    after_msg_id: str | None = None,
):
    wb = load_worldbook()
    ai_name = wb.get("ai_name", "AI")
    text = format_web_system_message(ai_name, searches, extracts)
    now = time.time()
    msg_id = f"msg_{time.time_ns()}_web"
    order_atts = [{"type": "system_notice_order", "after_msg_id": after_msg_id}] if after_msg_id else []
    att_json = json.dumps(order_atts, ensure_ascii=False) if order_atts else "[]"
    async with get_db() as db:
        await db.execute(
            "INSERT INTO messages (id, conv_id, role, content, created_at, attachments) VALUES (?,?,?,?,?,?)",
            (msg_id, conv_id, "system", text, now, att_json),
        )
        await db.commit()
    msg = {"id": msg_id, "conv_id": conv_id, "role": "system", "content": text, "created_at": now, "attachments": order_atts}
    await manager.broadcast({"type": "msg_created", "data": msg})


async def perform_web_search_check(conv_id: str, model_key: str, searches: list[str], extracts: list[str]):
    if not searches and not extracts:
        return

    try:
        context_items = await run_web_commands(searches, extracts)
        web_context = "\n\n".join(item for item in context_items if item.strip()).strip()
    except Exception as e:
        web_context = f"【联网搜索结果】\n系统搜索失败：{e}"

    if not web_context:
        web_context = "【联网搜索结果】\n系统没有拿到可用结果。"

    wb = load_worldbook()
    user_name = wb.get("user_name", "用户")
    ai_name = wb.get("ai_name", "AI")

    prefix = []
    if wb.get("ai_persona"):
        prefix.append({"role": "system", "content": f"[系统设定 - {ai_name}人设]\n{wb['ai_persona']}"})
    if wb.get("user_persona"):
        prefix.append({"role": "system", "content": f"[系统设定 - {user_name}信息]\n{wb['user_persona']}"})
    if wb.get("system_prompt") and wb.get("system_prompt_enabled", True):
        prefix.append({"role": "system", "content": f"[系统提示]\n{wb['system_prompt']}"})

    import aiosqlite
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT role, content, attachments FROM messages WHERE conv_id=? AND role IN ('user','assistant') ORDER BY created_at DESC LIMIT 6",
            (conv_id,),
        )
        rows = await cur.fetchall()
    recent = []
    for r in reversed(rows):
        _c = r["content"]
        try:
            _atts = json.loads(r["attachments"] or "[]") if r["attachments"] else []
        except Exception:
            _atts = []
        for _a in _atts:
            if isinstance(_a, dict) and _a.get("type") == "voice" and _a.get("transcript"):
                _orig = _c.strip() if _c else ""
                _c = f"[语音消息] {_a['transcript']}" + (f"\n{_orig}" if _orig else "")
            elif isinstance(_a, dict) and _a.get("type") == "video_clip" and _a.get("transcript"):
                _orig = _c.strip() if _c else ""
                _c = f"[视频通话] {_a['transcript']}" + (f"\n{_orig}" if _orig else "")
        recent.append({"role": r["role"], "content": _c, "attachments": []})

    web_prompt = (
        f"你刚才为了回答{user_name}发起了联网搜索或网页读取，系统已经完成。以下是结果：\n\n"
        f"{web_context}\n\n"
        f"请根据这些结果自然回答{user_name}。如果信息不足，请说明不足；不要编造来源。"
        "请先自行归纳总结搜索结果，只提供与当前问题或分享主题直接相关的关键信息。"
        "请像平时聊天一样自然表达，不要写成搜索报告，不要逐条复述搜索结果，也不要长篇大论。"
        f"除非确实必须继续核实，否则不要再次输出 [WEB_SEARCH:...] 或 [WEB_EXTRACT:...]。"
    )
    messages = prefix + recent + [{"role": "user", "content": web_prompt}]

    msg_id = f"msg_{int(time.time()*1000)}_web_reply"
    web_tts = None
    if manager.any_tts_enabled():
        tts_voice = manager.get_tts_voice()
        if tts_voice:
            web_tts = TTSStreamer(msg_id, tts_voice, manager)

    full_text = ""
    web_reply_filter = WebCommandStreamFilter()
    try:
        _temp = SETTINGS.get("temperature")
        _meta = {"_agy_session": {"key": f"private:{conv_id}", "kind": "chat", "pending_ai_msg_id": msg_id}}
        async for chunk in stream_ai(messages, model_key, meta=_meta, temperature=_temp):
            if chunk.startswith(CLI_STATUS_PREFIX):
                continue
            full_text += chunk
            visible_chunk = web_reply_filter.feed(chunk)
            if web_tts and visible_chunk:
                web_tts.feed(visible_chunk)
        visible_tail = web_reply_filter.flush()
        if web_tts and visible_tail:
            web_tts.feed(visible_tail)
    except Exception as e:
        resolution = resolve_stream_failure(full_text, e, "联网搜索完成但回复生成失败")
        full_text = resolution.visible_text

    if not full_text.strip():
        return

    from schedule import _process_background_reply_commands
    full_text = await _process_background_reply_commands(
        full_text,
        target={"type": "private"},
        conv_id=conv_id,
        sender="aion",
        ai_msg_id=msg_id,
    )
    full_text = _visible_ai_text(clean_web_command_text(full_text))

    now = time.time()
    reply_atts = await with_band_vibration_attachment(msg_id, [])
    att_json = json.dumps(reply_atts, ensure_ascii=False) if reply_atts else "[]"
    async with get_db() as db:
        await _insert_private_assistant_message(
            db,
            msg_id=msg_id,
            conv_id=conv_id,
            content=full_text,
            created_at=now,
            attachments_json=att_json,
            reasoning_content="",
            model_key=model_key,
        )
        await db.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, conv_id))
        await db.commit()

    ai_msg = {"id": msg_id, "conv_id": conv_id, "role": "assistant", "content": full_text, "created_at": now, "attachments": reply_atts, "model_key": model_key or ""}
    await manager.broadcast({"type": "msg_created", "data": ai_msg})
    if web_tts:
        try:
            await web_tts.flush()
        except Exception:
            pass
    await export_conversation(conv_id)
    print(f"[WEB_SEARCH] 搜索完成，已自动追加回复: searches={len(searches)}, extracts={len(extracts)}")


# ── 服务端 POI 搜索 + 自动追加 Core 回复 ─────────
async def perform_poi_check(conv_id: str, model_key: str, categories: list[str]):
    """Core 主动搜索周边 POI：拿最新坐标 → 搜索 → 携带结果自动追加一轮 Core 回复"""
    from location import (
        load_location_config, load_location_status, save_location_status,
        amap_poi_search, amap_regeo, format_location_for_prompt,
    )

    cfg = load_location_config()
    amap_key = cfg.get("amap_key", "")
    if not amap_key:
        return

    # 1. 取最新坐标（直接用缓存的最新 GPS 上报坐标，而不是上次 API 坐标）
    status = load_location_status()
    lng = status.get("lng", 0)
    lat = status.get("lat", 0)
    if not lng or not lat:
        return

    # 2. 用最新坐标重新做逆地理编码，更新地址
    geo_info = await amap_regeo(lng, lat, amap_key)
    if geo_info:
        status["address"] = geo_info["address"]
        status["adcode"] = geo_info["adcode"]

    # 3. 搜索用户指定的 POI 类别
    poi_types = cfg.get("poi_types", {})
    search_results = {}
    for cat in categories:
        cat = cat.strip()
        type_code = poi_types.get(cat)
        if type_code:
            pois = await amap_poi_search(lng, lat, type_code, amap_key, cfg.get("poi_radius", 2000))
            search_results[cat] = pois
            # 更新缓存
            if "nearby_pois" not in status:
                status["nearby_pois"] = {}
            status["nearby_pois"][cat] = pois

    # 更新 last_api 坐标
    status["last_api_lng"] = lng
    status["last_api_lat"] = lat
    save_location_status(status)

    if not search_results:
        return

    # 4. 格式化搜索结果
    result_lines = []
    for cat, pois in search_results.items():
        if not pois:
            result_lines.append(f"【{cat}】附近暂无相关结果")
            continue
        result_lines.append(f"【{cat}】")
        for p in pois[:10]:
            entry = f"  - {p['name']}"
            if p.get("distance"):
                entry += f"（{int(p['distance'])}m）"
            if p.get("rating") and p["rating"] != "[]":
                entry += f" ⭐{p['rating']}"
            if p.get("cost") and p["cost"] != "[]":
                entry += f" 人均¥{p['cost']}"
            if p.get("address") and p["address"] != "[]":
                entry += f" | {p['address']}"
            result_lines.append(entry)
    poi_text = "\n".join(result_lines)

    # 5. 构建消息上下文，携带 POI 搜索结果，让 Core 追加一轮回复
    wb = load_worldbook()
    user_name = wb.get("user_name", "用户")
    ai_name = wb.get("ai_name", "AI")

    prefix = []
    if wb.get("ai_persona"):
        prefix.append({"role": "system", "content": f"[系统设定 - {ai_name}人设]\n{wb['ai_persona']}"})
    if wb.get("user_persona"):
        prefix.append({"role": "system", "content": f"[系统设定 - {user_name}信息]\n{wb['user_persona']}"})
    if wb.get("system_prompt") and wb.get("system_prompt_enabled", True):
        prefix.append({"role": "system", "content": f"[系统提示]\n{wb['system_prompt']}"})

    # 获取最近对话上下文
    import aiosqlite
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT role, content, attachments FROM messages WHERE conv_id=? AND role IN ('user','assistant') ORDER BY created_at DESC LIMIT 6",
            (conv_id,)
        )
        rows = await cur.fetchall()
    recent = []
    for r in reversed(rows):
        _c = r["content"]
        try:
            _atts = json.loads(r["attachments"] or "[]") if r["attachments"] else []
        except Exception:
            _atts = []
        for _a in _atts:
            if isinstance(_a, dict) and _a.get("type") == "voice" and _a.get("transcript"):
                _orig = _c.strip() if _c else ""
                _c = f"[语音消息] {_a['transcript']}" + (f"\n{_orig}" if _orig else "")
            elif isinstance(_a, dict) and _a.get("type") == "video_clip" and _a.get("transcript"):
                _orig = _c.strip() if _c else ""
                _c = f"[视频通话] {_a['transcript']}" + (f"\n{_orig}" if _orig else "")
        recent.append({"role": r["role"], "content": _c, "attachments": []})

    loc_prompt = format_location_for_prompt()
    poi_prompt = (
        f"你刚才想帮{user_name}搜索周边信息，以下是系统根据{user_name}最新实时坐标搜索到的结果：\n\n"
        f"{poi_text}\n\n"
        f"{loc_prompt}\n\n"
        f"请根据搜索结果，自然地向{user_name}推荐或回答。不需要再说\"让我帮你搜一下\"之类的话，直接根据结果回复即可。"
    )
    messages = prefix + recent + [
        {"role": "user", "content": poi_prompt}
    ]

    # 预生成 msg_id + TTS
    msg_id = f"msg_{int(time.time()*1000)}_poi"
    poi_tts = None
    if manager.any_tts_enabled():
        tts_voice = manager.get_tts_voice()
        if tts_voice:
            poi_tts = TTSStreamer(msg_id, tts_voice, manager)

    full_text = ""
    try:
        _temp = SETTINGS.get("temperature")
        _meta = {"_agy_session": {"key": f"private:{conv_id}", "kind": "chat", "pending_ai_msg_id": msg_id}}
        async for chunk in stream_ai(messages, model_key, meta=_meta, temperature=_temp):
            if chunk.startswith(CLI_STATUS_PREFIX):
                continue
            full_text += chunk
            if poi_tts:
                poi_tts.feed(chunk)
    except Exception as e:
        resolution = resolve_stream_failure(full_text, e, "周边搜索完成但回复生成失败")
        full_text = resolution.visible_text

    if not full_text.strip():
        return

    from schedule import _process_background_reply_commands
    full_text = await _process_background_reply_commands(
        full_text,
        target={"type": "private"},
        conv_id=conv_id,
        sender="aion",
        ai_msg_id=msg_id,
    )

    # 6. 插入系统提示 + AI 回复
    sys_now = time.time()
    sys_msg_id = f"msg_{int(sys_now*1000)}_poi_sys"
    searched_cats = "、".join(c.strip() for c in categories)
    sys_content = f"{ai_name}搜索了{user_name}周边的{searched_cats}信息"
    async with get_db() as db:
        await db.execute(
            "INSERT INTO messages (id, conv_id, role, content, created_at, attachments) VALUES (?,?,?,?,?,?)",
            (sys_msg_id, conv_id, "system", sys_content, sys_now, "[]")
        )
        await db.commit()
    sys_msg = {"id": sys_msg_id, "conv_id": conv_id, "role": "system",
               "content": sys_content, "created_at": sys_now, "attachments": []}
    await manager.broadcast({"type": "msg_created", "data": sys_msg})

    now = time.time()
    reply_atts = await with_band_vibration_attachment(msg_id, [])
    att_json = json.dumps(reply_atts, ensure_ascii=False) if reply_atts else "[]"
    async with get_db() as db:
        await _insert_private_assistant_message(
            db,
            msg_id=msg_id,
            conv_id=conv_id,
            content=full_text,
            created_at=now,
            attachments_json=att_json,
            reasoning_content="",
            model_key=model_key,
        )
        await db.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, conv_id))
        await db.commit()

    ai_msg = {"id": msg_id, "conv_id": conv_id, "role": "assistant",
              "content": full_text, "created_at": now, "attachments": reply_atts, "model_key": model_key or ""}
    await manager.broadcast({"type": "msg_created", "data": ai_msg})
    if poi_tts:
        try:
            await poi_tts.flush()
        except Exception:
            pass
    await export_conversation(conv_id)
    print(f"[POI_CHECK] 搜索完成，已自动追加回复: {searched_cats}")


# ── [查看动态:n] 查看设备活动摘要 → 自动追加 Core 回复 ─────
async def perform_activity_check(conv_id: str, model_key: str, n: int = 6):
    """Core 在聊天中使用 [查看动态:n]：获取摘要 → 注入 prompt → Core 回应"""
    n = max(1, min(12, n)) if n > 0 else 6

    summary_text = get_activity_summary_for_prompt(n)
    if not summary_text:
        summary_text = "（当前没有设备活动记录）"
    user_dynamics_text = get_user_dynamics_for_prompt(hours=1)
    user_dynamics_block = (
        f"\n\n【用户关键动态】\n{user_dynamics_text}"
        if user_dynamics_text else ""
    )

    wb = load_worldbook()
    user_name = wb.get("user_name", "用户")
    ai_name = wb.get("ai_name", "AI")
    minutes = n * 10

    heart_rate_block = ""
    try:
        from health_context import build_heart_rate_prompt_block
        heart_rate_block = await build_heart_rate_prompt_block(user_name)
    except Exception:
        heart_rate_block = ""

    prefix = []
    if wb.get("ai_persona"):
        prefix.append({"role": "system", "content": f"[系统设定 - {ai_name}人设]\n{wb['ai_persona']}"})
    if wb.get("user_persona"):
        prefix.append({"role": "system", "content": f"[系统设定 - {user_name}信息]\n{wb['user_persona']}"})
    if wb.get("system_prompt") and wb.get("system_prompt_enabled", True):
        prefix.append({"role": "system", "content": f"[系统提示]\n{wb['system_prompt']}"})

    import aiosqlite
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT role, content, attachments FROM messages WHERE conv_id=? AND role IN ('user','assistant') ORDER BY created_at DESC LIMIT 6",
            (conv_id,)
        )
        rows = await cur.fetchall()
    recent = []
    for r in reversed(rows):
        _c = r["content"]
        try:
            _atts = json.loads(r["attachments"] or "[]") if r["attachments"] else []
        except Exception:
            _atts = []
        for _a in _atts:
            if isinstance(_a, dict) and _a.get("type") == "voice" and _a.get("transcript"):
                _orig = _c.strip() if _c else ""
                _c = f"[语音消息] {_a['transcript']}" + (f"\n{_orig}" if _orig else "")
            elif isinstance(_a, dict) and _a.get("type") == "video_clip" and _a.get("transcript"):
                _orig = _c.strip() if _c else ""
                _c = f"[视频通话] {_a['transcript']}" + (f"\n{_orig}" if _orig else "")
        recent.append({"role": r["role"], "content": _c, "attachments": []})

    activity_prompt = (
        f"你刚才想了解{user_name}最近在干什么，以下是系统采集到的{user_name}过去{minutes}分钟的设备使用动态（每10分钟一条摘要）：\n\n"
        f"【设备活动动态】\n{summary_text}"
        f"{user_dynamics_block}\n\n"
        f"{heart_rate_block}\n\n"
        f"请根据这些动态信息、心率摘要和上下文，自然地和{user_name}聊聊。不需要再说\"让我看看\"之类的话，直接根据动态内容回应即可。"
    )
    messages = prefix + recent + [
        {"role": "user", "content": activity_prompt}
    ]

    # 预生成 msg_id + TTS
    msg_id = f"msg_{int(time.time()*1000)}_ac"
    ac_tts = None
    if manager.any_tts_enabled():
        tts_voice = manager.get_tts_voice()
        if tts_voice:
            ac_tts = TTSStreamer(msg_id, tts_voice, manager)

    full_text = ""
    try:
        _temp = SETTINGS.get("temperature")
        _meta = {"_agy_session": {"key": f"private:{conv_id}", "kind": "chat", "pending_ai_msg_id": msg_id}}
        async for chunk in stream_ai(messages, model_key, meta=_meta, temperature=_temp):
            if chunk.startswith(CLI_STATUS_PREFIX):
                continue
            full_text += chunk
            if ac_tts:
                ac_tts.feed(chunk)
    except Exception as e:
        resolution = resolve_stream_failure(full_text, e, "查看动态失败")
        full_text = resolution.visible_text

    if not full_text.strip():
        return

    from schedule import _process_background_reply_commands
    full_text = await _process_background_reply_commands(
        full_text,
        target={"type": "private"},
        conv_id=conv_id,
        sender="aion",
        ai_msg_id=msg_id,
    )

    sys_now = time.time()
    sys_msg_id = f"msg_{int(sys_now*1000)}_ac_sys"
    sys_content = f"{ai_name}查看了{user_name}过去{minutes}分钟的动态"
    async with get_db() as db:
        await db.execute(
            "INSERT INTO messages (id, conv_id, role, content, created_at, attachments) VALUES (?,?,?,?,?,?)",
            (sys_msg_id, conv_id, "system", sys_content, sys_now, "[]")
        )
        await db.commit()
    sys_msg = {"id": sys_msg_id, "conv_id": conv_id, "role": "system",
               "content": sys_content, "created_at": sys_now, "attachments": []}
    await manager.broadcast({"type": "msg_created", "data": sys_msg})

    now = time.time()
    reply_atts = await with_band_vibration_attachment(msg_id, [])
    att_json = json.dumps(reply_atts, ensure_ascii=False) if reply_atts else "[]"
    async with get_db() as db:
        await _insert_private_assistant_message(
            db,
            msg_id=msg_id,
            conv_id=conv_id,
            content=full_text,
            created_at=now,
            attachments_json=att_json,
            reasoning_content="",
            model_key=model_key,
        )
        await db.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, conv_id))
        await db.commit()

    ai_msg = {"id": msg_id, "conv_id": conv_id, "role": "assistant",
              "content": full_text, "created_at": now, "attachments": reply_atts, "model_key": model_key or ""}
    await manager.broadcast({"type": "msg_created", "data": ai_msg})
    if ac_tts:
        try:
            await ac_tts.flush()
        except Exception:
            pass
    await export_conversation(conv_id)
    print(f"[ACTIVITY_CHECK] 查看动态完成，n={n}，已自动追加回复")


# ── 重新生成 AI 回复 ──────────────────────────────
@router.post("/api/conversations/{conv_id}/regenerate")
@cancellable("private", _save_cancelled_reply)
async def regenerate_message(conv_id: str, context_limit: int = 30, whisper_mode: bool = False, fast_mode: bool = False, temperature: Optional[float] = None, max_tokens: Optional[int] = None, tts_enabled: bool = False, tts_voice: str = ""):
    async with get_db() as db:
        db.row_factory = __import__('aiosqlite').Row
        cur = await db.execute("SELECT model FROM conversations WHERE id=?", (conv_id,))
        conv = await cur.fetchone()
        model_key, aion_from_pool = _resolve_private_chat_model(conv["model"] if conv else DEFAULT_MODEL, allow_random=True)

    # ── 合并私聊 + 群聊消息为统一时间线 ──
    merged = await fetch_merged_timeline("aion", context_limit, conv_id=conv_id)
    history = render_merged_timeline(await with_family_dynamics(merged), "aion")
    user_ref_images = collect_user_reference_images(history)

    # 图片保留最近一轮用户上下文 + 语音消息处理（与 send_message 一致）
    last_user_idx = -1
    for i in range(len(history) - 1, -1, -1):
        if history[i]["role"] == "user":
            last_user_idx = i
            break
    lounge_request_text = (
        history[last_user_idx].get("content", "") if last_user_idx >= 0 else ""
    )
    _process_voice_attachments_in_history(history, keep_idx=last_user_idx)

    # 本地前置路由：取最近实际对话用于记忆查询
    actual_recent = [m for m in history if m["role"] in ("user", "assistant")
                     and not m.get("_family_dynamic") and m.get("_timeline_source") != "peer_dm"][-3:]

    wb = load_worldbook()
    ai_name = wb.get("ai_name") or "AI"
    user_name = wb.get("user_name") or "用户"
    prefix = []
    if wb.get("ai_persona"):
        prefix.append({"role": "system", "content": f"[系统设定 - {ai_name}人设]\n{wb['ai_persona']}"})
    if wb.get("user_persona"):
        prefix.append({"role": "system", "content": f"[系统设定 - {user_name}信息]\n{wb['user_persona']}"})
    if wb.get("system_prompt") and wb.get("system_prompt_enabled", True):
        prefix.append({"role": "system", "content": f"[系统提示]\n{wb['system_prompt']}"})
    if prefix:
        history = prefix + history

    # ── 构建注入块（顺序：prefix → 系统能力 → 当前时间 → 背景记忆 → 相关记忆 → 上下文）──
    cap_idx = len(prefix) if prefix else 0
    inject_offset = 0

    regen_allow_emoji = is_capability_enabled(EMOJI_REACTION_CAPABILITY_KEY)
    regen_target_user_msg_id = latest_user_msg_id(
        [m for m in merged if m.get("source") == "private"]
    )

    inject_offset = await _insert_private_ability_block(
        history,
        cap_idx,
        inject_offset,
        user_name=user_name,
        ai_name=ai_name,
        model_key=model_key,
        whisper_mode=whisper_mode,
        conv_id=conv_id,
        excluded_capabilities={AUTONOMOUS_NO_REPLY_CAPABILITY_KEY},
    )

    # 2. 本地前置路由 + 记忆召回（fast_mode 时跳过）
    recall_keywords_str = ""
    recalled = []
    detail_text = ""
    topic = ""
    is_search_needed = False
    recall_query = ""
    debug_top6 = []
    debug_top6_data = []
    debug_recalled = []

    if fast_mode:
        # ── 快速模式：仅注入当前时间 ──
        now_str = datetime.now().strftime("%Y年%m月%d日  %H:%M:%S")
        bg_block = f"系统当前的准确时间是 {now_str}"
        health_text = await build_health_summary()
        if health_text:
            bg_block += health_text
        history.insert(cap_idx + inject_offset, {"role": "user", "content": bg_block})
        history.insert(cap_idx + inject_offset + 1, {"role": "assistant", "content": "收到。"})
        inject_offset += 2
    else:
        # ── 正常模式：本地路由 + 完整 RAG 流程 ──
        digest_result = await instant_digest(actual_recent)
        recall_keywords = digest_result.get("keywords", [])
        recall_keywords_str = "、".join(recall_keywords) if recall_keywords else ""
        topic = digest_result.get("topic", "")
        is_search_needed = digest_result.get("is_search_needed", False)

        # 3. 并行准备背景记忆与 RAG 精确召回（与背景记忆去重）
        surfaced, surfaced_ids = await build_surfacing_memories(topic, recall_keywords)
        recall_query = _build_recall_query(
            topic,
            recall_keywords,
            query_text=next((m.get("content", "") for m in reversed(actual_recent) if m.get("role") == "user"), ""),
            recent_messages=actual_recent,
            status=digest_result.get("status", ""),
        )

        if recall_query:
            recalled, debug_top6 = await recall_memories(recall_query, query_keywords=recall_keywords, min_results=3)
        else:
            debug_top6 = []

        if recall_query:
            recalled = [r for r in recalled if r["id"] not in surfaced_ids][:5]
            if (is_search_needed or digest_result.get("require_detail")) and recalled:
                detail_text = await fetch_source_details(recalled, recall_keywords)

        debug_recalled = [{"content": m["content"], "type": m["type"], "score": m["score"],
                           "vec_sim": m.get("vec_sim"), "kw_score": m.get("kw_score"),
                           "importance": m.get("importance")} for m in recalled] if recalled else []
        debug_top6_data = [{"content": m["content"], "score": m["score"],
                            "vec_sim": m.get("vec_sim"), "kw_score": m.get("kw_score"),
                            "importance": m.get("importance")} for m in debug_top6] if debug_top6 else []
        # 4. 注入相关记忆（位于静态前缀之后、时间块之前）
        if recalled:
            mem_lines = format_recalled_memories_for_prompt(recalled)
            mem_block = f"[相关记忆]\n你脑海中与当前话题相关的记忆：\n{mem_lines}"
            if detail_text:
                mem_block += f"\n\n[记忆来源原文]\n以下是相关记忆挂载的来源原文；旧记忆没有精确来源时才会按时间范围回退筛选原文：\n{detail_text}"
            history.insert(cap_idx + inject_offset, {"role": "user", "content": mem_block})
            history.insert(cap_idx + inject_offset + 1, {"role": "assistant", "content": "收到，我会自然地参考这些记忆。"})
            inject_offset += 2

        # 5. 最后注入动态当前时间 + 健康数据 + 背景记忆（紧贴 30 轮时间线之前）
        now_str = datetime.now().strftime("%Y年%m月%d日  %H:%M:%S")
        bg_block = f"系统当前的准确时间是 {now_str}"
        health_text = await build_health_summary()
        if health_text:
            bg_block += health_text
        if surfaced:
            unresolved_lines = [
                f"📌 {format_recalled_memories_for_prompt([m])[2:]}（还没做/还没去）"
                for m in surfaced
                if m.get("unresolved")
            ]
            normal_lines = [
                format_recalled_memories_for_prompt([m])
                for m in surfaced
                if not m.get("unresolved")
            ]
            mem_text = "\n".join(unresolved_lines + normal_lines)
            bg_block += f"\n\n[背景记忆]\n以下是你记得的近期事件和需要关注的事项，在对话中如果有关联可以自然提起：\n{mem_text}"
        history.insert(cap_idx + inject_offset, {"role": "user", "content": bg_block})
        history.insert(cap_idx + inject_offset + 1, {"role": "assistant", "content": "收到，我会在合适的时候自然提及。"})
        inject_offset += 2

    ai_msg_id = f"msg_{int(time.time()*1000)}"
    usage_meta: dict = {
        "_log_extra": {"model_key": model_key, "random_pool": aion_from_pool},
        "_agy_session": {"key": f"private:{conv_id}", "kind": "chat", "reset": True, "pending_ai_msg_id": ai_msg_id},
    }

    # ── 后台任务 + SSE 转发：AI 生成和保存在后台任务中完成，即使客户端断开也不丢失 ──
    _q: asyncio.Queue = GenerationQueue()

    # 取消事件
    cancel_event = asyncio.Event()
    active_generations[conv_id] = cancel_event

    # 创建 TTS streamer（如果请求方开了 TTS）
    regen_tts = None
    if tts_enabled and tts_voice:
        regen_tts = TTSStreamer(
            ai_msg_id,
            tts_voice,
            manager,
            low_latency_first_chunk=resolve_model_transport_mode(model_key) == "safe_live",
        )
    manager.set_tts_fallback(tts_enabled, tts_voice)

    async def _bg_generate():
        """后台任务：AI 流式生成 → 后处理 → 存 DB → WS 广播。始终运行到结束。"""
        full_text = ""
        visible_text = ""
        has_error = False
        error_text = None
        emitted_emoji: list[str] = []
        try:
            await _q.put({"id": ai_msg_id, "type": "start"})
            kitchen_state = {}

            async def _on_stream_emoji(emoji_val: str):
                if not regen_target_user_msg_id:
                    return
                emitted_emoji[:] = [emoji_val]
                state = await upsert_message_reaction("private", regen_target_user_msg_id, "aion", emoji_val)
                await broadcast_reaction_update("private", conv_id, regen_target_user_msg_id, state, queue=_q)

            async def content_stream():
                async def _raw_stream():
                    _mark_first_text = model_started()
                    async for chunk in kitchen_stream(history,
                            lambda prompts: stream_ai(prompts, model_key, usage_meta, temperature, max_tokens=max_tokens, cancel_event=cancel_event),
                            actor='aion', scope='private', parent_id=conv_id, query=lounge_request_text, queue=_q, state=kitchen_state, model_key=model_key):
                        if chunk.startswith(CLI_STATUS_PREFIX):
                            await _q.put({"type": "cli_status", "text": chunk[len(CLI_STATUS_PREFIX):]})
                            yield StreamActivity()
                            continue
                        _mark_first_text(chunk)
                        yield chunk

                async for out_chunk in intercept_reaction_stream(
                    _raw_stream(),
                    allow_emoji=regen_allow_emoji,
                    allow_no_reply=False,
                    on_emoji=_on_stream_emoji,
                ):
                    yield out_chunk

            stream_result, visible_text, _used_fallback, manual_retry = await _consume_chat_realtime_stream(
                content_stream,
                _q,
                model_key=model_key,
                tts_streamer=regen_tts,
            )
            if manual_retry:
                await _save_stopped_chat_reply(conv_id, ai_msg_id, visible_text, stream_result, _q)
                return
            full_text = stream_result.committed_text
            safety_notice = stream_result.notice
            has_error = stream_result.stop_reason is not None
            error_text = stream_result.diagnostic_error or stream_result.stop_reason

            # 检查 AI 返回的错误文本
            stripped = full_text.strip()
            if not has_error and _is_ai_error_text(stripped):
                has_error = True
                error_text = stripped
            if not has_error:
                resolved_text = await _finalize_private_reactions(
                    full_text,
                    conv_id=conv_id,
                    target_user_msg_id=regen_target_user_msg_id,
                    allow_emoji=regen_allow_emoji,
                    allow_no_reply=False,
                    queue=_q,
                    ai_msg_id=ai_msg_id,
                    tts_streamer=regen_tts,
                    emitted_emoji=emitted_emoji,
                )
                if resolved_text is not None:
                    full_text = resolved_text
            if safety_notice:
                full_text = f"{full_text}\n\n[{safety_notice}]".strip()

            if not has_error and await _start_private_memory_search_if_requested(
                full_text, conv_id=conv_id, model_key=model_key,
                original_question=lounge_request_text, queue=_q, ai_msg_id=ai_msg_id,
            ):
                return

            # 检测 [MUSIC:xxx] 指令 → 搜索歌曲并推送卡片数据
            music_matches = MUSIC_CMD_PATTERN.findall(full_text)
            music_cards = []
            if music_matches:
                for keyword in music_matches:
                    keyword = keyword.strip()
                    try:
                        results = await asyncio.to_thread(search_songs, keyword, limit=5)
                        if results:
                            song = results[0]
                            song["audio_url"] = await asyncio.to_thread(get_audio_url, song["id"])
                            song["candidates"] = results[1:4]
                            music_cards.append(song)
                    except Exception:
                        pass
                full_text = MUSIC_CMD_PATTERN.sub("", full_text).strip()

            full_text = await process_pat_commands(
                full_text, source_type="private", source_id=conv_id,
                sender="aion", source_msg_id=ai_msg_id,
            )
            full_text = await process_rps_commands(
                full_text, source_type="private", source_id=conv_id,
                sender="aion", source_msg_id=ai_msg_id,
            )
            full_text = await process_game_invites(
                full_text, source_type="private", source_id=conv_id,
                sender="aion", source_msg_id=ai_msg_id,
            )
            full_text = await process_ambience_commands(
                full_text,
                sender="aion",
                save_system_message=lambda text: _desktop_presence_sys_msg(
                    conv_id, text, after_msg_id=ai_msg_id
                ),
            )
            full_text = await process_desktop_commands(
                full_text,
                sender="aion",
                save_system_message=lambda text: _desktop_presence_sys_msg(
                    conv_id, text, after_msg_id=ai_msg_id
                ),
            )
            full_text = await process_agy_handoff_commands(
                full_text,
                sender="aion",
                source_type="private",
                source_id=conv_id,
                source_msg_id=ai_msg_id,
                save_system_message=lambda text: _desktop_presence_sys_msg(
                    conv_id, text, after_msg_id=ai_msg_id
                ),
            )
            full_text = await process_compositions(
                full_text, source_type="private", source_id=conv_id,
                sender="aion", source_msg_id=ai_msg_id,
            )
            full_text = await process_band_vibration(
                full_text,
                source_type="private",
                source_id=conv_id,
                source_msg_id=ai_msg_id,
            )
            full_text = await process_hug_pillow_commands(
                full_text,
                source_type="private",
                source_id=conv_id,
                source_msg_id=ai_msg_id,
                sender="aion",
                save_system_message=lambda text: _hug_pillow_sys_msg(
                    conv_id, text, after_msg_id=ai_msg_id
                ),
            )

            # 检测 [TOY:x] 指令
            from svakom_ai import process_commands as process_svakom_commands
            full_text = await process_svakom_commands(full_text, ai_msg_id, conv_id=conv_id)
            from ankni_ai import process_commands as process_ankni_commands
            full_text = await process_ankni_commands(full_text, ai_msg_id, conv_id=conv_id)
            toy_matches = TOY_CMD_PATTERN.findall(full_text) if allow_legacy_toy() else []
            full_text = TOY_CMD_PATTERN.sub("", full_text)
            if toy_matches and allow_legacy_toy():
                full_text = TOY_CMD_PATTERN.sub("", full_text).strip()

            # 检测 [PET:xxx] 桌宠指令
            pet_matches = PET_CMD_PATTERN.findall(full_text)
            if pet_matches:
                full_text = PET_CMD_PATTERN.sub("", full_text).strip()

            # 检测 [CAM_CHECK] 指令
            cam_triggered = CAM_CHECK_CMD in full_text
            if cam_triggered:
                full_text = full_text.replace(CAM_CHECK_CMD, "").strip()

            # 检测 [查看动态:n] 指令
            activity_match = ACTIVITY_CHECK_PATTERN.search(full_text)
            activity_n = 0
            if activity_match:
                try:
                    activity_n = int(activity_match.group(1))
                except (ValueError, IndexError):
                    activity_n = 6
                activity_n = max(1, min(12, activity_n)) if activity_n > 0 else 6
                full_text = ACTIVITY_CHECK_PATTERN.sub("", full_text).strip()

            web_search_matches = WEB_SEARCH_CMD_PATTERN.findall(full_text)
            web_extract_matches = WEB_EXTRACT_CMD_PATTERN.findall(full_text)
            if web_search_matches or web_extract_matches:
                full_text = clean_web_command_text(full_text)

            # 检测 [POI_SEARCH:xxx] 指令
            poi_matches = POI_SEARCH_PATTERN.findall(full_text)
            if poi_matches:
                full_text = POI_SEARCH_PATTERN.sub("", full_text).strip()

            # 检测 [视频电话] 指令
            video_call_triggered = VIDEO_CALL_CMD in full_text
            if video_call_triggered:
                full_text = full_text.replace(VIDEO_CALL_CMD, "").strip()

            # 检测 [SELFIE:xxx] / [DRAW:xxx] 生图指令
            selfie_match = SELFIE_CMD_PATTERN.search(full_text)
            draw_match = DRAW_CMD_PATTERN.search(full_text)
            image_gen_prompt = None
            image_gen_is_selfie = False
            if selfie_match:
                image_gen_prompt = selfie_match.group(1).strip()
                image_gen_is_selfie = True
                full_text = SELFIE_CMD_PATTERN.sub("", full_text).strip()
            elif draw_match:
                image_gen_prompt = draw_match.group(1).strip()
                full_text = DRAW_CMD_PATTERN.sub("", full_text).strip()

            # 检测日程指令
            full_text, song_gen_prompt = _extract_song_gen_prompt(full_text)
            if song_gen_prompt:
                full_text = clean_song_visible_reply(full_text)
            full_text = await process_schedule_commands(full_text, conv_id, after_msg_id=ai_msg_id)
            full_text = await _process_home_commands(full_text)
            full_text, luckin_results = await handle_luckin_commands(full_text)
            full_text = await _process_private_wechat_commands(full_text, conv_id, ai_msg_id)
            full_text, _lounge_visits = await handle_lounge_visit_commands(
                full_text,
                actor_id="aion",
                user_text=lounge_request_text,
                start_visit=lambda actor_id, friend_id, topic: _start_private_lounge_visit(
                    actor_id, friend_id, topic, conv_id=conv_id, ai_msg_id=ai_msg_id
                ),
            )

            # 检测 [MOMENT:...] 朋友圈指令
            moment_matches = MOMENT_CMD_PATTERN.findall(full_text)
            if moment_matches:
                full_text = MOMENT_CMD_PATTERN.sub("", full_text).strip()
                for mt_content, mt_reply in moment_matches:
                    mt_content = mt_content.strip()
                    if mt_content:
                        mt_now = time.time()
                        mt_id = f"mt_{int(mt_now*1000)}"
                        expect = 1 if mt_reply == "true" else 0
                        async with get_db() as mt_db:
                            await mt_db.execute(
                                "INSERT INTO moments (id, author, content, source_conv, source_msg_id, expect_reply, created_at) VALUES (?,?,?,?,?,?,?)",
                                (mt_id, "aion", mt_content, conv_id, ai_msg_id, expect, mt_now)
                            )
                            await mt_db.commit()
                        mt_data = {"type": "moment_new", "data": {
                            "id": mt_id, "author": "aion", "content": mt_content,
                            "expect_reply": expect, "created_at": mt_now,
                            "comments": [], "reactions": [],
                        }}
                        await _q.put(mt_data)
                        await manager.broadcast(mt_data)
                        if expect:
                            from routes.moments import _trigger_ai_replies
                            spawn_generation_task(_trigger_ai_replies(mt_id, exclude_author="aion"), background=True)

            # 检测 [MEMORY:xxx] 记忆录入指令
            memory_matches = MEMORY_CMD_PATTERN.findall(full_text)
            if memory_matches:
                full_text = MEMORY_CMD_PATTERN.sub("", full_text).strip()
                for mem_content in memory_matches:
                    mem_content = mem_content.strip()
                    if mem_content:
                        mem_now = time.time()
                        mem_id = f"mem_{int(mem_now*1000)}"
                        vec = await get_embedding(mem_content)
                        async with get_db() as mem_db:
                            await mem_db.execute(
                                "INSERT INTO memories (id, content, type, created_at, source_conv, embedding, keywords, importance, source_start_ts, source_end_ts, unresolved) "
                                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                                (mem_id, mem_content, "重要事件", mem_now, conv_id,
                                 _pack_embedding(vec) if vec else None, '', 0.5, None, None, 0)
                            )
                            await mem_db.commit()
                        mem_data = {"id": mem_id, "content": mem_content, "type": "重要事件",
                                    "created_at": mem_now, "keywords": "", "importance": 0.5,
                                    "source_start_ts": None, "source_end_ts": None}
                        await manager.broadcast({"type": "memory_added", "data": mem_data})
                        mr_data = {'type': 'memory_record', 'msg_id': ai_msg_id, 'content': mem_content, 'mem_id': mem_id}
                        await _q.put(mr_data)
                        await manager.broadcast({"type": "memory_record", "data": mr_data})
                        print(f"[MEMORY] AI 主动录入记忆: {mem_content[:50]}")

            full_text = await _process_wish_commands(
                full_text,
                author="aion",
                source_type="chat_command",
                source_ref=f"{conv_id}:{ai_msg_id}",
            )

            # 检测 [转账：N元] 指令 — AI 转账入账
            transfer_matches = TRANSFER_CMD_PATTERN.findall(full_text)
            for t_amount_str in transfer_matches:
                try:
                    t_val = float(t_amount_str)
                    if t_val > 0:
                        _a_n = wb.get('ai_name', 'AI')
                        _u_n = wb.get('user_name', '用户')
                        async with get_db() as t_db:
                            t_now = time.time()
                            t_id = f"wt_{int(t_now*1000)}"
                            await t_db.execute(
                                "INSERT INTO bookkeeping (id, record_type, amount, description, created_at) VALUES (?,?,?,?,?)",
                                (t_id, 'wallet_ai', -t_val, f'{_a_n}转账给{_u_n} {t_val}元', t_now)
                            )
                            await t_db.commit()
                        await manager.broadcast({"type": "wallet_update"})
                        print(f"[WALLET] AI 转账: -{t_val}元")
                except (ValueError, Exception):
                    pass

            # 清洗 AI 回复中模仿产生的 <meta> 标签
            full_text, kitchen_atts = await finish_kitchen_reply(full_text, actor='aion', state=kitchen_state)
            full_text = await process_widget_control_commands(full_text, "aion")
            full_text = _visible_ai_text(full_text)

            # 将音乐点歌信息存入 attachments，刷新后可显示胶囊
            music_atts = [{"type": "music", "name": s["name"], "artist": s["artist"], "id": s["id"]} for s in music_cards] if music_cards else []
            full_text, image_atts = _extract_reply_image_attachments(full_text)
            reply_atts = _dedupe_attachments(music_atts + luckin_payment_attachments(luckin_results) + image_atts + kitchen_atts)
            reply_atts = await _with_link_previews(full_text, reply_atts)
            full_text = strip_urls_for_message(full_text)
            reply_atts = await with_band_vibration_attachment(ai_msg_id, reply_atts)
            att_json = json.dumps(reply_atts, ensure_ascii=False) if reply_atts else ""

            now2 = time.time()
            async with get_db() as db2:
                await _insert_private_assistant_message(
                    db2,
                    msg_id=ai_msg_id,
                    conv_id=conv_id,
                    content=full_text,
                    created_at=now2,
                    attachments_json=att_json,
                    reasoning_content=usage_meta.get("reasoning_content", "").strip(),
                    model_key=model_key,
                )
                await db2.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now2, conv_id))
                await db2.commit()

            ai_msg = {"id": ai_msg_id, "conv_id": conv_id, "role": "assistant", "content": full_text, "created_at": now2, "attachments": reply_atts, "reasoning_content": usage_meta.get("reasoning_content", "").strip(), "model_key": model_key}
            await manager.broadcast({"type": "msg_created", "data": ai_msg})
            await export_conversation(conv_id)

            # 推送 [TOY:x] 指令到前端
            if toy_matches and allow_legacy_toy():
                toy_data = {'type': 'toy_command', 'commands': toy_matches, 'msg_id': ai_msg_id, 'epoch': __import__('toy_profiles').state()['epoch']}
                await _q.put(toy_data)
                await manager.broadcast({"type": "toy_command", "data": toy_data})
                await _toy_sys_msg(conv_id, toy_matches)

            # 推送 [PET:xxx] 桌宠指令到前端
            if pet_matches and _is_pet_available():
                await manager.broadcast({"type": "pet_command", "data": {"action": pet_matches[-1].lower()}})

            # [CAM_CHECK] 服务端直接触发，前端只显示 UI 指示器
            if cam_triggered:
                cam_data = build_monitor_alert_data('监控查看', type='cam_check', conv_id=conv_id, model_key=model_key, msg_id=ai_msg_id)
                await _q.put(cam_data)
                await manager.broadcast({"type": "cam_check", "data": cam_data})
                spawn_generation_task(_delayed_cam_check(conv_id, model_key), background=True)

            # [POI_SEARCH] 搜索周边 → 携带结果自动追加一轮 Core 回复
            if poi_matches:
                poi_data = {'type': 'poi_search', 'conv_id': conv_id, 'categories': poi_matches, 'msg_id': ai_msg_id}
                await _q.put(poi_data)
                await manager.broadcast({"type": "poi_search", "data": poi_data})
                spawn_generation_task(perform_poi_check(conv_id, model_key, poi_matches), background=True)

            if web_search_matches or web_extract_matches:
                web_data = {
                    'type': 'web_search',
                    'conv_id': conv_id,
                    'searches': web_search_matches,
                    'extracts': web_extract_matches,
                    'msg_id': ai_msg_id,
                }
                await _q.put(web_data)
                await manager.broadcast({"type": "web_search", "data": web_data})
                await _web_search_sys_msg(conv_id, web_search_matches, web_extract_matches, after_msg_id=ai_msg_id)
                spawn_generation_task(perform_web_search_check(conv_id, model_key, web_search_matches, web_extract_matches), background=True)

            # [查看动态:n] 查看设备活动摘要 → 携带摘要自动追加一轮 Core 回复
            if activity_n > 0:
                activity_data = {'type': 'activity_check', 'conv_id': conv_id, 'n': activity_n, 'msg_id': ai_msg_id}
                await _q.put(activity_data)
                await manager.broadcast({"type": "activity_check", "data": activity_data})
                spawn_generation_task(perform_activity_check(conv_id, model_key, activity_n), background=True)

            # [视频电话] 延迟 10 秒后定向推送到最后发消息的客户端
            if video_call_triggered:
                vc_data = {'type': 'video_call_incoming', 'conv_id': conv_id, 'msg_id': ai_msg_id}
                await _q.put(vc_data)
                await _video_call_incoming_sys_msg(conv_id)
                spawn_generation_task(_delayed_video_call(vc_data), background=True)

            # 推送音乐卡片
            if music_cards:
                desktop_handled = await maybe_play_desktop_music(music_cards[0], actor="aion", source="music_cmd")
                music_data = {'type': 'music', 'msg_id': ai_msg_id, 'cards': music_cards, 'desktop_handled': desktop_handled}
                await _q.put(music_data)
                await manager.broadcast({"type": "music", "data": music_data})
                await _music_sys_msg(conv_id, music_cards)

            if image_gen_prompt:
                spawn_generation_task(_do_image_gen(conv_id, ai_msg_id, image_gen_prompt, image_gen_is_selfie, user_references=user_ref_images), background=True)

            if song_gen_prompt:
                sg_data = {'type': 'song_gen_start', 'conv_id': conv_id, 'msg_id': ai_msg_id}
                await _q.put(sg_data)
                await manager.broadcast({"type": "song_gen_start", "data": sg_data})
                spawn_generation_task(_do_song_gen(conv_id, ai_msg_id, song_gen_prompt), background=True)

            debug_data = {
                "type": "debug",
                "model": model_key,
                "model_key": model_key,
                "random_pool": aion_from_pool,
                "msg_id": ai_msg_id,
                "recall_keywords": recall_keywords_str,
                "recall_query": recall_query,
                "recall_topic": topic,
                "is_search_needed": is_search_needed,
                "recalled_memories": debug_recalled,
                "debug_top6": debug_top6_data,
                "usage": {k: v for k, v in usage_meta.items() if not k.startswith("_")} or None,
                "has_error": has_error,
                "error_text": error_text if has_error else None,
            }
            await emit_chat_debug(_q, debug_data, manager)
        except Exception:
            import traceback
            traceback.print_exc()
        finally:
            if active_generations.get(conv_id) is cancel_event:
                active_generations.pop(conv_id, None)
            if regen_tts:
                try:
                    await regen_tts.flush()
                except Exception:
                    pass
            await _q.put({"type": "done"})

    spawn_generation_task(_bg_generate())

    return StreamingResponse(
        stream_generation_queue(_q),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )



class UserReactionRequest(BaseModel):
    emoji: str = ""


class UserReadStampRequest(BaseModel):
    context_limit: int = 30
    whisper_mode: bool = False
    tts_enabled: bool = False
    tts_voice: str = ""
    client_id: str = ""


@router.post("/api/messages/{msg_id}/user-reaction")
async def set_private_user_reaction(msg_id: str, body: UserReactionRequest):
    """用户给私聊 AI 消息贴/取消 emoji（静默记录，不唤醒回复）。"""
    async with get_db() as db:
        db.row_factory = __import__('aiosqlite').Row
        cur = await db.execute("SELECT id, conv_id, role FROM messages WHERE id=?", (msg_id,))
        row = await cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="message not found")
    if row["role"] != "assistant":
        raise HTTPException(status_code=400, detail="only AI messages can receive user reactions")

    raw_emoji = (body.emoji or "").strip()
    if not raw_emoji:
        state = await remove_message_reaction("private", msg_id, "user")
    else:
        clean_emoji = extract_single_emoji(raw_emoji)
        if not clean_emoji:
            raise HTTPException(status_code=400, detail="invalid emoji")
        state = await upsert_message_reaction("private", msg_id, "user", clean_emoji)
    await broadcast_reaction_update("private", row["conv_id"], msg_id, state)
    return {"ok": True, "msg_id": msg_id, **state}


@router.delete("/api/messages/{msg_id}/user-read-stamp")
async def clear_private_user_read_stamp(msg_id: str):
    """用户取消私聊 AI 消息上的「已阅」章（不触发回复）。"""
    async with get_db() as db:
        db.row_factory = __import__('aiosqlite').Row
        cur = await db.execute("SELECT id, conv_id, role FROM messages WHERE id=?", (msg_id,))
        row = await cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="message not found")
    if row["role"] != "assistant":
        raise HTTPException(status_code=400, detail="only AI messages can be stamped")

    state = await remove_message_read("private", msg_id, "user")
    await broadcast_reaction_update("private", row["conv_id"], msg_id, state)
    return {"ok": True, "stamped": False, "msg_id": msg_id, **state}


@router.post("/api/messages/{msg_id}/user-read-stamp")
@cancellable("private", _save_cancelled_reply)
async def stamp_private_message_read(msg_id: str, body: UserReadStampRequest):
    """用户给私聊 AI 消息盖「已阅」章并通知 Aion 响应一次。"""
    if body.client_id:
        manager.set_last_sender(body.client_id)

    async with get_db() as db:
        db.row_factory = __import__('aiosqlite').Row
        cur = await db.execute("SELECT * FROM messages WHERE id=?", (msg_id,))
        target = await cur.fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="message not found")
        if target["role"] != "assistant":
            raise HTTPException(status_code=400, detail="only AI messages can be stamped")
        conv_id = target["conv_id"]
        cur_c = await db.execute("SELECT model FROM conversations WHERE id=?", (conv_id,))
        conv = await cur_c.fetchone()

    state = await record_message_read("private", msg_id, "user", silent_skip=True)
    await broadcast_reaction_update("private", conv_id, msg_id, state)
    await record_aion_private_active()
    cam.reset_patrol_timer()

    user_emoji = ""
    for item in state.get("reactions") or []:
        if item.get("actor") == "user" and item.get("emoji"):
            user_emoji = str(item["emoji"])
            break

    model_key, aion_from_pool = _resolve_private_chat_model(
        conv["model"] if conv else DEFAULT_MODEL,
        allow_random=True,
    )
    merged = await fetch_merged_timeline("aion", body.context_limit, conv_id=conv_id)
    history = render_merged_timeline(await with_family_dynamics(merged), "aion")
    _process_voice_attachments_in_history(history)

    wb = load_worldbook()
    ai_name = wb.get("ai_name") or "AI"
    user_name = wb.get("user_name") or "用户"
    prefix = []
    if wb.get("ai_persona"):
        prefix.append({"role": "system", "content": f"[系统设定 - {ai_name}人设]\n{wb['ai_persona']}"})
    if wb.get("user_persona"):
        prefix.append({"role": "system", "content": f"[系统设定 - {user_name}信息]\n{wb['user_persona']}"})
    if wb.get("system_prompt") and wb.get("system_prompt_enabled", True):
        prefix.append({"role": "system", "content": f"[系统提示]\n{wb['system_prompt']}"})
    if prefix:
        history = prefix + history

    cap_idx = len(prefix) if prefix else 0
    inject_offset = 0
    allow_no_reply = is_capability_enabled(AUTONOMOUS_NO_REPLY_CAPABILITY_KEY)
    excluded_caps = {EMOJI_REACTION_CAPABILITY_KEY}
    if not allow_no_reply:
        excluded_caps.add(AUTONOMOUS_NO_REPLY_CAPABILITY_KEY)

    inject_offset = await _insert_private_ability_block(
        history,
        cap_idx,
        inject_offset,
        user_name=user_name,
        ai_name=ai_name,
        model_key=model_key,
        whisper_mode=body.whisper_mode,
        conv_id=conv_id,
        excluded_capabilities=excluded_caps,
    )

    now_str = datetime.now().strftime("%Y年%m月%d日  %H:%M:%S")
    bg_block = f"系统当前的准确时间是 {now_str}"
    health_text = await build_health_summary()
    if health_text:
        bg_block += health_text
    history.insert(cap_idx + inject_offset, {"role": "user", "content": bg_block})
    history.insert(cap_idx + inject_offset + 1, {"role": "assistant", "content": "收到。"})

    stamp_notice = build_user_read_stamp_notice(user_name, target["content"] or "", emoji=user_emoji)
    history.append({
        "role": "user",
        "content": append_message_meta(stamp_notice, time.time(), "已阅通知"),
    })

    ai_msg_id = f"msg_{int(time.time()*1000)}_ai"
    usage_meta: dict = {
        "_chat_log": {"conv_id": conv_id, "msg_id": ai_msg_id, "model_key": model_key, "random_pool": bool(aion_from_pool)},
        "_agy_session": {"key": f"private:{conv_id}", "kind": "chat", "pending_ai_msg_id": ai_msg_id},
    }
    cancel_event = asyncio.Event()
    active_generations[conv_id] = cancel_event
    _q: asyncio.Queue = GenerationQueue()
    stamp_tts = None
    if body.tts_enabled and body.tts_voice:
        stamp_tts = TTSStreamer(
            ai_msg_id,
            body.tts_voice,
            manager,
            low_latency_first_chunk=resolve_model_transport_mode(model_key) == "safe_live",
        )
    manager.set_tts_fallback(body.tts_enabled, body.tts_voice)

    async def _bg_generate():
        full_text = ""
        visible_text = ""
        has_error = False
        error_text = None
        try:
            await _q.put({"id": ai_msg_id, "type": "start"})
            kitchen_state = {}

            async def content_stream():
                async def _raw_stream():
                    _mark_first_text = model_started()
                    async for chunk in kitchen_stream(
                        history,
                        lambda prompts: stream_ai(prompts, model_key, usage_meta, cancel_event=cancel_event),
                        actor="aion",
                        scope="private",
                        parent_id=conv_id,
                        query=stamp_notice,
                        queue=_q,
                        state=kitchen_state,
                        model_key=model_key,
                    ):
                        if chunk.startswith(CLI_STATUS_PREFIX):
                            await _q.put({"type": "cli_status", "text": chunk[len(CLI_STATUS_PREFIX):]})
                            yield StreamActivity()
                            continue
                        _mark_first_text(chunk)
                        yield chunk

                async for out_chunk in intercept_reaction_stream(
                    _raw_stream(),
                    allow_emoji=False,
                    allow_no_reply=allow_no_reply,
                ):
                    yield out_chunk

            stream_result, visible_text, _used_fallback, manual_retry = await _consume_chat_realtime_stream(
                content_stream,
                _q,
                model_key=model_key,
                tts_streamer=stamp_tts,
            )
            if manual_retry:
                await _save_stopped_chat_reply(conv_id, ai_msg_id, visible_text, stream_result, _q)
                return
            full_text = stream_result.committed_text
            safety_notice = stream_result.notice
            has_error = stream_result.stop_reason is not None
            error_text = stream_result.diagnostic_error or stream_result.stop_reason

            stripped = full_text.strip()
            if not has_error and _is_ai_error_text(stripped):
                has_error = True
                error_text = stripped
            if not has_error:
                resolved_text = await _finalize_private_reactions(
                    full_text,
                    conv_id=conv_id,
                    target_user_msg_id="",
                    allow_emoji=False,
                    allow_no_reply=allow_no_reply,
                    queue=_q,
                    ai_msg_id=ai_msg_id,
                    tts_streamer=stamp_tts,
                )
                if resolved_text is None:
                    return
                full_text = resolved_text
            if safety_notice:
                full_text = f"{full_text}\n\n[{safety_notice}]".strip()

            full_text = await process_pat_commands(
                full_text, source_type="private", source_id=conv_id,
                sender="aion", source_msg_id=ai_msg_id,
            )
            full_text = await process_ambience_commands(
                full_text,
                sender="aion",
                save_system_message=lambda text: _desktop_presence_sys_msg(
                    conv_id, text, after_msg_id=ai_msg_id
                ),
            )
            full_text = await process_desktop_commands(
                full_text,
                sender="aion",
                save_system_message=lambda text: _desktop_presence_sys_msg(
                    conv_id, text, after_msg_id=ai_msg_id
                ),
            )
            full_text = await process_agy_handoff_commands(
                full_text,
                sender="aion",
                source_type="private",
                source_id=conv_id,
                source_msg_id=ai_msg_id,
                save_system_message=lambda text: _desktop_presence_sys_msg(
                    conv_id, text, after_msg_id=ai_msg_id
                ),
            )
            full_text, kitchen_atts = await finish_kitchen_reply(full_text, actor="aion", state=kitchen_state)
            full_text = await process_widget_control_commands(full_text, "aion")
            full_text = _visible_ai_text(full_text)
            full_text, image_atts = _extract_reply_image_attachments(full_text)
            reply_atts = _dedupe_attachments(image_atts + kitchen_atts)
            reply_atts = await _with_link_previews(full_text, reply_atts)
            full_text = strip_urls_for_message(full_text)
            att_json = json.dumps(reply_atts, ensure_ascii=False) if reply_atts else ""

            now2 = time.time()
            async with get_db() as db2:
                await _insert_private_assistant_message(
                    db2,
                    msg_id=ai_msg_id,
                    conv_id=conv_id,
                    content=full_text,
                    created_at=now2,
                    attachments_json=att_json,
                    reasoning_content=usage_meta.get("reasoning_content", "").strip(),
                    model_key=model_key,
                )
                await db2.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now2, conv_id))
                await db2.commit()

            ai_msg = {
                "id": ai_msg_id,
                "conv_id": conv_id,
                "role": "assistant",
                "content": full_text,
                "created_at": now2,
                "attachments": reply_atts,
                "reasoning_content": usage_meta.get("reasoning_content", "").strip(),
                "model_key": model_key,
            }
            await manager.broadcast({"type": "msg_created", "data": ai_msg})
            await export_conversation(conv_id)

            debug_data = {
                "type": "debug",
                "model": model_key,
                "model_key": model_key,
                "random_pool": aion_from_pool,
                "msg_id": ai_msg_id,
                "usage": {k: v for k, v in usage_meta.items() if not k.startswith("_")} or None,
                "has_error": has_error,
                "error_text": error_text if has_error else None,
            }
            await emit_chat_debug(_q, debug_data, manager)
        except Exception:
            import traceback
            traceback.print_exc()
        finally:
            if active_generations.get(conv_id) is cancel_event:
                active_generations.pop(conv_id, None)
            if stamp_tts:
                try:
                    await stamp_tts.flush()
                except Exception:
                    pass
            await _q.put({"type": "done"})

    spawn_generation_task(_bg_generate())

    return StreamingResponse(
        stream_generation_queue(_q),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
