"""
日程 / 闹铃管理器
- 后台线程每 30 秒扫描一次到期的闹铃
- 触发时组装 Prompt（世界书 + 记忆 + 上下文）调用 Core，与监控唤醒一致
- 所有日程持久化在 SQLite schedules 表，重启后自动恢复
"""

import asyncio, json, time, threading, logging, re
from datetime import datetime
from pathlib import Path

import aiosqlite

from config import (
    ALARM_TTS_DIR,
    DB_PATH,
    DEFAULT_ALARM_AUDIO_URL,
    DEFAULT_ALARM_VOICE_TEXT,
    DEFAULT_MODEL,
    MODELS,
    load_worldbook,
    SETTINGS,
    resolve_model_transport_mode,
)
from database import get_db
from active_window_state import last_user_private_conversation
from ws import manager
from band_commands import process_band_vibration, with_band_vibration_attachment
from hug_pillow_commands import process_hug_pillow_commands
from capabilities import process_pat_commands, is_capability_enabled
from chat_web_cards import PROMPT as WEB_CARD_PROMPT, prose_chunks, strip_drawings
from game_invites import process_game_invites
from chat_ambience import process_ambience_commands
from desktop_presence import (
    build_desktop_presence_wakeup_block,
    maybe_play_desktop_music,
    process_desktop_commands,
)
from compositions import process_compositions
from rps import process_rps_commands
from ai_providers import stream_ai, CLI_STATUS_PREFIX
from memory import recall_memories, format_recalled_memories_for_prompt
from music import search_songs, get_audio_url
from routes.music import MUSIC_CMD_PATTERN, parse_music_command
from schedule_history import finish_schedule
from stream_safety import (
    CHAT_STREAM_POLICY,
    StreamSafetyResult,
    consume_safe_stream,
)
from tts import TTSStreamer, synthesize_text_to_mp3
from web_search import WebCommandStreamFilter
from capabilities import build_band_note_ability_text, build_music_ability_text
from proactive_companionship import (
    PROACTIVE_TYPE,
    claim_proactive_timer,
    proactive_ability_text,
)
from safe_live_stream import consume_safe_live_stream
from realtime_stream_transport import RealtimeTransportOutcome, consume_realtime_transport
from autonomy_state import autonomy_prompt_text
from peer_dm import PEER_DM_HINT
from peer_dm_wake import WakePeerReply
from wechat_bridge import (
    dispatch_wechat_message,
    process_wechat_outbound_commands,
    record_wechat_route,
)

log = logging.getLogger("schedule")
BACKGROUND_CLI_META = {"antigravity_print_timeout": "90s"}


def proactive_monitor_card_title(actor_name: str, snapshot_attachment) -> str:
    return f"{actor_name}查看了监控" if snapshot_attachment else ""


async def extract_background_music(full_text: str) -> tuple[str, list[dict], list[dict]]:
    music_matches = MUSIC_CMD_PATTERN.findall(full_text or "")
    music_cards: list[dict] = []
    if music_matches:
        for raw_match in music_matches:
            keyword, tags = parse_music_command(raw_match)
            if not keyword:
                continue
            try:
                results = await asyncio.to_thread(search_songs, keyword, limit=5)
                if results:
                    song = results[0]
                    song["audio_url"] = await asyncio.to_thread(get_audio_url, song["id"])
                    song["candidates"] = results[1:4]
                    if tags:
                        song["playlist_tags"] = tags
                    music_cards.append(song)
            except Exception:
                pass
        full_text = MUSIC_CMD_PATTERN.sub("", full_text).strip()
    music_atts = [
        {"type": "music", "name": s["name"], "artist": s["artist"], "id": s["id"]}
        for s in music_cards
    ] if music_cards else []
    return full_text, music_cards, music_atts


async def broadcast_background_music(
    music_cards: list[dict],
    *,
    ai_msg_id: str,
    sender: str,
    is_chatroom: bool,
) -> None:
    if not music_cards:
        return
    desktop_handled = await maybe_play_desktop_music(
        music_cards[0], actor=sender, source="music_cmd"
    )
    music_data: dict = {
        "type": "music",
        "msg_id": ai_msg_id,
        "cards": music_cards,
        "autoplay": not desktop_handled,
        "desktop_handled": desktop_handled,
    }
    if is_chatroom:
        music_data["source"] = "chatroom"
    await manager.broadcast({"type": "music", "data": music_data})


async def _consume_background_stream(
    source,
    command_filter: WebCommandStreamFilter,
    tts_streamer: TTSStreamer | None,
) -> StreamSafetyResult:
    async def on_commit(chunk: str) -> None:
        if not tts_streamer:
            return
        visible = command_filter.feed(chunk)
        if visible:
            await tts_streamer.feed_async(visible)

    result = await consume_safe_stream(source, CHAT_STREAM_POLICY, on_commit)
    if tts_streamer:
        visible_tail = command_filter.flush()
        if visible_tail:
            await tts_streamer.feed_async(visible_tail)
    return result


async def _consume_background_realtime_stream(
    source_factory,
    *,
    model_key: str,
    tts_streamer: TTSStreamer | None = None,
) -> RealtimeTransportOutcome:
    """Use the shared opt-in dispatcher for chat-targeted wakeup replies."""

    async def safe_consumer(source):
        command_filter = WebCommandStreamFilter()

        async def on_commit(chunk: str) -> None:
            if not tts_streamer:
                return
            visible = command_filter.feed(chunk)
            if visible:
                await tts_streamer.feed_async(visible)

        result = await consume_safe_live_stream(source, on_commit)
        if result.stop_reason is None and tts_streamer:
            visible_tail = command_filter.flush()
            if visible_tail:
                await tts_streamer.feed_async(visible_tail)
        return result, ""

    async def legacy_consumer(source):
        result = await _consume_background_stream(
            source,
            WebCommandStreamFilter(),
            tts_streamer,
        )
        return result, ""

    return await consume_realtime_transport(
        mode=resolve_model_transport_mode(model_key),
        source_factory=source_factory,
        safe_consumer=safe_consumer,
        legacy_consumer=legacy_consumer,
        reset_visible=lambda: None,
        tts_streamer=tts_streamer,
    )


def _new_background_meta() -> dict:
    return dict(BACKGROUND_CLI_META)


def _load_connor_stream_runtime():
    """Resolve Connor's route-owned model stream without creating an import cycle."""
    from chatroom import load_chatroom_config
    from routes.chatroom import _resolve_connor_model, _stream_connor_model

    return _resolve_connor_model, _stream_connor_model, load_chatroom_config


async def _broadcast_trigger_debug(
    *,
    msg_id: str,
    model_key: str,
    usage_meta: dict | None,
    prompt_messages: list | None,
    recalled_memories: list | None = None,
    has_error: bool = False,
    error_text: str | None = None,
) -> None:
    prompt_messages = prompt_messages or []
    debug_data = {
        "type": "debug",
        "model": model_key,
        "msg_id": msg_id,
        "recalled_memories": recalled_memories or [],
        "prompt_messages": prompt_messages,
        "prompt_count": len(prompt_messages),
        "usage": usage_meta if usage_meta else None,
        "has_error": has_error,
        "error_text": error_text if has_error else None,
    }
    await manager.broadcast({"type": "debug", "data": debug_data})


def _tts_voice_for_target(is_chatroom: bool, sender: str) -> str:
    if is_chatroom:
        try:
            from chatroom import load_chatroom_config
            cfg = load_chatroom_config()
        except Exception:
            return ""
        if not cfg.get("tts_enabled"):
            return ""
        key = "tts_aion_voice" if sender == "aion" else "tts_connor_voice"
        return (cfg.get(key) or "").strip()
    if not manager.any_tts_enabled():
        return ""
    return (manager.get_tts_voice() or "").strip()


def resolve_alarm_tts_voice(speaker: str) -> str:
    normalized = "connor" if (speaker or "").strip().lower() == "connor" else "aion"
    cfg = {}
    try:
        from chatroom import load_chatroom_config
        cfg = load_chatroom_config() or {}
    except Exception:
        cfg = {}
    if normalized == "connor":
        voice = (cfg.get("tts_connor_voice") or "").strip()
        if voice:
            return voice
        minimax_id = (SETTINGS.get("minimax_connor_voice_id") or "").strip()
        return f"minimax:{minimax_id}" if minimax_id else ""
    voice = (cfg.get("tts_aion_voice") or "").strip()
    if voice:
        return voice
    active_voice = (manager.get_tts_voice() or "").strip()
    if active_voice:
        return active_voice
    minimax_id = (SETTINGS.get("minimax_aion_voice_id") or "").strip()
    return f"minimax:{minimax_id}" if minimax_id else ""


def _resolve_alarm_payload(item: dict) -> dict:
    raw_voice_text = (item.get("voice_text") or "").strip()
    raw_audio_url = (item.get("voice_audio_url") or "").strip()
    audio_url = raw_audio_url or DEFAULT_ALARM_AUDIO_URL
    if audio_url.startswith("/alarm-tts/"):
        filename = Path(audio_url).name
        if not filename or not (ALARM_TTS_DIR / filename).is_file():
            audio_url = DEFAULT_ALARM_AUDIO_URL
    use_default = audio_url == DEFAULT_ALARM_AUDIO_URL and not raw_voice_text
    raw_speaker = (item.get("voice_speaker") or "").strip().lower()
    origin = (item.get("origin") or "aion").strip().lower()
    if use_default:
        voice_speaker = "aion"
    elif raw_speaker in ("aion", "connor"):
        voice_speaker = raw_speaker
    elif origin == "connor":
        voice_speaker = "connor"
    else:
        voice_speaker = "aion"
    return {
        "voice_speaker": voice_speaker,
        "speaker_name": get_schedule_origin_name(voice_speaker),
        "voice_text": raw_voice_text or DEFAULT_ALARM_VOICE_TEXT,
        "audio_url": audio_url,
    }


async def synthesize_alarm_voice(schedule_id: str, speaker: str, voice_text: str) -> str:
    text = (voice_text or "").strip()
    if not schedule_id or not text:
        return DEFAULT_ALARM_AUDIO_URL
    voice = resolve_alarm_tts_voice(speaker)
    if not voice:
        log.warning("alarm TTS skipped: no configured voice for speaker=%s", speaker)
        return DEFAULT_ALARM_AUDIO_URL
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", schedule_id)
    output_path = ALARM_TTS_DIR / f"{safe_id}.mp3"
    try:
        await synthesize_text_to_mp3(
            text,
            voice,
            output_path,
            min_chars=120,
            max_chars=240,
            concurrency=1,
            segment_prefix=f"alarm_{safe_id}",
        )
        audio_url = f"/alarm-tts/{safe_id}.mp3"
        async with get_db() as db:
            await db.execute(
                "UPDATE schedules SET voice_audio_url=? WHERE id=?",
                (audio_url, schedule_id),
            )
            await db.commit()
        await manager.broadcast({"type": "schedule_changed"})
        return audio_url
    except Exception as error:
        log.warning("alarm TTS synthesis failed for %s: %s", schedule_id, error)
        return DEFAULT_ALARM_AUDIO_URL


def _log_alarm_tts_task(task: asyncio.Task) -> None:
    try:
        task.result()
    except asyncio.CancelledError:
        pass
    except Exception as error:
        log.warning("alarm TTS background task failed: %s", error)


def spawn_alarm_voice_synthesis(schedule_id: str, speaker: str, voice_text: str):
    if not schedule_id or not (voice_text or "").strip():
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    task = loop.create_task(synthesize_alarm_voice(schedule_id, speaker, voice_text))
    task.add_done_callback(_log_alarm_tts_task)
    return task

# ── 文本指令正则 ──────────────────────────────────
_SCHEDULE_OPEN = r"[\[［]\s*"
_SCHEDULE_CLOSE = r"\s*[\]］]"
_SCHEDULE_COLON = r"\s*[:：]\s*"
_SCHEDULE_PIPE = r"\s*[|｜]\s*"
_SCHEDULE_FLAGS = re.IGNORECASE

ALARM_CMD = re.compile(
    rf"{_SCHEDULE_OPEN}ALARM{_SCHEDULE_COLON}(.+?){_SCHEDULE_PIPE}(.+?){_SCHEDULE_CLOSE}",
    _SCHEDULE_FLAGS,
)
REMINDER_CMD = re.compile(
    rf"{_SCHEDULE_OPEN}REMINDER{_SCHEDULE_COLON}(.+?){_SCHEDULE_PIPE}(.+?){_SCHEDULE_CLOSE}",
    _SCHEDULE_FLAGS,
)
MONITOR_CMD = re.compile(
    rf"{_SCHEDULE_OPEN}MONITOR{_SCHEDULE_COLON}(.+?){_SCHEDULE_PIPE}(.+?){_SCHEDULE_CLOSE}",
    _SCHEDULE_FLAGS,
)
SCHEDULE_DEL_CMD = re.compile(
    rf"{_SCHEDULE_OPEN}SCHEDULE_DEL{_SCHEDULE_COLON}(.+?){_SCHEDULE_CLOSE}",
    _SCHEDULE_FLAGS,
)
SCHEDULE_LIST_CMD = re.compile(
    rf"{_SCHEDULE_OPEN}SCHEDULE_LIST{_SCHEDULE_CLOSE}",
    _SCHEDULE_FLAGS,
)


def get_schedule_origin_name(origin: str | None) -> str:
    """Return the configured display name for the schedule creator."""
    wb = load_worldbook()
    origin = (origin or "aion").strip().lower()
    if origin == "connor":
        try:
            from chatroom import load_chatroom_config
            cfg = load_chatroom_config()
            return (cfg.get("connor_name") or "AI").strip() or "AI"
        except Exception:
            return "AI"
    if origin == "user":
        return (wb.get("user_name") or "用户").strip() or "用户"
    return (wb.get("ai_name") or "AI").strip() or "AI"


def _parse_dt(raw: str) -> str | None:
    """尝试把 AI 输出的时间字符串解析为 ISO 格式，失败返回 None"""
    raw = raw.strip()
    # ISO 格式的 T 分隔符统一替换为空格
    raw = raw.replace("T", " ")
    # 带时间的格式
    for fmt in (
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%Y/%m/%d %H:%M",
        "%Y/%m/%d %H:%M",
        "%m-%d %H:%M",
        "%m-%d %H:%M",
        "%m/%d %H:%M",
    ):
        try:
            dt = datetime.strptime(raw, fmt)
            if dt.year == 1900:
                dt = dt.replace(year=datetime.now().year)
            return dt.strftime("%Y-%m-%d %H:%M")
        except ValueError:
            continue
    # 纯日期格式（REMINDER 可能不带时间）→ 默认 09:00
    for fmt in (
        "%Y-%m-%d",
        "%Y/%m/%d",
        "%m-%d",
        "%m/%d",
    ):
        try:
            dt = datetime.strptime(raw, fmt)
            if dt.year == 1900:
                dt = dt.replace(year=datetime.now().year)
            dt = dt.replace(hour=9, minute=0)
            return dt.strftime("%Y-%m-%d %H:%M")
        except ValueError:
            continue
    return None


def _is_schedule_time_stale(dt_text: str, *, grace_seconds: int = 90) -> bool:
    try:
        dt = datetime.strptime(dt_text.replace("T", " "), "%Y-%m-%d %H:%M")
    except ValueError:
        return False
    return dt.timestamp() < time.time() - grace_seconds


# ── ScheduleManager ───────────────────────────────
class ScheduleManager:
    def __init__(self):
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._running = False

    def set_event_loop(self, loop: asyncio.AbstractEventLoop):
        self._loop = loop

    def start(self):
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._check_loop, daemon=True)
        self._thread.start()
        log.info("ScheduleManager started")

    def stop(self):
        self._running = False

    # ── 后台轮询 ──────────────────────────────────
    def _check_loop(self):
        while self._running:
            tick_future = asyncio.run_coroutine_threadsafe(self._tick(), self._loop)
            try:
                tick_future.result(timeout=CHAT_STREAM_POLICY.total_timeout + 30)
            except Exception as error:
                tick_future.cancel()
                log.exception(
                    "schedule tick error (%s)",
                    type(error).__name__,
                )
            # 每 5 秒检查一次
            for _ in range(10):          # 5s = 10 × 0.5s
                if not self._running:
                    return
                time.sleep(0.5)

    async def _tick(self):
        now_iso = datetime.now().strftime("%Y-%m-%d %H:%M")
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT * FROM schedules WHERE status='active' AND type='alarm' AND trigger_at <= ?",
                (now_iso,),
            )
            due_alarms = [dict(r) for r in await cur.fetchall()]
            cur = await db.execute(
                "SELECT * FROM schedules WHERE status='active' AND type='monitor' AND trigger_at <= ?",
                (now_iso,),
            )
            due_monitors = [dict(r) for r in await cur.fetchall()]
            cur = await db.execute(
                "SELECT * FROM schedules WHERE status='active' AND type=? AND trigger_at <= ?",
                (PROACTIVE_TYPE, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
            )
            due_proactive = [dict(r) for r in await cur.fetchall()]
        for item in due_alarms:
            await self._fire_alarm(item)
        for item in due_monitors:
            await self._fire_monitor(item)
        for item in due_proactive:
            await self._fire_monitor(item)

    def _resolve_target(self, item: dict) -> dict:
        """根据日程来源和用户最后活跃窗口，确定响应目标。
        返回:
          {"type": "private", "conv_id": ...}
          或 {"type": "chatroom", "room_id": ...}
        """
        origin = item.get("origin", "aion")
        if origin == "connor":
            room_id = manager.get_connor_last_active()
            if room_id:
                return {"type": "chatroom", "room_id": room_id}
            # Connor 侧没有活跃记录，回退到创建时的 room_id
            origin_room = item.get("origin_room_id", "")
            if origin_room:
                return {"type": "chatroom", "room_id": origin_room}
            return {"type": "private"}

        else:  # aion
            last = manager.get_aion_last_active()
            if last and last.startswith("chatroom:"):
                return {"type": "chatroom", "room_id": last.split(":", 1)[1]}
            if last == "private":
                return {"type": "private"}
            # Aion 侧没有活跃记录，回退到创建时的 room_id
            origin_room = item.get("origin_room_id", "")
            if origin_room:
                return {"type": "chatroom", "room_id": origin_room}
            return {"type": "private"}

    async def fire_app_supervision_checkpoint(
        self,
        group: dict,
        *,
        event_id: str,
        checkpoint_minutes: int,
    ) -> None:
        display_name = str(group.get("displayName") or group.get("groupId") or "应用")
        role_id = "connor" if group.get("roleId") == "connor" else "aion"
        role_name = get_schedule_origin_name(role_id)
        minutes = int(checkpoint_minutes)
        capture_requested_at = time.time()
        from camera import cam as _cam
        checkpoint_data = {
            "capture_only": True,
            "reason": "app_supervision_checkpoint",
            "event_id": event_id,
        }
        if _cam.is_alert_sound_muted():
            checkpoint_data["mute_alert_sound"] = True
        await manager.broadcast({
            "type": "cam_check",
            "data": checkpoint_data,
        })
        from phone_screen import wait_for_phone_screen_result_after, freeze_phone_screen
        status, phone_path = await wait_for_phone_screen_result_after(capture_requested_at)
        if status == "locked":
            return
        if status == "timeout":
            from activity import device_context_store
            if device_context_store.slots.get("screen", {}).get("value") == "off":
                return
        phone_attachment = (
            freeze_phone_screen(phone_path, event_id=event_id)
            if phone_path is not None else ""
        )

        alarm_item = {
            "id": event_id,
            "content": f"{display_name}本轮累计达到 {minutes} 分钟检查点，请结合最近对话和当前应用状态自然回复，并自行决定是否干预。",
            "trigger_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "origin": role_id,
            "origin_room_id": "",
            "_app_supervision_checkpoint": True,
            "_app_supervision_display": f"【{display_name}本轮累计达到{minutes}分钟检查，唤醒{role_name}进行判定。】",
        }
        if phone_attachment:
            alarm_item["_app_supervision_phone_attachment"] = phone_attachment
        await self._fire_alarm(alarm_item)

    async def _save_to_private(
        self,
        conv_id: str,
        sys_content: str,
        ai_text: str,
        ai_msg_id: str,
        att_json: str,
        music_atts: list,
        reasoning_content: str = "",
        system_atts: list | None = None,
        model_key: str = "",
        expressive_autoplay: bool = True,
    ):
        """将系统消息和 AI 回复保存到 Aion 私聊"""
        system_atts = list(system_atts or [])
        if sys_content:
            if ai_msg_id and not any(
                isinstance(item, dict)
                and item.get("type") == "system_notice_order"
                and item.get("before_msg_id")
                for item in system_atts
            ):
                system_atts.append({
                    "type": "system_notice_order",
                    "before_msg_id": ai_msg_id,
                })
            now = time.time()
            sys_msg_id = f"msg_{int(now*1000)}_st"
            system_att_json = (
                json.dumps(system_atts, ensure_ascii=False) if system_atts else "[]"
            )
            async with get_db() as db:
                await db.execute(
                    "INSERT INTO messages (id, conv_id, role, content, created_at, attachments) VALUES (?,?,?,?,?,?)",
                    (
                        sys_msg_id,
                        conv_id,
                        "system",
                        sys_content,
                        now,
                        system_att_json,
                    ),
                )
                await db.commit()
            sys_msg = {"id": sys_msg_id, "conv_id": conv_id, "role": "system",
                       "content": sys_content, "created_at": now,
                       "attachments": system_atts}
            await manager.broadcast({"type": "msg_created", "data": sys_msg})

        now2 = time.time()
        music_atts = await with_band_vibration_attachment(ai_msg_id, music_atts)
        att_json = json.dumps(music_atts, ensure_ascii=False) if music_atts else "[]"
        async with get_db() as db:
            from chatroom import insert_private_assistant_message
            await insert_private_assistant_message(
                db,
                msg_id=ai_msg_id,
                conv_id=conv_id,
                content=ai_text,
                created_at=now2,
                attachments_json=att_json,
                reasoning_content=reasoning_content,
                model_key=model_key,
            )
            await db.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now2, conv_id))
            await db.commit()
        ai_msg = {"id": ai_msg_id, "conv_id": conv_id, "role": "assistant",
                  "content": ai_text, "created_at": now2, "attachments": music_atts,
                  "reasoning_content": reasoning_content, "model_key": model_key or ""}
        await manager.broadcast({"type": "msg_created", "data": ai_msg}, expressive_autoplay=expressive_autoplay)

        from routes.files import export_conversation
        await export_conversation(conv_id)

    async def _save_to_chatroom(
        self,
        room_id: str,
        sender: str,
        sys_content: str,
        ai_text: str,
        ai_msg_id: str,
        att_json: str,
        music_atts: list,
        reasoning_content: str = "",
        system_atts: list | None = None,
        model_key: str = "",
        expressive_autoplay: bool = True,
    ):
        """将系统消息和 AI 回复保存到聊天室（群聊/Connor 私聊）"""
        system_atts = list(system_atts or [])
        if sys_content:
            if ai_msg_id and not any(
                isinstance(item, dict)
                and item.get("type") == "system_notice_order"
                and item.get("before_msg_id")
                for item in system_atts
            ):
                system_atts.append({
                    "type": "system_notice_order",
                    "before_msg_id": ai_msg_id,
                })
            now = time.time()
            sys_msg_id = f"cm_{int(now*1000)}_sys"
            system_att_json = (
                json.dumps(system_atts, ensure_ascii=False) if system_atts else "[]"
            )
            async with get_db() as db:
                await db.execute(
                    "INSERT INTO chatroom_messages (id, room_id, sender, content, created_at, attachments) VALUES (?,?,?,?,?,?)",
                    (
                        sys_msg_id,
                        room_id,
                        "system",
                        sys_content,
                        now,
                        system_att_json,
                    ),
                )
                await db.commit()
            sys_msg = {"id": sys_msg_id, "room_id": room_id, "sender": "system",
                       "content": sys_content, "created_at": now,
                       "attachments": system_atts}
            await manager.broadcast({"type": "chatroom_msg_created", "data": sys_msg})

        now2 = time.time()
        music_atts = await with_band_vibration_attachment(ai_msg_id, music_atts)
        att_json = json.dumps(music_atts, ensure_ascii=False) if music_atts else "[]"
        async with get_db() as db:
            col_cur = await db.execute("PRAGMA table_info(chatroom_messages)")
            cols = {r[1] for r in await col_cur.fetchall()}
            if ("model_key" in cols) or (not cols and model_key):
                await db.execute(
                    "INSERT INTO chatroom_messages (id, room_id, sender, content, created_at, attachments, reasoning_content, model_key) VALUES (?,?,?,?,?,?,?,?)",
                    (ai_msg_id, room_id, sender, ai_text, now2, att_json, reasoning_content, model_key or ""),
                )
            else:
                await db.execute(
                    "INSERT INTO chatroom_messages (id, room_id, sender, content, created_at, attachments, reasoning_content) VALUES (?,?,?,?,?,?,?)",
                    (ai_msg_id, room_id, sender, ai_text, now2, att_json, reasoning_content),
                )
            await db.execute("UPDATE chatroom_rooms SET updated_at=? WHERE id=?", (now2, room_id))
            await db.commit()
        ai_msg = {"id": ai_msg_id, "room_id": room_id, "sender": sender,
                  "content": ai_text, "created_at": now2, "attachments": music_atts,
                  "reasoning_content": reasoning_content, "model_key": model_key or ""}
        await manager.broadcast({"type": "chatroom_msg_created", "data": ai_msg}, expressive_autoplay=expressive_autoplay)

    # ── 触发闹铃 ─────────────────────────────────
    async def _fire_alarm(self, item: dict):
        sid = item["id"]
        content = item["content"]
        trigger_at = item["trigger_at"]
        origin = item.get("origin", "aion")
        is_proactive = item.get("type") == PROACTIVE_TYPE
        is_app_checkpoint = bool(item.get("_app_supervision_checkpoint"))
        checkpoint_display = str(item.get("_app_supervision_display") or "").strip()
        checkpoint_phone_attachment = str(
            item.get("_app_supervision_phone_attachment") or ""
        ).strip()
        origin_name = get_schedule_origin_name(origin)
        log.info("firing alarm %s: %s @%s (origin=%s)", sid, content, trigger_at, origin)

        # 标记为已触发
        if is_proactive:
            if not await claim_proactive_timer(sid):
                return
        elif not is_app_checkpoint:
            async with aiosqlite.connect(DB_PATH) as db:
                changed = await finish_schedule(db, sid, "triggered")
                await db.commit()
            if not changed:
                return

        is_normal_alarm = not is_app_checkpoint and not is_proactive
        # 广播给前端弹窗，同时保留唤醒定闹铃的人发一条聊天消息（普通闹铃期间不再叠加流式 TTS 避免重音）
        if is_normal_alarm:
            if _is_schedule_time_stale(trigger_at, grace_seconds=180):
                log.info("skipping stale alarm broadcast %s @%s", sid, trigger_at)
                await manager.broadcast({"type": "schedule_changed"})
                return
            voice_payload = _resolve_alarm_payload(item)
            await manager.broadcast({
                "type": "schedule_alarm",
                "data": {
                    "id": sid,
                    "content": content,
                    "trigger_at": trigger_at,
                    "origin": origin,
                    "origin_name": origin_name,
                    **voice_payload,
                },
            })
            await manager.broadcast({"type": "schedule_changed"})

        # ── 确定响应目标 ──
        effective_origin = origin
        if origin == "user" and (item.get("voice_speaker") or "").strip().lower() == "connor":
            effective_origin = "connor"
        target_item = {**item, "origin": effective_origin} if effective_origin != origin else item
        target = self._resolve_target(target_item)
        is_chatroom = target["type"] == "chatroom"
        sender = "connor" if effective_origin == "connor" else "aion"

        # ── 组装 Prompt 调用 Core（与 camera._call_core 一致） ──
        wb = load_worldbook()
        user_name = wb.get("user_name", "你")
        ai_name = wb.get("ai_name", "AI")
        heart_rate_block = ""
        try:
            from health_context import build_heart_rate_prompt_block
            heart_rate_block = await build_heart_rate_prompt_block(user_name)
        except Exception:
            heart_rate_block = ""

        # 获取 conv_id（始终需要，用于 Aion 的上下文获取和保存）
        async with get_db() as db:
            db.row_factory = aiosqlite.Row
            conv = await last_user_private_conversation(db)
            if not conv:
                return
            conv_id = conv["id"]
            model_key = conv["model"] or DEFAULT_MODEL

        # 聊天室来源的闹铃，优先用聊天室配置的 Aion 模型
        if is_chatroom and effective_origin != "connor":
            from chatroom import load_chatroom_config as _lcc
            _cr_model = _lcc().get("aion_model", "").strip()
            if _cr_model:
                model_key = _cr_model

        # 根据来源构建不同的上下文
        debug_recalled = []
        if effective_origin == "connor" and is_chatroom:
            # Connor 来源 → 用 Connor 的上下文
            from chatroom import build_connor_group_context, build_connor_1v1_context
            room_id = target["room_id"]
            async with get_db() as db:
                db.row_factory = aiosqlite.Row
                cur = await db.execute("SELECT * FROM chatroom_rooms WHERE id=?", (room_id,))
                room = await cur.fetchone()
            if not room:
                return
            room = dict(room)
            room_type = room.get("type", "group")

            if room_type == "connor_1v1":
                messages_ctx, _ = await build_connor_1v1_context(
                    room_id,
                    [],
                    query_text=content,
                    include_image_attachments=False,
                    include_web_cards=is_proactive,
                )
            else:
                messages_ctx, _ = await build_connor_group_context(
                    room_id,
                    [],
                    query_text=content,
                    include_image_attachments=False,
                    include_web_cards=is_proactive,
                )

            now_str = datetime.now().strftime("%Y年%m月%d日  %H:%M:%S")
            if is_proactive:
                trigger_prompt = (
                    f"[主动陪伴触发]\n截至当前 {now_str}，这段时间没有新的对话消息。"
                    f"请结合最新上下文，自然地主动和【{user_name}】继续聊下去。"
                )
            else:
                trigger_prompt = (
                    f"{'[应用使用检查点触发]' if is_app_checkpoint else '[日程闹铃触发]'}\n"
                    f"日程内容：{trigger_at} — {content}\n"
                    f"现在时间已经到了（当前 {now_str}），请提醒【{user_name}】。"
                    f"{heart_rate_block}"
                )
            if checkpoint_phone_attachment:
                trigger_prompt += "\n系统附带了本次检查点刚刚截取的手机屏幕，请结合画面判断。"
            elif is_app_checkpoint:
                trigger_prompt += "\n本次手机屏幕未能在等待时间内取得，请根据应用状态和对话继续判断。"
            messages_ctx.append({"role": "user", "content": trigger_prompt})
            if checkpoint_phone_attachment:
                messages_ctx[-1]["attachments"] = [checkpoint_phone_attachment]
            messages = messages_ctx
        else:
            # Aion 来源 → 沿用原有逻辑
            from context_builder import fetch_merged_timeline, render_merged_timeline
            merged = await fetch_merged_timeline("aion", 20, conv_id=conv_id)
            history = render_merged_timeline(
                merged,
                "aion",
                include_image_attachments=False,
            )

            prefix = []
            if wb.get("ai_persona"):
                prefix.append({"role": "user", "content": f"[系统设定 - {ai_name}人设]\n{wb['ai_persona']}"})
                prefix.append({"role": "assistant", "content": "收到，我会按照设定扮演角色。"})
            if wb.get("user_persona"):
                prefix.append({"role": "user", "content": f"[系统设定 - {user_name}信息]\n{wb['user_persona']}"})
                prefix.append({"role": "assistant", "content": "收到，我会记住你的信息。"})

            now_str = datetime.now().strftime("%Y年%m月%d日  %H:%M:%S")
            if prefix:
                prefix[-1]["content"] += f"\n系统当前的准确时间是 {now_str}"

            abilities = []
            music_ability = build_music_ability_text()
            if music_ability:
                abilities.append(music_ability)
            if is_proactive and is_capability_enabled('web_cards'):
                abilities.append(WEB_CARD_PROMPT)
            abilities.append("[ALARM:YYYY-MM-DDTHH:MM|内容|提醒台词] — 设置闹铃，到时间系统会弹窗循环播放提醒语音并唤醒你提醒用户。提醒台词可选，写一句闹铃响时播放的简短语音（留空则用默认语音）。日期时间用ISO格式。")
            abilities.append(f"[Monitor:YYYY-MM-DDTHH:MM|内容] — 设置定时监督。到时间后系统自动截取摄像头画面发送给你，你可以查看{user_name}的状态。")
            abilities.append("[SCHEDULE_DEL:日程id] — 删除指定日程/闹铃/定时监控。")
            passive_band_ability = build_band_note_ability_text(user_name, passive=True)
            if passive_band_ability:
                abilities.append(passive_band_ability)
            desktop_ability = build_desktop_presence_wakeup_block(user_name)
            if desktop_ability:
                abilities.append(desktop_ability)
            proactive_text = proactive_ability_text(origin)
            if proactive_text:
                abilities.append(proactive_text)
            autonomy_text = await autonomy_prompt_text(origin)
            if autonomy_text:
                abilities.append(autonomy_text)
            ability_block = "[系统能力] 你可以在回复中根据对话氛围，善用以下指令：\n" + "\n".join(f"{i+1}. {a}" for i, a in enumerate(abilities))

            active_schedules = await get_active_schedules()
            schedule_text = build_schedule_prompt(active_schedules)
            from schedule_timeline import build_routine_prompt
            routine_text = await build_routine_prompt(db_factory=get_db)
            if routine_text:
                schedule_text += "\n\n" + routine_text
            ability_block += f"\n\n【当前日程列表】\n{schedule_text}"

            cap_idx = len(prefix) if prefix else 0
            history.insert(cap_idx, {"role": "user", "content": ability_block})
            history.insert(cap_idx + 1, {"role": "assistant", "content": "好的，需要时我会使用这些指令。"})

            if is_proactive:
                trigger_prompt = (
                    f"[主动陪伴触发]\n截至当前 {now_str}，这段时间没有新的对话消息。"
                    f"请结合最新上下文，自然地主动和【{user_name}】继续聊下去。"
                )
            else:
                trigger_prompt = (
                    f"{'[应用使用检查点触发]' if is_app_checkpoint else '[日程闹铃触发]'}\n"
                    f"日程内容：{trigger_at} — {content}\n"
                    f"现在时间已经到了（当前 {now_str}），请提醒【{user_name}】。"
                    f"{heart_rate_block}"
                )
            if checkpoint_phone_attachment:
                trigger_prompt += "\n系统附带了本次检查点刚刚截取的手机屏幕，请结合画面判断。"
            elif is_app_checkpoint:
                trigger_prompt += "\n本次手机屏幕未能在等待时间内取得，请根据应用状态和对话继续判断。"

            recalled, _ = await recall_memories(trigger_prompt[:300])
            debug_recalled = recalled
            mem_inject = []
            if recalled:
                mem_lines = format_recalled_memories_for_prompt(recalled)
                mem_inject = [
                    {"role": "user", "content": f"[相关记忆]\n你脑海中与当前话题相关的记忆：\n{mem_lines}"},
                    {"role": "assistant", "content": "收到，我会自然地参考这些记忆。"},
                ]

            trigger_message = {"role": "user", "content": trigger_prompt}
            if checkpoint_phone_attachment:
                trigger_message["attachments"] = [checkpoint_phone_attachment]
            messages = prefix + mem_inject + history + [trigger_message]

        messages[-1]["content"] += "\n" + PEER_DM_HINT
        from app_supervision_ai import inject_app_supervision_context
        inject_app_supervision_context(messages)

        # 预生成 ai_msg_id（TTS 分段文件命名需要）
        use_realtime_wakeup = is_chatroom and not is_proactive
        ai_msg_id = f"msg_{int(time.time()*1000)}_sa"
        usage_meta = _new_background_meta()
        debug_model_key = model_key
        has_error = False
        error_text = None

        need_vision = bool(checkpoint_phone_attachment)
        # Connor 来源时根据配置的模型调用
        if effective_origin == "connor":
            from chatroom import pick_random_model_from_pool

            _resolve_connor_model, _stream_connor_model, _lcc_cr = _load_connor_stream_runtime()
            _cfg_cr = _lcc_cr()
            _picked = pick_random_model_from_pool("connor", _cfg_cr, available_models=MODELS, require_vision=need_vision)
            _connor_model = _resolve_connor_model(_picked or _cfg_cr.get("connor_model"))
            debug_model_key = _connor_model

            alarm_tts = None
            tts_voice = "" if is_normal_alarm else _tts_voice_for_target(is_chatroom, "connor")
            if tts_voice:
                alarm_tts = TTSStreamer(
                    ai_msg_id,
                    tts_voice,
                    manager,
                    event_data={"sender": "connor"},
                    low_latency_first_chunk=use_realtime_wakeup and resolve_model_transport_mode(_connor_model) == "safe_live",
                )

            async def content_stream():
                async for chunk in _stream_connor_model(messages, _connor_model, usage_meta):
                    if chunk.startswith(CLI_STATUS_PREFIX):
                        continue
                    yield chunk
        else:
            from chatroom import resolve_aion_model_with_pool

            model_key, _ = resolve_aion_model_with_pool(model_key, allow_random=True, require_vision=need_vision)
            debug_model_key = model_key
            usage_meta["_agy_session"] = {
                "key": f"chatroom:{target['room_id']}" if is_chatroom else f"private:{conv_id}",
                "kind": "chat",
                "pending_ai_msg_id": ai_msg_id,
            }
            # Aion 来源用常规 stream_ai
            alarm_tts = None
            tts_voice = "" if is_normal_alarm else _tts_voice_for_target(is_chatroom, "aion")
            if tts_voice:
                alarm_tts = TTSStreamer(
                    ai_msg_id,
                    tts_voice,
                    manager,
                    event_data={"sender": "aion"},
                    low_latency_first_chunk=use_realtime_wakeup and resolve_model_transport_mode(model_key) == "safe_live",
                )

            _temp = SETTINGS.get("temperature")

            async def content_stream():
                async for chunk in stream_ai(messages, model_key, meta=usage_meta, temperature=_temp):
                    if chunk.startswith(CLI_STATUS_PREFIX):
                        continue
                    yield chunk

        web_attachments = []
        allow_web_card = is_capability_enabled('web_cards')

        peer_reply = WakePeerReply()

        def reply_stream():
            return prose_chunks(peer_reply.public_stream(content_stream()), web_attachments, enabled=allow_web_card, model_key=debug_model_key)

        if use_realtime_wakeup:
            transport_outcome = await _consume_background_realtime_stream(
                reply_stream,
                model_key=debug_model_key,
                tts_streamer=alarm_tts,
            )
            if transport_outcome.manual_retry_required:
                return
            stream_result = transport_outcome.result
        else:
            stream_result = await _consume_background_stream(
                reply_stream(),
                WebCommandStreamFilter(),
                alarm_tts,
            )
        await peer_reply.dispatch(sender, f"schedule:{sid}:{sender}", stream_result, usage_meta)
        full_text = stream_result.committed_text
        has_error = stream_result.stop_reason is not None
        error_text = stream_result.diagnostic_error or stream_result.stop_reason
        safety_notice = stream_result.notice

        if not full_text.strip() and not safety_notice:
            return

        # 检测 [MUSIC:xxx] 指令
        full_text, music_cards, music_atts = await extract_background_music(full_text)

        # 处理回复中可能包含的日程指令
        if is_chatroom:
            full_text = await process_schedule_commands(full_text, None, origin=origin, origin_room_id=target["room_id"], after_msg_id=ai_msg_id)
        else:
            full_text = await process_schedule_commands(full_text, conv_id, after_msg_id=ai_msg_id)
        full_text = await _process_background_reply_commands(
            full_text,
            target=target,
            conv_id=conv_id,
            sender=sender,
            ai_msg_id=ai_msg_id,
        )
        if safety_notice:
            full_text = f"{full_text}\n\n[{safety_notice}]".strip()

        music_atts = list(music_atts)
        if not has_error:
            music_atts.extend(web_attachments)
        if not full_text.strip() and not music_atts:
            return
        att_json = json.dumps(music_atts, ensure_ascii=False) if music_atts else "[]"
        reasoning_content = (usage_meta.get("reasoning_content") or "").strip()

        # ── 保存到目标窗口 ──
        sys_content = "" if is_proactive else (
            checkpoint_display or f"应用使用检查点触发：{content}"
            if is_app_checkpoint else f"⏰ 日程闹铃触发：{content}"
        )
        if is_chatroom:
            await self._save_to_chatroom(
                target["room_id"], sender, sys_content, full_text, ai_msg_id, att_json, music_atts,
                reasoning_content, model_key=debug_model_key, expressive_autoplay=not is_normal_alarm,
            )
        else:
            await self._save_to_private(
                conv_id, sys_content, full_text, ai_msg_id, att_json, music_atts,
                reasoning_content, model_key=debug_model_key, expressive_autoplay=not is_normal_alarm,
            )
        await _broadcast_trigger_debug(
            msg_id=ai_msg_id,
            model_key=debug_model_key,
            usage_meta=usage_meta,
            prompt_messages=messages,
            recalled_memories=debug_recalled,
            has_error=has_error,
            error_text=error_text,
        )

        # 刷新 TTS 剩余文本
        if alarm_tts:
            try:
                await alarm_tts.flush()
            except Exception:
                pass

        # 推送音乐卡片（带 autoplay 标记，前端自动播放）
        await broadcast_background_music(
            music_cards, ai_msg_id=ai_msg_id, sender=sender, is_chatroom=is_chatroom
        )

    # ── 触发定时监控 ─────────────────────────────
    async def _fire_monitor(self, item: dict):
        sid = item["id"]
        content = item["content"]
        trigger_at = item["trigger_at"]
        origin = item.get("origin", "aion")
        is_proactive = item.get("type") == PROACTIVE_TYPE
        origin_name = get_schedule_origin_name(origin)
        log.info("firing monitor %s: %s @%s (origin=%s)", sid, content, trigger_at, origin)

        # 标记为已触发
        if is_proactive:
            if not await claim_proactive_timer(sid):
                return
        else:
            async with aiosqlite.connect(DB_PATH) as db:
                changed = await finish_schedule(db, sid, "triggered")
                await db.commit()
            if not changed:
                return
            await manager.broadcast({"type": "schedule_changed"})

        # ── 确定响应目标 ──
        target = self._resolve_target(item)
        is_chatroom = target["type"] == "chatroom"
        sender = "connor" if origin == "connor" else "aion"

        # 尝试截图。手机源必须等待本轮 request_id 对应的新照片。
        from camera import (
            acquire_prompt_monitor_context,
        )
        monitor_context = await acquire_prompt_monitor_context(
            "scheduled_monitor",
            alert_content=content or "主动陪伴",
            alert_extra={"origin": origin, "origin_name": origin_name},
        )
        image_result = monitor_context.image_result
        fname = monitor_context.prompt_attachment.rsplit("/", 1)[-1] if monitor_context.prompt_attachment else None
        no_image_context = image_result.no_image_context

        # 获取最新对话
        wb = load_worldbook()
        user_name = wb.get("user_name", "你")
        ai_name = wb.get("ai_name", "AI")

        async with get_db() as db:
            db.row_factory = aiosqlite.Row
            conv = await last_user_private_conversation(db)
            if not conv:
                return
            conv_id = conv["id"]
            model_key = conv["model"] or DEFAULT_MODEL

        # 聊天室来源的监控，优先用聊天室配置的 Aion 模型
        if is_chatroom and origin != "connor":
            from chatroom import load_chatroom_config as _lcc
            _cr_model = _lcc().get("aion_model", "").strip()
            if _cr_model:
                model_key = _cr_model

        now_str = datetime.now().strftime("%Y年%m月%d日  %H:%M:%S")

        # 当前设备状态与近期使用历史并存，补齐本轮尚未生成摘要的变化。
        activity_summary_text = ""
        user_dynamics_text = ""
        try:
            from activity import get_monitor_activity_for_prompt, get_user_dynamics_for_prompt
            activity_summary_text = get_monitor_activity_for_prompt()
            user_dynamics_text = get_user_dynamics_for_prompt(hours=1)
        except Exception:
            pass
        user_dynamics_block = (
            f"\n以下是{user_name}过去一小时的用户关键动态：\n{user_dynamics_text}\n"
            if user_dynamics_text else ""
        )
        heart_rate_block = ""
        try:
            from health_context import build_heart_rate_prompt_block
            heart_rate_block = await build_heart_rate_prompt_block(user_name)
        except Exception:
            heart_rate_block = ""

        # 触发提示词（两种来源共用）
        if is_proactive:
            trigger_prompt = (
                f"[主动陪伴触发]\n截至当前 {now_str}，这段时间没有新的对话消息。\n"
                f"请结合最新对话和本次实时画面，自然地主动和【{user_name}】继续聊下去。\n"
            )
        else:
            trigger_prompt = (
                f"[定时监控触发]\n"
                f"你之前设置了在 {trigger_at.replace('T', ' ')} 查看【{user_name}】的状态。\n"
                f"监控目的：{content}\n"
            )
        if fname:
            trigger_prompt += f"这是系统在当前时间（{now_str}）自动从摄像头截取的实时画面。\n"
        else:
            trigger_prompt += f"当前时间是{now_str}，摄像头未开启，无法获取画面。\n"
        if no_image_context:
            trigger_prompt += no_image_context + "\n"
        if activity_summary_text:
            trigger_prompt += (
                f"\n以下是{user_name}的设备当前状态与近期使用历史（分别标注）：\n"
                f"{activity_summary_text}\n"
            )
        trigger_prompt += user_dynamics_block
        trigger_prompt += heart_rate_block
        if fname:
            trigger_prompt += f"\n请根据画面内容、设备活动动态、心率摘要和之前的对话上下文，自然地回应。"
        else:
            trigger_prompt += f"\n请根据设备活动动态、心率摘要和之前的对话上下文，自然地回应。"
        trigger_prompt += "\n" + PEER_DM_HINT

        # 根据来源构建不同的上下文
        if origin == "connor" and is_chatroom:
            from chatroom import build_connor_group_context, build_connor_1v1_context
            room_id = target["room_id"]
            async with get_db() as db:
                db.row_factory = aiosqlite.Row
                cur = await db.execute("SELECT * FROM chatroom_rooms WHERE id=?", (room_id,))
                room = await cur.fetchone()
            if not room:
                return
            room = dict(room)
            room_type = room.get("type", "group")

            if room_type == "connor_1v1":
                messages_ctx, _ = await build_connor_1v1_context(
                    room_id,
                    [],
                    query_text=content,
                    include_image_attachments=False,
                    include_web_cards=is_proactive,
                )
            else:
                messages_ctx, _ = await build_connor_group_context(
                    room_id,
                    [],
                    query_text=content,
                    include_image_attachments=False,
                    include_web_cards=is_proactive,
                )

            trigger_msg = {"role": "user", "content": trigger_prompt}
            if fname:
                trigger_msg["attachments"] = [monitor_context.prompt_attachment]
            messages_ctx.append(trigger_msg)
            messages = messages_ctx
        else:
            # Aion 来源 → 沿用原有逻辑
            from context_builder import fetch_merged_timeline, render_merged_timeline
            merged = await fetch_merged_timeline("aion", 20, conv_id=conv_id)
            history = render_merged_timeline(
                merged,
                "aion",
                include_image_attachments=False,
            )

            prefix = []
            if wb.get("ai_persona"):
                prefix.append({"role": "user", "content": f"[系统设定 - {ai_name}人设]\n{wb['ai_persona']}"})
                prefix.append({"role": "assistant", "content": "收到，我会按照设定扮演角色。"})
            if wb.get("user_persona"):
                prefix.append({"role": "user", "content": f"[系统设定 - {user_name}信息]\n{wb['user_persona']}"})
                prefix.append({"role": "assistant", "content": "收到，我会记住你的信息。"})

            if prefix:
                prefix[-1]["content"] += f"\n系统当前的准确时间是 {now_str}"

            abilities = []
            music_ability = build_music_ability_text()
            if music_ability:
                abilities.append(music_ability)
            if is_proactive and is_capability_enabled('web_cards'):
                abilities.append(WEB_CARD_PROMPT)
            abilities.append("[ALARM:YYYY-MM-DDTHH:MM|内容|提醒台词] — 设置闹铃，到时间系统会弹窗循环播放提醒语音并唤醒你提醒用户。提醒台词可选，写一句闹铃响时播放的简短语音（留空则用默认语音）。日期时间用ISO格式。")
            abilities.append(f"[Monitor:YYYY-MM-DDTHH:MM|内容] — 设置定时监督。到时间后系统自动截取摄像头画面发送给你，你可以查看{user_name}的状态。")
            abilities.append("[SCHEDULE_DEL:日程id] — 删除指定日程/闹铃/定时监控。")
            passive_band_ability = build_band_note_ability_text(user_name, passive=True)
            if passive_band_ability:
                abilities.append(passive_band_ability)
            desktop_ability = build_desktop_presence_wakeup_block(user_name)
            if desktop_ability:
                abilities.append(desktop_ability)
            proactive_text = proactive_ability_text(origin)
            if proactive_text:
                abilities.append(proactive_text)
            autonomy_text = await autonomy_prompt_text(origin)
            if autonomy_text:
                abilities.append(autonomy_text)
            ability_block = "[系统能力] 你可以在回复中根据对话氛围，善用以下指令：\n" + "\n".join(f"{i+1}. {a}" for i, a in enumerate(abilities))

            active_schedules = await get_active_schedules()
            schedule_text = build_schedule_prompt(active_schedules)
            from schedule_timeline import build_routine_prompt
            routine_text = await build_routine_prompt(db_factory=get_db)
            if routine_text:
                schedule_text += "\n\n" + routine_text
            ability_block += f"\n\n【当前日程列表】\n{schedule_text}"

            cap_idx = len(prefix) if prefix else 0
            history.insert(cap_idx, {"role": "user", "content": ability_block})
            history.insert(cap_idx + 1, {"role": "assistant", "content": "好的，需要时我会使用这些指令。"})

            trigger_msg = {"role": "user", "content": trigger_prompt}
            if fname:
                trigger_msg["attachments"] = [monitor_context.prompt_attachment]
            messages = prefix + history + [trigger_msg]

        from app_supervision_ai import inject_app_supervision_context
        inject_app_supervision_context(messages)

        # 预生成 ai_msg_id（TTS 分段文件命名需要）
        use_realtime_wakeup = is_chatroom and not is_proactive
        ai_msg_id = f"msg_{int(time.time()*1000)}_sm"
        usage_meta = _new_background_meta()
        debug_model_key = model_key
        has_error = False
        error_text = None

        need_vision = bool(fname)
        # Connor 来源时根据配置的模型调用
        if origin == "connor":
            from chatroom import pick_random_model_from_pool

            _resolve_connor_model, _stream_connor_model, _lcc_cr = _load_connor_stream_runtime()
            _cfg_cr = _lcc_cr()
            _picked = pick_random_model_from_pool("connor", _cfg_cr, available_models=MODELS, require_vision=need_vision)
            _connor_model = _resolve_connor_model(_picked or _cfg_cr.get("connor_model"))
            debug_model_key = _connor_model

            monitor_tts = None
            tts_voice = _tts_voice_for_target(is_chatroom, "connor")
            if tts_voice:
                monitor_tts = TTSStreamer(
                    ai_msg_id,
                    tts_voice,
                    manager,
                    event_data={"sender": "connor"},
                    low_latency_first_chunk=use_realtime_wakeup and resolve_model_transport_mode(_connor_model) == "safe_live",
                )

            async def content_stream():
                async for chunk in _stream_connor_model(messages, _connor_model, usage_meta):
                    if chunk.startswith(CLI_STATUS_PREFIX):
                        continue
                    yield chunk
        else:
            from chatroom import resolve_aion_model_with_pool

            model_key, _ = resolve_aion_model_with_pool(model_key, allow_random=True, require_vision=need_vision)
            debug_model_key = model_key
            usage_meta["_agy_session"] = {
                "key": f"chatroom:{target['room_id']}" if is_chatroom else f"private:{conv_id}",
                "kind": "chat",
                "pending_ai_msg_id": ai_msg_id,
            }
            monitor_tts = None
            tts_voice = _tts_voice_for_target(is_chatroom, "aion")
            if tts_voice:
                monitor_tts = TTSStreamer(
                    ai_msg_id,
                    tts_voice,
                    manager,
                    event_data={"sender": "aion"},
                    low_latency_first_chunk=use_realtime_wakeup and resolve_model_transport_mode(model_key) == "safe_live",
                )

            _temp = SETTINGS.get("temperature")

            async def content_stream():
                async for chunk in stream_ai(messages, model_key, meta=usage_meta, temperature=_temp):
                    if chunk.startswith(CLI_STATUS_PREFIX):
                        continue
                    yield chunk

        web_attachments = []
        allow_web_card = is_capability_enabled('web_cards')

        peer_reply = WakePeerReply()

        def reply_stream():
            return prose_chunks(peer_reply.public_stream(content_stream()), web_attachments, enabled=allow_web_card, model_key=debug_model_key)

        if use_realtime_wakeup:
            transport_outcome = await _consume_background_realtime_stream(
                reply_stream,
                model_key=debug_model_key,
                tts_streamer=monitor_tts,
            )
            if transport_outcome.manual_retry_required:
                return
            stream_result = transport_outcome.result
        else:
            stream_result = await _consume_background_stream(
                reply_stream(),
                WebCommandStreamFilter(),
                monitor_tts,
            )
        await peer_reply.dispatch(sender, f"schedule:{sid}:{sender}", stream_result, usage_meta)
        full_text = stream_result.committed_text
        has_error = stream_result.stop_reason is not None
        error_text = stream_result.diagnostic_error or stream_result.stop_reason
        safety_notice = stream_result.notice

        if not full_text.strip() and not safety_notice:
            return

        # 检测 [MUSIC:xxx] 指令
        full_text, music_cards, music_atts = await extract_background_music(full_text)

        # 处理回复中可能包含的日程指令
        if is_chatroom:
            full_text = await process_schedule_commands(full_text, None, origin=origin, origin_room_id=target["room_id"], after_msg_id=ai_msg_id)
        else:
            full_text = await process_schedule_commands(full_text, conv_id, after_msg_id=ai_msg_id)
        full_text = await _process_background_reply_commands(
            full_text,
            target=target,
            conv_id=conv_id,
            sender=sender,
            ai_msg_id=ai_msg_id,
        )
        if safety_notice:
            full_text = f"{full_text}\n\n[{safety_notice}]".strip()

        music_atts = list(music_atts)
        if not has_error:
            music_atts.extend(web_attachments)
        if not full_text.strip() and not music_atts:
            return
        att_json = json.dumps(music_atts, ensure_ascii=False) if music_atts else "[]"
        reasoning_content = (usage_meta.get("reasoning_content") or "").strip()
        snapshot_attachment = monitor_context.snapshot_attachment
        system_atts = [snapshot_attachment] if snapshot_attachment else []

        # ── 保存到目标窗口 ──
        if is_proactive:
            sys_content = proactive_monitor_card_title(origin_name, snapshot_attachment)
        elif origin == "connor":
            from chatroom import load_chatroom_config
            _cname = load_chatroom_config().get("connor_name", "AI")
            sys_content = f"{_cname}查看了监控"
        else:
            sys_content = f"{ai_name}查看了监控"
        if is_chatroom:
            await self._save_to_chatroom(
                target["room_id"],
                sender,
                sys_content,
                full_text,
                ai_msg_id,
                att_json,
                music_atts,
                reasoning_content,
                system_atts=system_atts,
                model_key=debug_model_key,
            )
        else:
            await self._save_to_private(
                conv_id,
                sys_content,
                full_text,
                ai_msg_id,
                att_json,
                music_atts,
                reasoning_content,
                system_atts=system_atts,
                model_key=debug_model_key,
            )
        await _broadcast_trigger_debug(
            msg_id=ai_msg_id,
            model_key=debug_model_key,
            usage_meta=usage_meta,
            prompt_messages=messages,
            recalled_memories=[],
            has_error=has_error,
            error_text=error_text,
        )

        # 刷新 TTS 剩余文本
        if monitor_tts:
            try:
                await monitor_tts.flush()
            except Exception:
                pass

        # 推送音乐卡片（带 autoplay 标记）
        await broadcast_background_music(
            music_cards, ai_msg_id=ai_msg_id, sender=sender, is_chatroom=is_chatroom
        )


# ── 指令解析（在 AI 回复完成后调用） ──────────────
async def process_schedule_commands(full_text: str, conv_id: str = None, origin: str = "aion", origin_room_id: str = "", after_msg_id: str = None, notify=None) -> str:
    """
    检测并处理 AI 回复中的日程指令，返回 strip 后的文本。
    即使 AI 格式有误也不抛异常，静默跳过。
    origin: 'aion' 或 'connor'，标记创建者
    origin_room_id: 群聊/Connor私聊的 room_id（空=Aion私聊创建）
    after_msg_id: 由某条 AI 回复里的指令产生时，前端应把系统提示显示在该回复下方
    """
    text = full_text
    actor_name = get_schedule_origin_name(origin)

    async def emit(message):
        if notify:
            await notify(message)
        elif conv_id:
            await _sys_msg(conv_id, message, after_msg_id=after_msg_id)
        elif origin_room_id:
            await _chatroom_sys_msg(origin_room_id, message, after_msg_id=after_msg_id)

    async def created_notice(result, label, dt, content):
        result = result or {"created": True}
        verb = "设定了" if result.get("created") else "更新了" if result.get("updated") else "沿用了已有"
        await emit(f"【{actor_name}】{verb}{label}：{dt.replace('T', ' ')}，内容：{content}")

    # Apply cancellations before creation so replacements are not deduplicated into a deleted id.
    for match in SCHEDULE_DEL_CMD.finditer(full_text):
        try:
            sid = match.group(1).strip()
            if sid:
                info = await _get_schedule_info(sid)
                changed = await _del_schedule(sid)
                if info and changed:
                    type_labels = {"alarm": "闹铃", "reminder": "日程", "monitor": "定时监控"}
                    label = type_labels.get(info["type"], "日程")
                    await emit(f"【{actor_name}】取消了 {info['trigger_at'].replace('T', ' ')} 的{label}：{info['content']}")
        except Exception as e:
            log.error("SCHEDULE_DEL processing error: %s", e)
    text = SCHEDULE_DEL_CMD.sub("", text)

    # [ALARM:datetime|content|optional_voice_text]
    for match in ALARM_CMD.finditer(full_text):
        try:
            raw_dt, content = match.group(1), match.group(2)
            content, options = _split_schedule_content(content, allow_voice_text=True)
            voice_text = (options.pop("voice_text", "") or "").strip()
            voice_speaker = "connor" if origin == "connor" else "aion"
            dt = _parse_dt(raw_dt)
            log.info("ALARM detected: raw_dt=%s parsed=%s content=%s voice_text=%s", raw_dt, dt, content, bool(voice_text))
            if dt and content.strip() and not _is_schedule_time_stale(dt):
                result = await _add_schedule(
                    "alarm",
                    dt,
                    content.strip(),
                    origin,
                    origin_room_id,
                    voice_speaker=voice_speaker,
                    voice_text=voice_text,
                    voice_audio_url=DEFAULT_ALARM_AUDIO_URL,
                    **options,
                )
                if voice_text and result and result.get("id"):
                    spawn_alarm_voice_synthesis(result["id"], voice_speaker, voice_text)
                await created_notice(result, "闹铃", dt, content)
            elif dt and content.strip():
                log.warning("ALARM skipped because trigger time is stale: raw_dt=%s parsed=%s content=%s", raw_dt, dt, content)
            else:
                log.warning("ALARM skipped: dt=%s content=%s", dt, content)
        except Exception as e:
            log.error("ALARM processing error: %s", e)
    text = ALARM_CMD.sub("", text)

    # [REMINDER:date|content]
    for match in REMINDER_CMD.finditer(full_text):
        try:
            raw_dt, content = match.group(1), match.group(2)
            content, options = _split_schedule_content(content)
            dt = _parse_dt(raw_dt)
            log.info("REMINDER detected: raw_dt=%s parsed=%s content=%s", raw_dt, dt, content)
            if dt and content.strip() and not _is_schedule_time_stale(dt):
                result = await _add_schedule("reminder", dt, content.strip(), origin, origin_room_id, **options)
                await created_notice(result, "日程", dt, content)
            elif dt and content.strip():
                log.warning("REMINDER skipped because trigger time is stale: raw_dt=%s parsed=%s content=%s", raw_dt, dt, content)
            else:
                log.warning("REMINDER skipped: dt=%s content=%s", dt, content)
        except Exception as e:
            log.error("REMINDER processing error: %s", e)
    text = REMINDER_CMD.sub("", text)

    # [Monitor:datetime|content]
    for match in MONITOR_CMD.finditer(full_text):
        try:
            raw_dt, content = match.group(1), match.group(2)
            content, options = _split_schedule_content(content)
            dt = _parse_dt(raw_dt)
            log.info("MONITOR detected: raw_dt=%s parsed=%s content=%s", raw_dt, dt, content)
            if dt and content.strip() and not _is_schedule_time_stale(dt):
                result = await _add_schedule("monitor", dt, content.strip(), origin, origin_room_id, **options)
                await created_notice(result, "监督", dt, content)
            elif dt and content.strip():
                log.warning("MONITOR skipped because trigger time is stale: raw_dt=%s parsed=%s content=%s", raw_dt, dt, content)
            else:
                log.warning("MONITOR skipped: dt=%s content=%s", dt, content)
        except Exception as e:
            log.error("MONITOR processing error: %s", e)
    text = MONITOR_CMD.sub("", text)

    # [SCHEDULE_LIST] → 不需要实际操作，仅 strip
    text = SCHEDULE_LIST_CMD.sub("", text)

    return text.strip()


async def _sys_msg(conv_id: str, content: str, after_msg_id: str = None):
    """插入一条系统消息并广播"""
    now = time.time()
    msg_id = f"msg_{int(now*1000)}_ss"
    order_atts = [{"type": "system_notice_order", "after_msg_id": after_msg_id}] if after_msg_id else []
    att_json = json.dumps(order_atts, ensure_ascii=False) if order_atts else "[]"
    async with get_db() as db:
        await db.execute(
            "INSERT INTO messages (id, conv_id, role, content, created_at, attachments) VALUES (?,?,?,?,?,?)",
            (msg_id, conv_id, "system", content, now, att_json),
        )
        await db.commit()
    msg = {"id": msg_id, "conv_id": conv_id, "role": "system",
           "content": content, "created_at": now, "attachments": order_atts}
    await manager.broadcast({"type": "msg_created", "data": msg})


async def _chatroom_sys_msg(room_id: str, content: str, after_msg_id: str = None):
    """Insert a chatroom system notice and broadcast it immediately."""
    now = time.time()
    msg_id = f"cm_{time.time_ns()}_sys"
    order_atts = [{"type": "system_model_context"}]
    if after_msg_id:
        order_atts.append({"type": "system_notice_order", "after_msg_id": after_msg_id})
    att_json = json.dumps(order_atts, ensure_ascii=False) if order_atts else "[]"
    async with get_db() as db:
        await db.execute(
            "INSERT INTO chatroom_messages (id, room_id, sender, content, created_at, attachments) VALUES (?,?,?,?,?,?)",
            (msg_id, room_id, "system", content, now, att_json),
        )
        await db.commit()
    msg = {"id": msg_id, "room_id": room_id, "sender": "system",
           "content": content, "created_at": now, "attachments": order_atts}
    await manager.broadcast({"type": "chatroom_msg_created", "data": msg})


async def _process_background_wechat_commands(
    full_text: str,
    *,
    target: dict,
    conv_id: str | None,
    sender: str,
    ai_msg_id: str,
) -> str:
    """Run outbound WeChat commands for alarm/monitor generated replies."""
    if (target or {}).get("type") == "chatroom":
        room_id = (target or {}).get("room_id") or ""
        if not room_id:
            return full_text

        async def _save_chatroom_system(system_text: str):
            await _chatroom_sys_msg(room_id, system_text, after_msg_id=ai_msg_id)

        cleaned, _ = await process_wechat_outbound_commands(
            full_text,
            source_type="chatroom",
            source_id=room_id,
            sender=sender,
            source_msg_id=ai_msg_id,
            save_system_message=_save_chatroom_system,
            send_wechat_message=dispatch_wechat_message,
            record_route=record_wechat_route,
        )
        return cleaned

    if not conv_id:
        return full_text

    async def _save_private_system(system_text: str):
        await _sys_msg(conv_id, system_text, after_msg_id=ai_msg_id)

    cleaned, _ = await process_wechat_outbound_commands(
        full_text,
        source_type="aion_private",
        source_id=conv_id,
        sender=sender,
        source_msg_id=ai_msg_id,
        save_system_message=_save_private_system,
        send_wechat_message=dispatch_wechat_message,
        record_route=record_wechat_route,
    )
    return cleaned


async def _process_background_reply_commands(
    full_text: str,
    *,
    target: dict,
    conv_id: str | None,
    sender: str,
    ai_msg_id: str,
) -> str:
    """Run lightweight shared post-processing for background AI replies."""
    from capabilities import is_capability_enabled
    from context_builder import extract_image_command
    from generation_control import spawn_generation_task
    from routes.chat import _desktop_presence_sys_msg, _hug_pillow_sys_msg, _process_home_commands
    from svakom_ai import process_commands as process_svakom_commands

    # Always extract, including disabled/revoked replies. Never grant fresh permission here.
    target_type = "chatroom" if (target or {}).get("type") == "chatroom" else "private"
    source_id = (target or {}).get("room_id") if target_type == "chatroom" else conv_id
    scope = {"room_id": source_id} if target_type == "chatroom" else {"conv_id": conv_id}
    full_text, image_prompt, is_selfie = extract_image_command(strip_drawings(full_text))
    cleaned = await process_svakom_commands(full_text, ai_msg_id, **scope)
    cleaned = await _process_home_commands(cleaned)
    cleaned = await _process_background_wechat_commands(
        cleaned,
        target=target,
        conv_id=conv_id,
        sender=sender,
        ai_msg_id=ai_msg_id,
    )
    cleaned = await process_pat_commands(
        cleaned, source_type=target_type, source_id=source_id or "",
        sender=sender, source_msg_id=ai_msg_id,
    )
    cleaned = await process_rps_commands(
        cleaned, source_type=target_type, source_id=source_id or "",
        sender=sender, source_msg_id=ai_msg_id,
    )
    cleaned = await process_game_invites(
        cleaned, source_type=target_type, source_id=source_id or "",
        sender=sender, source_msg_id=ai_msg_id,
    )
    if target_type == "chatroom":
        save_desktop_system_message = lambda text: _chatroom_sys_msg(
            source_id or "", text, after_msg_id=ai_msg_id
        )
    else:
        save_desktop_system_message = lambda text: _desktop_presence_sys_msg(
            conv_id or "", text, after_msg_id=ai_msg_id
        )
    cleaned = await process_ambience_commands(
        cleaned, sender=sender, save_system_message=save_desktop_system_message
    )
    cleaned = await process_desktop_commands(
        cleaned, sender=sender, save_system_message=save_desktop_system_message
    )
    cleaned = await process_compositions(
        cleaned, source_type=target_type, source_id=source_id or "",
        sender=sender, source_msg_id=ai_msg_id,
    )
    cleaned = await process_band_vibration(
        cleaned,
        source_type=f"background_{target_type}",
        source_id=source_id or "",
        source_msg_id=ai_msg_id,
        sender=sender,
    )
    if target_type == "chatroom":
        save_hug_system_message = lambda text: _chatroom_sys_msg(
            source_id or "", text, after_msg_id=ai_msg_id
        )
    else:
        save_hug_system_message = lambda text: _hug_pillow_sys_msg(
            conv_id or "", text, after_msg_id=ai_msg_id
        )
    cleaned = await process_hug_pillow_commands(
        cleaned,
        source_type=f"background_{target_type}",
        source_id=source_id or "",
        source_msg_id=ai_msg_id,
        sender=sender,
        save_system_message=save_hug_system_message,
    )
    cleaned = await process_schedule_commands(
        cleaned,
        conv_id if target_type == "private" else None,
        origin="connor" if sender == "connor" else "aion",
        origin_room_id=(source_id or "") if target_type == "chatroom" else "",
        after_msg_id=ai_msg_id,
    )
    from app_supervision_ai import (
        queue_app_supervision_reply_command,
        broadcast_app_supervision_command,
    )
    cleaned, supervision_command = await queue_app_supervision_reply_command(
        cleaned,
        source_message_id=ai_msg_id,
        role_id="connor" if sender == "connor" else "aion",
        source_kind=f"background_{target_type}",
        source_ref=source_id or "",
    )
    await broadcast_app_supervision_command(supervision_command)
    from widget_control import process_widget_control_commands
    cleaned = await process_widget_control_commands(
        cleaned, "connor" if sender == "connor" else "aion"
    )
    from message_reactions import strip_reaction_commands
    cleaned = strip_reaction_commands(cleaned)
    if image_prompt and source_id and is_capability_enabled("image_gen"):
        if target_type == "chatroom":
            from routes.chatroom import _chatroom_image_gen
            spawn_generation_task(_chatroom_image_gen(source_id, sender, image_prompt, is_selfie))
        else:
            from routes.chat import _do_image_gen
            spawn_generation_task(_do_image_gen(source_id, ai_msg_id, image_prompt, is_selfie))
    return cleaned


async def _get_schedule_info(sid: str) -> dict | None:
    """查询日程详情（用于删除时生成系统消息）"""
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT type, trigger_at, content FROM schedules WHERE id=?", (sid,))
        row = await cur.fetchone()
        return dict(row) if row else None


def _split_schedule_content(payload, *, allow_voice_text: bool = False):
    parts = re.split(r"[|｜]", payload)
    options = {}
    while len(parts) > 1:
        key, separator, value = parts[-1].strip().partition("=")
        if not separator or key not in {"id", "event_key", "event_at", "voice"}:
            break
        if key == "id":
            options["item_id"] = value.strip()
        elif key == "voice":
            options["voice_text"] = value.strip()
        else:
            options[key] = value.strip()
        parts.pop()
    if allow_voice_text and len(parts) >= 2:
        content = parts[0].strip()
        if "voice_text" not in options:
            options["voice_text"] = "|".join(parts[1:]).strip()
        return content, options
    return "|".join(parts).strip(), options


async def _add_schedule(stype: str, trigger_at: str, content: str, origin: str = "aion", origin_room_id: str = "", **options):
    from calendar_store import write_schedule
    async with get_db() as db:
        result = await write_schedule(db, stype, trigger_at, content, origin, origin_room_id, **options)
        await db.commit()
    await manager.broadcast({"type": "schedule_changed"})
    return result


async def _del_schedule(sid: str):
    async with get_db() as db:
        changed = await finish_schedule(db, sid, "cancelled")
        await db.commit()
    if changed:
        await manager.broadcast({"type": "schedule_changed"})
    return changed


# ── 获取活跃日程（供 prompt 注入） ────────────────
async def get_active_schedules() -> list[dict]:
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT id, type, trigger_at, content, origin, origin_room_id FROM schedules "
            "WHERE status='active' AND type!=? ORDER BY trigger_at",
            (PROACTIVE_TYPE,),
        )
        return [dict(r) for r in await cur.fetchall()]


def build_schedule_prompt(schedules: list[dict]) -> str:
    """构建注入 prompt 的日程列表文本"""
    if not schedules:
        return "暂无日程"
    type_map = {"alarm": ("🔔", "闹铃"), "reminder": ("📋", "日程"), "monitor": ("👁", "监督")}
    lines = []
    for s in schedules:
        icon, label = type_map.get(s["type"], ("📋", "日程"))
        origin_name = get_schedule_origin_name(s.get("origin"))
        lines.append(f"- {icon} 【{origin_name}】设定了{label} #{s['id']}: {s['trigger_at'].replace('T', ' ')} — {s['content']}")
    return "\n".join(lines)


# ── 单例 ──────────────────────────────────────────
schedule_mgr = ScheduleManager()
