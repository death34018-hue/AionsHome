"""
共享上下文构建模块：为 Aion / Connor 构建完整的系统能力、记忆、时间感知注入。
被 routes/chat.py（私聊）和 chatroom.py（群聊）共同使用。
"""

from reply_timing import timed
import json, re, time, asyncio
from datetime import date, datetime

import aiosqlite

from config import load_worldbook
from database import get_db, timeline_created_at_sql
from taobao_context import trip_card, load_trip_products, render_trip_context
from autonomy_cards import activity_card, render_activity_card_context
from schedule import get_active_schedules, build_schedule_prompt
from schedule_timeline import build_routine_prompt
from luckin import LUCKIN_CMD_PATTERN
from song_gen import SONG_CMD_PATTERN
from compositions import COMPOSE_CMD_PATTERN
from chat_web_cards import strip_drawings
from wechat_bridge import WECHAT_MESSAGE_PATTERN
from web_search import WEB_EXTRACT_CMD_PATTERN, WEB_SEARCH_CMD_PATTERN
from capabilities import (
    build_capability_prompt_items,
    build_cli_file_storage_text,
    format_ability_block,
    is_capability_enabled,
)
from app_supervision_ai import APP_COMMAND_PATTERN
from capabilities import PAT_COMMAND_PATTERN, pat_history_command
from rps import RPS_COMMAND_PATTERN
from activity import get_device_context_for_prompt
from memory import (
    instant_digest, recall_memories, build_surfacing_memories,
    fetch_source_details, format_recalled_memories_for_prompt, chat_source_label,
)

# ── 工具指令正则（供调用方做后处理用，集中定义） ──
from game_invites import GAME_COMMAND_PATTERN
from chat_ambience import AMBIENCE_COMMAND_PATTERN
from desktop_presence import DESKTOP_PRESENCE_CMD_PATTERN
from agy_handoff import AGY_HANDOFF_CMD_PATTERN, strip_handoff_commands
from message_reactions import (
    NO_REPLY_CMD_PATTERN,
    REACTION_CMD_PATTERN,
    attach_reactions_to_timeline,
    format_reaction_context_note,
)
MUSIC_CMD_PATTERN = re.compile(r'\[MUSIC:([^\]]+)\]')
MOMENT_CMD_PATTERN = re.compile(r'\[MOMENT:(.+?)(?:\|(true|false))?\]')
MEMORY_CMD_PATTERN = re.compile(
    r'\[\s*M[\u200b\u200c\u200d\ufeff]*E[\u200b\u200c\u200d\ufeff]*M[\u200b\u200c\u200d\ufeff]*O[\u200b\u200c\u200d\ufeff]*R[\u200b\u200c\u200d\ufeff]*Y\s*[：:]\s*([^\]]+)\]',
    re.IGNORECASE,
)
WISH_CMD_PATTERN = re.compile(r'\[\s*许愿\s*[：:]\s*([^\]]+)\]')
ACTIVITY_CHECK_PATTERN = re.compile(r'\[查看动态:(\d+)\]')
SELFIE_CMD_PATTERN = re.compile(r'\[SELFIE:\s*([^\]]+)\]')
DRAW_CMD_PATTERN = re.compile(r'\[DRAW:\s*([^\]]+)\]')
POI_SEARCH_PATTERN = re.compile(r'\[POI_SEARCH:([^\]]+)\]')
TOY_CMD_PATTERN = re.compile(r'\[TOY:(\d|STOP)\]')
from svakom_ai import DISPLAY_PATTERN as SVAKOM_CMD_PATTERN
from ankni_ai import DISPLAY_PATTERN as ANKNI_CMD_PATTERN
PET_CMD_PATTERN = re.compile(r'\[PET:([a-z_\-]+)\]', re.IGNORECASE)
HOME_CMD_PATTERN = re.compile(r'\[HOME:([^\]]+)\]', re.IGNORECASE)
BAND_VIBRATE_CMD_PATTERN = re.compile(r'\[BAND_VIBRATE:(single|call)\]', re.IGNORECASE)
BAND_NOTE_CMD_PATTERN = re.compile(
    r'\[BAND_NOTE_(?:SINGLE|CALL)\s*[：:]\s*[^\]]*\]',
    re.IGNORECASE,
)
TRANSFER_CMD_PATTERN = re.compile(r'\[转账[：:]\s*(-?\d+(?:\.\d+)?)\s*元\]')
PRIVATE_WHISPER_CMD_PATTERN = re.compile(r'\[悄悄话[：:]\s*([^\]]+)\]')
VIDEO_CALL_CMD = '[视频电话]'
META_TAG_PATTERN = re.compile(r'\s*<meta\b[^>]*>.*?</meta\s*>', re.DOTALL | re.IGNORECASE)
MEMORY_SEARCH_CMD_PATTERN = re.compile(
    r'[\[［【]\s*MEMORY_SEARCH\s*[：:]\s*[^\]］】]*[\]］】]', re.IGNORECASE
)
KITCHEN_MENU_CMD_PATTERN = re.compile(r'\[KITCHEN_MENU\].*?(?:\[/KITCHEN_MENU\]|$)', re.I | re.S)
KITCHEN_CMD_PATTERN = re.compile(r'\[KITCHEN(?:_CARD)?\s*[:：][^\]]*\]', re.I)

# 所有需要从 AI 回复中剥离的工具指令正则列表（TTS、保存时统一清理）
_ALL_CMD_PATTERNS = [
    MUSIC_CMD_PATTERN, MOMENT_CMD_PATTERN, MEMORY_CMD_PATTERN, WISH_CMD_PATTERN,
    ACTIVITY_CHECK_PATTERN, SELFIE_CMD_PATTERN, DRAW_CMD_PATTERN, SONG_CMD_PATTERN, COMPOSE_CMD_PATTERN,
    POI_SEARCH_PATTERN, TOY_CMD_PATTERN, SVAKOM_CMD_PATTERN, ANKNI_CMD_PATTERN, PET_CMD_PATTERN,
    HOME_CMD_PATTERN, BAND_VIBRATE_CMD_PATTERN, BAND_NOTE_CMD_PATTERN,
    LUCKIN_CMD_PATTERN, TRANSFER_CMD_PATTERN, PRIVATE_WHISPER_CMD_PATTERN,
    WECHAT_MESSAGE_PATTERN, WEB_SEARCH_CMD_PATTERN, WEB_EXTRACT_CMD_PATTERN,
    APP_COMMAND_PATTERN, MEMORY_SEARCH_CMD_PATTERN, PAT_COMMAND_PATTERN, RPS_COMMAND_PATTERN, GAME_COMMAND_PATTERN,
    AMBIENCE_COMMAND_PATTERN,
    DESKTOP_PRESENCE_CMD_PATTERN,
    AGY_HANDOFF_CMD_PATTERN,
    REACTION_CMD_PATTERN, NO_REPLY_CMD_PATTERN,
    KITCHEN_MENU_CMD_PATTERN, KITCHEN_CMD_PATTERN,
]

def extract_image_command(text: str) -> tuple[str, str, bool]:
    selfie = SELFIE_CMD_PATTERN.search(text)
    match = selfie or DRAW_CMD_PATTERN.search(text)
    if not match:
        return text, "", False
    visible = DRAW_CMD_PATTERN.sub("", SELFIE_CMD_PATTERN.sub("", text)).strip()
    return visible, match.group(1).strip(), bool(selfie)


def strip_tool_commands(text: str) -> str:
    """从文本中移除所有工具指令标记，返回干净文本（用于 TTS 和保存）"""
    if "[伙伴私聊" in text:
        from peer_dm import extract_peer_dm
        text, _ = extract_peer_dm(text)
    text = strip_drawings(text)
    text = strip_handoff_commands(text)
    for pat in _ALL_CMD_PATTERNS:
        text = pat.sub("", text)
    if VIDEO_CALL_CMD in text:
        text = text.replace(VIDEO_CALL_CMD, "")
    text = META_TAG_PATTERN.sub("", text)
    return text.strip()


def format_message_time(created_at) -> str:
    """把消息时间戳格式化为给模型看的精确本地时间。"""
    dt = datetime.fromtimestamp(float(created_at))
    return f"{dt.year}年{dt.month}月{dt.day}日 {dt.strftime('%H:%M:%S')}"


def append_message_meta(content: str, created_at, label: str = "") -> str:
    """清理旧 meta 后，为单条上下文消息追加发送时间 meta。"""
    text = META_TAG_PATTERN.sub("", content or "").strip()
    if created_at:
        suffix = f" [{label}]" if label else ""
        text += f"\n<meta>发送时间：{format_message_time(created_at)}{suffix}</meta>"
    return text


def _timeline_display_names() -> tuple[str, str, str]:
    wb = load_worldbook()
    user_name = wb.get("user_name") or "用户"
    ai_name = wb.get("ai_name") or "AI"
    connor_name = "AI"
    try:
        from chatroom import load_chatroom_config
        connor_name = load_chatroom_config().get("connor_name") or "AI"
    except Exception:
        pass
    return user_name, ai_name, connor_name


def _format_month_day(date_str: str) -> str:
    text = str(date_str or "").strip()
    if not text:
        return ""
    try:
        d = date.fromisoformat(text[:10])
        return f"{d.month}月{d.day}日"
    except ValueError:
        return text


@timed("health_context")
async def build_health_summary() -> str:
    """当健康数据分享开关打开时，构建简短的身体数据摘要。"""
    if not is_capability_enabled("health_context"):
        return ""
    try:
        from health_context import category_label, classify_heart_rate, get_heart_config
        from routes.health import build_mi_band_summary

        async with get_db() as db:
            db.row_factory = aiosqlite.Row
            mi_band = await build_mi_band_summary(db)
            heart_cfg = await get_heart_config(db)
            cur = await db.execute(
                "SELECT date, weight_kg, note FROM health_weight_entries ORDER BY date DESC LIMIT 1"
            )
            weight_row = await cur.fetchone()
            cur = await db.execute(
                "SELECT start_date, end_date FROM health_period_entries ORDER BY start_date DESC LIMIT 1"
            )
            period_row = await cur.fetchone()

        parts = []
        hr = mi_band.get("latestHeartRate")
        measured_at = mi_band.get("latestHeartRateAt")
        if hr:
            try:
                age_seconds = time.time() - float(measured_at or 0)
                stale_minutes = int((heart_cfg or {}).get("stale_minutes") or 30)
                if measured_at and age_seconds <= stale_minutes * 60:
                    cat = category_label(classify_heart_rate(int(hr), heart_cfg))
                    parts.append(f"心率:{hr}({cat})")
                else:
                    parts.append(f"心率:{hr}(手环数据过期，可能未佩戴或没电，可以提醒她带好，以便监测健康数据。)")
            except Exception:
                parts.append(f"心率:{hr}")

        parts.append(
            f"今日步数:{int(mi_band.get('todaySteps') or 0)} | "
            f"活动:{int(mi_band.get('activityMinutes') or 0)}分钟"
        )
        parts.append(
            f"最近30分钟：活动{int(mi_band.get('recent30ActivityMinutes') or 0)}分钟，"
            f"{int(mi_band.get('recent30Steps') or 0)}步"
        )
        parts.append(
            f"最近60分钟：活动{int(mi_band.get('recent60ActivityMinutes') or 0)}分钟，"
            f"{int(mi_band.get('recent60Steps') or 0)}步"
        )

        sleep = mi_band.get("sleep") or {}
        total = int(sleep.get("totalMin") or 0)
        deep = int(sleep.get("deepMin") or 0)
        light = int(sleep.get("lightMin") or 0)
        rem = int(sleep.get("remMin") or 0)
        if deep or light or rem:
            if total:
                parts.append(f"睡眠:总计{total}m")
            sessions = sleep.get("sessions") or []
            for session in sessions:
                start_at = session.get("startAt")
                end_at = session.get("endAt")
                if not start_at or not end_at:
                    continue
                label = "小睡" if session.get("kind") == "nap" else "主睡"
                start_text = datetime.fromtimestamp(float(start_at)).strftime("%H:%M")
                end_text = datetime.fromtimestamp(float(end_at)).strftime("%H:%M")
                session_min = int(session.get("totalMin") or 0)
                parts.append(f"{label}:{start_text}-{end_text} | {session_min}m")
            sleep_stage_parts = []
            if deep: sleep_stage_parts.append(f"深睡:{deep}m")
            if light: sleep_stage_parts.append(f"浅睡:{light}m")
            if rem: sleep_stage_parts.append(f"REM:{rem}m")
            if sleep_stage_parts:
                parts.append(" | ".join(sleep_stage_parts))

        if weight_row:
            date_label = _format_month_day(weight_row["date"])
            weight_value = (
                f"{date_label} {weight_row['weight_kg']}kg"
                if date_label
                else f"{weight_row['weight_kg']}kg"
            )
            note = str(weight_row["note"] or "").strip()
            if note:
                parts.append(f"体重:{weight_value}({note})")
            else:
                parts.append(f"体重:{weight_value}")

        if period_row:
            start = period_row["start_date"]
            end = period_row["end_date"]
            if end:
                from datetime import date as _date
                try:
                    days = (_date.fromisoformat(end) - _date.fromisoformat(start)).days + 1
                    parts.append(f"上次例假:{start} 持续{days}天")
                except Exception:
                    parts.append(f"上次例假:{start}")
            else:
                parts.append(f"上次例假:{start}")

        if not parts:
            return ""
        return "\n\n[用户健康数据]\n" + "\n".join(parts)
    except Exception:
        return ""


@timed("abilities")
async def build_ability_block(
    user_name: str,
    *,
    whisper_mode: bool = False,
    include_private_whisper: bool = False,
    include_video_call: bool = True,
    include_image_gen: bool = True,
    who: str = "aion",
    include_kitchen: bool = False,
    include_web_cards: bool = False,
    model_key: str | None = None,
    excluded_capabilities: set[str] | None = None,
    profile_query: str = '',
) -> str:
    """构建 [系统能力] 文本块，who 参数用于 Connor 等角色的细微措辞差异"""
    parts = []
    abilities = await build_capability_prompt_items(
        user_name,
        whisper_mode=whisper_mode,
        include_private_whisper=include_private_whisper,
        include_video_call=include_video_call,
        include_image_gen=include_image_gen,
        who=who,
        include_kitchen=include_kitchen,
        include_web_cards=include_web_cards,
        excluded_capabilities=excluded_capabilities,
    )
    if abilities:
        parts.append(format_ability_block(abilities))

    excluded = excluded_capabilities or set()

    if "app_supervision" not in excluded and is_capability_enabled("app_supervision"):
        from app_supervision_ai import build_app_supervision_status_text
        supervision_status = build_app_supervision_status_text()
        if supervision_status:
            parts.append(supervision_status)

    if "chat_ambience" not in excluded and is_capability_enabled("chat_ambience"):
        from chat_ambience import state_text as ambience_state_text
        parts.append(ambience_state_text())

    if "desktop_presence" not in excluded and is_capability_enabled("desktop_presence"):
        from desktop_presence import desktop_presence_mgr
        desktop_ctx = desktop_presence_mgr.recent_context_text()
        if desktop_ctx:
            parts.append(desktop_ctx)

    if "antigravity_handoff" not in excluded and is_capability_enabled("antigravity_handoff"):
        from agy_handoff import agy_handoff_mgr
        handoff_ctx = agy_handoff_mgr.recent_context_text(actor=who)
        if handoff_ctx:
            parts.append(handoff_ctx)

    if "svakom" not in excluded:
        import svakom_ai
        if svakom_ai.state()["enabled"]:
            parts.append(svakom_ai.reference_strength_prompt())

    if "transfer" not in excluded and is_capability_enabled("transfer"):
        try:
            if who == "connor":
                from routes.connor_wallet import _get_connor_balance
                wallet_bal = await _get_connor_balance()
            else:
                from routes.wallet import _get_balance
                wallet_bal = await _get_balance()
            parts.append(f"你的钱包当前余额：{wallet_bal:.2f}元。")
        except Exception:
            pass

    if "english_corner_reminder" not in excluded and is_capability_enabled("english_corner_reminder"):
        from english_corner import get_unlearned_count
        try:
            learning_count = await get_unlearned_count()
        except Exception:
            learning_count = 0
        if learning_count > 0:
            parts.append(
                f"学习角目前还有 {learning_count} 张正在学习的英语卡片。这是当前正常聊天中"
                f"的一项明确提醒任务：当前{user_name}表达无聊，没事干时，或你认为合理的时候，主动提醒"
                f"{user_name}去学习，但不要一直说教。"
                "先查看近期对话；如果刚提醒过就不要每轮重复，否则应找机会实际提醒。"
                "提醒要简短、具体并符合你的人设，可以哄、逗、轻微激将，或者提出陪学，但不要说教、羞辱或制造焦虑。"
            )

    if is_capability_enabled("schedule"):
        schedules = await get_active_schedules()
        schedule_text = build_schedule_prompt(schedules)
        routine_text = await build_routine_prompt(db_factory=get_db)
        if routine_text:
            schedule_text += "\n\n" + routine_text
        parts.append(f"【当前日程列表】\n{schedule_text}")

    if is_capability_enabled("location_context"):
        try:
            from location import format_location_for_prompt, load_location_config
            loc_cfg = load_location_config()
            if loc_cfg.get("enabled"):
                loc_prompt = format_location_for_prompt()
                if loc_prompt:
                    parts.append(f"【位置信息】\n{loc_prompt}")
        except Exception:
            pass

    device_context_text = get_device_context_for_prompt()
    if device_context_text:
        parts.append(device_context_text)

    cli_file_text = build_cli_file_storage_text(model_key)
    if cli_file_text:
        parts.append(cli_file_text.strip())

    if "post_sentinel" not in (excluded_capabilities or set()):
        try:
            from post_sentinel import build_context as build_profile_context
            profile_context = await build_profile_context(query=profile_query, include_state=False)
            if profile_context:
                parts.append(profile_context)
        except Exception:
            pass

    # Shared by private and home group chat; these are background memories, never chat rows.
    try:
        from external_memories import recent_context
        outside = await recent_context(who)
        if outside:
            parts.append(outside)
    except (OSError, aiosqlite.Error):
        pass
    from external_activity import recent_context as recent_activity_context
    activity = await recent_activity_context(who)
    if activity:
        parts.append(activity)
    return "\n\n".join(parts)


_ABILITY_STATIC_END_MARKER = "</meta>"


def split_ability_block(ability_block: str) -> tuple[str, str]:
    """Split build_ability_block() output into (static_instructions, dynamic_status_tail).

    Static instructions end at the </meta> footer emitted by format_ability_block().
    Everything appended afterwards (app supervision, ambience, desktop presence,
    wallet balance, schedules, location, device context, post_sentinel, external
    memories/activity) changes frequently and belongs after the prompt-cache boundary.
    """
    text = (ability_block or "").strip()
    if not text:
        return "", ""
    if text.startswith("[系统能力]"):
        idx = text.find(_ABILITY_STATIC_END_MARKER)
        if idx != -1:
            cut = idx + len(_ABILITY_STATIC_END_MARKER)
            return text[:cut].strip(), text[cut:].strip()
    return "", text


def _memory_debug_item(mem: dict, max_content: int | None = None) -> dict:
    if not isinstance(mem, dict):
        return {}

    def _number(value, default=0.0):
        try:
            return round(float(value), 4)
        except (TypeError, ValueError):
            return default

    return {
        "content": str(mem.get("content") or "") if max_content is None else str(mem.get("content") or "")[:max_content],
        "type": str(mem.get("type") or mem.get("scope") or mem.get("memory_kind") or ""),
        "score": _number(mem.get("score")),
        "vec_sim": _number(mem.get("vec_sim")),
        "kw_score": _number(mem.get("kw_score")),
        "importance": _number(mem.get("importance"), 0.5),
    }


def _clean_recall_snippet(text: str, max_len: int = 80) -> str:
    text = META_TAG_PATTERN.sub("", str(text or ""))
    text = re.sub(r"\[\[image:[^\]]+\]\]", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:max_len]


def _build_recall_query(
    topic: str,
    keywords: list,
    query_text: str = "",
    recent_messages: list[dict] = None,
    status: str = "",
) -> str:
    """Build the vector-recall query from the local route or user message."""
    if isinstance(keywords, str):
        keywords = [k.strip() for k in re.split(r"[,，、\s]+", keywords) if k.strip()]
    keyword_text = " ".join(str(k).strip() for k in (keywords or []) if str(k).strip())

    base = str(topic or "").strip()
    base_from_keywords = False
    if not base and keyword_text:
        base = f"当前话题：{keyword_text}"
        base_from_keywords = True
    if not base:
        return str(query_text or "").strip()

    if base_from_keywords:
        return base.strip()
    if keyword_text and keyword_text in base:
        return base.strip()
    return f"{base} {keyword_text}".strip()


@timed("memory_context")
async def build_memory_blocks(
    query_text: str,
    recent_messages: list[dict] = None,
    *,
    use_main_memories: bool = True,
    chatroom_recall_fn=None,
    chatroom_surfacing_fn=None,
    chatroom_source_fn=None,
    skip_digest: bool = False,
    digest_result: dict = None,
    always_include_recalled: bool = False,
    include_source_details: bool = True,
    max_recalled_memories: int = 8,
) -> dict:
    """
    执行 instant_digest + 记忆召回，返回注入用的文本块和调试信息。

    参数:
      query_text: 最后一条用户消息文本
      recent_messages: 最近 3 条对话（用于本地前置路由）
      use_main_memories: 是否使用 Aion 主记忆库
      chatroom_recall_fn: 可选的聊天室记忆召回函数 async (query, keywords) -> list
      chatroom_surfacing_fn: 可选的聊天室背景浮现函数 async (topic, keywords) -> (list, set)
      chatroom_source_fn: 可选的聊天室原文追溯函数 async (memories, keywords) -> str
      skip_digest: 跳过 instant_digest（快速模式）
      digest_result: 外部传入的 digest 结果（复用同一次调用）
      always_include_recalled: 已弃用的兼容参数；摘要记忆现在每轮都会按相关度注入

    返回 dict:
      time_block: str — 当前时间 + 背景记忆文本
      memory_block: str — 相关记忆 + 记忆证据文本（可能为空）
      digest_result: dict — instant_digest 的结果
    """
    now_str = datetime.now().strftime("%Y年%m月%d日  %H:%M:%S")
    time_block = f"系统当前的准确时间是 {now_str}"
    # 健康数据摘要
    health_text = await build_health_summary()
    if health_text:
        time_block += health_text
    # 用户主动挂出的心情/状态签
    try:
        from user_mood_status import build_mood_status_prompt_block
        mood_status_text = await build_mood_status_prompt_block()
        if mood_status_text:
            time_block += f"\n\n{mood_status_text}"
    except Exception:
        pass
    memory_block = ""

    if skip_digest:
        return {"time_block": time_block, "memory_block": "", "digest_result": {}}

    # 如果没有外部传入 digest_result，自己生成一次本地前置路由
    if digest_result is None and recent_messages:
        digest_result = await instant_digest(recent_messages)
    elif digest_result is None:
        digest_result = {"is_search_needed": False, "keywords": [], "topic": ""}

    recall_keywords = digest_result.get("keywords", [])
    topic = digest_result.get("topic", "")
    status = digest_result.get("status", "")
    is_search_needed = digest_result.get("is_search_needed", False)

    recall_query = _build_recall_query(
        topic,
        recall_keywords,
        query_text=query_text,
        recent_messages=recent_messages,
        status=status,
    )

    # 并行执行：背景浮现 + 向量召回 + 聊天室记忆
    surfaced = []
    surfaced_ids = set()
    main_recalled = []
    main_candidates = []
    chatroom_mems = []

    tasks = []
    task_labels = []  # 跟踪每个 task 对应的功能

    if use_main_memories:
        tasks.append(build_surfacing_memories(topic, recall_keywords))
        task_labels.append("main_surfacing")
        if recall_query:
            tasks.append(recall_memories(recall_query, query_keywords=recall_keywords, min_results=3))
        else:
            async def _empty_recall():
                return ([], [])
            tasks.append(_empty_recall())
        task_labels.append("main_recall")
    elif chatroom_surfacing_fn:
        tasks.append(chatroom_surfacing_fn(topic, recall_keywords))
        task_labels.append("chatroom_surfacing")

    if chatroom_recall_fn and recall_query:
        tasks.append(chatroom_recall_fn(recall_query, recall_keywords))
        task_labels.append("chatroom_recall")

    results = await asyncio.gather(*tasks, return_exceptions=True)

    for i, label in enumerate(task_labels):
        if isinstance(results[i], Exception):
            continue
        if label == "main_surfacing":
            surfaced, surfaced_ids = results[i]
        elif label == "chatroom_surfacing":
            surfaced, surfaced_ids = results[i]
        elif label == "main_recall":
            main_recalled, main_candidates = results[i]
        elif label == "chatroom_recall":
            chatroom_mems = results[i]

    # 背景记忆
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
        time_block += f"\n\n[背景记忆]\n以下是你记得的近期事件和需要关注的事项，在对话中如果有关联可以自然提起：\n{mem_text}"

    # RAG 摘要召回；always_include_recalled 用于需要每轮主动带摘要记忆的上下文。
    recalled = []
    if recall_query:
        # 主记忆库
        if main_recalled:
            recalled = [r for r in main_recalled if r["id"] not in surfaced_ids][:5]
        # 聊天室记忆合并
        if chatroom_mems:
            seen_content = {m["content"][:100] for m in recalled}
            for m in chatroom_mems:
                if m.get("content", "")[:100] not in seen_content:
                    recalled.append(m)
                    seen_content.add(m["content"][:100])
            recalled = recalled[:max_recalled_memories]

    if recalled:
        mem_lines = format_recalled_memories_for_prompt(recalled, limit=200)
        memory_block = f"[相关记忆]\n你脑海中与当前话题相关的记忆：\n{mem_lines}"
        if include_source_details and (
            is_search_needed or digest_result.get("require_detail")
        ):
            detail_text = ""
            if use_main_memories:
                detail_text = await fetch_source_details(
                    [r for r in recalled if r.get("source_start_ts")], recall_keywords
                )
            elif chatroom_source_fn:
                detail_text = await chatroom_source_fn(
                    [r for r in recalled if r.get("source_start_ts")], recall_keywords
                )
            if detail_text:
                memory_block += f"\n\n[记忆来源原文]\n以下是相关记忆挂载的来源原文；旧记忆没有精确来源时才会按时间范围回退筛选原文：\n{detail_text}"

    debug_candidates = []
    seen_debug = set()
    for mem in list(main_candidates or []) + list(chatroom_mems or []):
        key = mem.get("id") or str(mem.get("content", ""))[:100]
        if key in seen_debug:
            continue
        seen_debug.add(key)
        debug_candidates.append(mem)
    debug_candidates.sort(key=lambda m: float(m.get("score") or 0.0), reverse=True)

    debug_digest = dict(digest_result or {})
    debug_digest.update({
        "recall_query": recall_query,
        "recalled_memories": [_memory_debug_item(m) for m in recalled],
        "debug_top6": [_memory_debug_item(m) for m in debug_candidates[:6]],
    })

    return {
        "time_block": time_block,
        "memory_block": memory_block,
        "digest_result": debug_digest,
    }


# ══════════════════════════════════════════════════
#  统一时间线：合并私聊 + 群聊消息
# ══════════════════════════════════════════════════

# 系统消息过滤关键词（只保留包含这些关键词的系统消息）
SYSTEM_MSG_CONTEXT_KEYWORDS = ('搜索了', '点歌', '点了一首', '推荐了', '查看了动态', '视频通话', '环境语音', '刚刚完成了约会', '本条为微信消息')

# 聊天室图片标记 [[image:/uploads/xxx.jpg]] / [[image:/cr-uploads/xxx.jpg]]
# 这些标记会泄漏文件路径到 LLM 上下文，污染 instant_digest 关键词，
# 也会触发 Gemini CLI 的 agent 模式扫描文件，必须替换为干净占位符。
_CHATROOM_IMG_TAG_RE = re.compile(r'\[\[image:[^\]]+\]\]')
_TIMELINE_TRANSFER_PATTERN = re.compile(
    r'\[转账(?:给([^：:]+?))?[：:]\s*(-?\d+(?:\.\d+)?)\s*元\]'
)
TIMELINE_IMAGE_CONTEXT_USER_TURNS = 1
_TIMELINE_IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".gif", ".webp"})
_TIMELINE_AI_SENDERS = frozenset({"assistant", "aion", "connor"})


def _parse_timeline_attachments(raw) -> list:
    """把数据库 JSON 或现成列表统一为附件列表。"""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw else []
        except Exception:
            return []
    return list(raw) if isinstance(raw, list) else []


def _is_timeline_image_attachment(attachment) -> bool:
    """判断附件是否为可在后续用户轮次继续提供给模型的图片。"""
    if isinstance(attachment, str):
        url = attachment.strip()
        type_hint = ""
    elif isinstance(attachment, dict):
        url = str(attachment.get("url") or "").strip()
        type_hint = str(
            attachment.get("type") or attachment.get("mime_type") or ""
        ).lower().strip()
    else:
        return False

    if not url:
        return False
    if type_hint == "image" or type_hint.startswith("image/"):
        return True

    clean_url = url.split("?", 1)[0].split("#", 1)[0].lower()
    return any(clean_url.endswith(ext) for ext in _TIMELINE_IMAGE_EXTENSIONS)


def _retained_user_image_indices(
    merged: list[dict],
    turns: int = TIMELINE_IMAGE_CONTEXT_USER_TURNS,
) -> set[int]:
    """保留最近 N 轮连续用户输入内的消息索引（AI 回复会切分轮次）。"""
    if turns <= 0:
        return set()
    user_turns: list[list[int]] = []
    current_turn: list[int] = []
    for idx, message in enumerate(merged):
        sender = message.get("sender")
        if sender == "user":
            current_turn.append(idx)
        elif sender in _TIMELINE_AI_SENDERS and message.get("source") != "peer_dm":
            if current_turn:
                user_turns.append(current_turn)
                current_turn = []
    if current_turn:
        user_turns.append(current_turn)
    return {
        idx
        for turn in user_turns[-turns:]
        for idx in turn
    }


def _prepare_user_timeline_attachment(attachment):
    """为用户引用的相册/生图大文件复用压缩查看副本。"""
    if _is_timeline_image_attachment(attachment):
        url = (
            attachment.strip()
            if isinstance(attachment, str)
            else str(attachment.get("url") or "").strip()
        )
        if url.startswith("/uploads/album/"):
            from ai_providers import prepare_image_context_attachment
            return prepare_image_context_attachment(attachment)
    return attachment


def _sanitize_timeline_content(content: str) -> str:
    """清理合并时间线中的图片路径标记，完全移除（不保留占位符）。"""
    if not content:
        return content
    cleaned = _CHATROOM_IMG_TAG_RE.sub('', content)
    # 清理留下的多余空白和空行
    cleaned = re.sub(r'[ \t]+\n', '\n', cleaned)
    cleaned = re.sub(r'\n{3,}', '\n\n', cleaned)
    return cleaned.strip()


def _is_model_visible_timeline_message(message: dict) -> bool:
    """Return whether render_merged_timeline can retain this transcript row."""
    if message.get("source") == "family":
        return True
    attachments = _parse_timeline_attachments(message.get("attachments", []))
    if any(isinstance(a, dict) and a.get("type") == "chatroom_reply_failure" for a in attachments):
        return False
    if message.get("sender") != "system":
        return True
    if any(isinstance(a, dict) and a.get('type') in ('rps_pending_context', 'rps_synced_context') for a in attachments):
        return False
    if any(isinstance(a, dict) and a.get('type') in ('svakom_command_notice', 'ankni_command_notice') for a in attachments):
        return False
    if trip_card(attachments) is not None or activity_card(attachments) is not None:
        return True
    explicitly_model_visible = any(
        isinstance(attachment, dict)
        and attachment.get("type") == "system_model_context"
        for attachment in attachments
    )
    if explicitly_model_visible:
        return True
    content = _sanitize_timeline_content(message.get("content", ""))
    return any(keyword in content for keyword in SYSTEM_MSG_CONTEXT_KEYWORDS)


def _pat_history_command(message: dict) -> tuple[str, str] | None:
    return pat_history_command(message, _parse_timeline_attachments(message.get("attachments", [])))


def _inline_pat_order(message: dict) -> dict | None:
    attachments = _parse_timeline_attachments(message.get("attachments", []))
    if not any(
        isinstance(attachment, dict) and attachment.get("type") == "pat"
        for attachment in attachments
    ):
        return None
    for attachment in attachments:
        if not isinstance(attachment, dict) or attachment.get("type") != "system_notice_order":
            continue
        after_msg_id = str(attachment.get("after_msg_id") or "")
        try:
            offset = max(0, int(attachment["inline_offset"]))
        except (KeyError, TypeError, ValueError):
            continue
        if after_msg_id:
            return {
                "source_id": after_msg_id,
                "offset": offset,
                "before": str(attachment.get("inline_before") or ""),
                "after": str(attachment.get("inline_after") or ""),
            }
    return None


def _resolve_inline_pat_offset(content: str, order: dict) -> int:
    fallback = max(0, min(len(content), int(order.get("offset") or 0)))
    candidates = []
    for anchor, place_after in ((order.get("before"), True), (order.get("after"), False)):
        if not anchor:
            continue
        start = 0
        while True:
            index = content.find(anchor, start)
            if index < 0:
                break
            candidates.append(index + len(anchor) if place_after else index)
            start = index + 1
    return min(candidates, key=lambda value: abs(value - fallback)) if candidates else fallback


def _merge_inline_pat_notices(messages: list[dict]) -> list[dict]:
    """Fold an inline PAT event into its source reply for model-visible chronology."""
    source_ids = {str(message.get("id") or "") for message in messages}
    notices_by_source: dict[str, list[tuple[dict, dict]]] = {}
    inline_notice_ids = set()
    for message in messages:
        order = _inline_pat_order(message)
        if not order or order["source_id"] not in source_ids:
            continue
        notices_by_source.setdefault(order["source_id"], []).append((message, order))
        inline_notice_ids.add(str(message.get("id") or ""))

    if not notices_by_source:
        return messages

    result = []
    for message in messages:
        message_id = str(message.get("id") or "")
        if message_id in inline_notice_ids:
            continue
        notices = notices_by_source.get(message_id)
        if not notices:
            result.append(message)
            continue
        content = str(message.get("content") or "")
        positioned = sorted(
            (
                _resolve_inline_pat_offset(content, order),
                (_pat_history_command(notice) or ("", f"（{notice.get('content') or ''}）"))[1],
            )
            for notice, order in notices
        )
        chunks = []
        cursor = 0
        for offset, notice_content in positioned:
            offset = max(cursor, min(len(content), offset))
            chunks.append(content[cursor:offset])
            chunks.append(notice_content)
            cursor = offset
        chunks.append(content[cursor:])
        result.append({**message, "content": "".join(chunks).strip()})
    return result


def _merged_timeline_sources(
    who: str,
    *,
    conv_id: str = None,
    room_id: str = None,
    since_ts: float = None,
    until_ts: float = None,
) -> list[tuple[str, str, str, list[str], list]]:
    """Return the visible timeline sources and their bound filter parameters."""
    sources = []

    if who == "aion":
        created_at = timeline_created_at_sql("role")
        conditions = ["role IN ('user','assistant','system')"]
        params = []
        if conv_id:
            conditions.append("conv_id=?")
            params.append(conv_id)
        if since_ts is not None:
            conditions.append(f"({created_at}) >= ?")
            params.append(since_ts)
        if until_ts is not None:
            conditions.append(f"({created_at}) <= ?")
            params.append(until_ts)
        sources.append((
            "private", "role", "FROM messages", conditions, params,
        ))
    room_sources = [("group", "group"), ("peer_dm", "peer_dm")]
    if who == "connor":
        room_sources.append(("private", "connor_1v1"))
    created_at = timeline_created_at_sql("m.sender", "m.")
    for source, room_type in room_sources:
        conditions = ["r.type = ?"]
        params = [room_type]
        if room_id and source == "group":
            conditions.append("m.room_id=?")
            params.append(room_id)
        if since_ts is not None:
            conditions.append(f"({created_at}) >= ?")
            params.append(since_ts)
        if until_ts is not None:
            conditions.append(f"({created_at}) <= ?")
            params.append(until_ts)
        sources.append((
            source, "m.sender", "FROM chatroom_messages m "
            "JOIN chatroom_rooms r ON r.id = m.room_id", conditions, params,
        ))
    return sources


async def _load_model_visible_merged_timeline(
    who: str,
    *,
    conv_id: str = None,
    room_id: str = None,
    since_ts: float = None,
    until_ts: float = None,
    limit: int = None,
) -> list[dict]:
    """Read newest pages until each source has enough model-visible messages.

    No limit means a full scan, used by the explicit transcript count API.
    Visibility is evaluated before limiting, including meaningful system events.
    """
    results = []
    page_size = min(256, max(64, limit or 256))
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        # Keep both sources and all pages on the same SQLite read snapshot.
        await db.execute("BEGIN")
        for source, sender, from_sql, conditions, params in _merged_timeline_sources(
            who, conv_id=conv_id, room_id=room_id,
            since_ts=since_ts, until_ts=until_ts,
        ):
            prefix = "" if from_sql == "FROM messages" else "m."
            created_at = timeline_created_at_sql(sender, prefix)
            channel = "conv_id" if not prefix else "m.room_id"
            collected = []
            cursor = None
            while limit is None or len(collected) < limit:
                filters, values = list(conditions), list(params)
                if cursor is not None:
                    filters.append(f"(({created_at}) < ? OR "
                                   f"(({created_at}) = ? AND {prefix}rowid < ?))")
                    values.extend((cursor[0], cursor[0], cursor[1]))
                cur = await db.execute(
                    f"SELECT {prefix}rowid AS _timeline_rowid, {prefix}id, "
                    f"{sender} AS sender, {prefix}content, ({created_at}) AS created_at, {prefix}attachments, "
                    f"{channel} AS _timeline_channel "
                    f"{from_sql} WHERE {' AND '.join(filters)} "
                    f"ORDER BY ({created_at}) DESC, {prefix}rowid DESC"
                    + (" LIMIT ?" if limit is not None else ""),
                    [*values, page_size] if limit is not None else values,
                )
                rows = await cur.fetchall()
                for row in rows:
                    message = {**dict(row), "source": source}
                    if _is_model_visible_timeline_message(message):
                        collected.append(message)
                if limit is None or len(rows) < page_size:
                    break
                cursor = (rows[-1]["created_at"], rows[-1]["_timeline_rowid"])
            results.extend(collected[:limit] if limit is not None else collected)
    # Explicit tie order makes equal timestamps stable across page boundaries.
    results.sort(key=lambda m: (m["created_at"], m["source"] == "group", m["_timeline_rowid"]))
    for message in results:
        message.pop("_timeline_rowid")
    return results


@timed("timeline")
async def fetch_merged_timeline(
    who: str,
    limit: int,
    *,
    conv_id: str = None,
    room_id: str = None,
    since_ts: float = None,
    until_ts: float = None,
) -> list[dict]:
    """
    从私聊和群聊同时获取最近的模型可见消息，按时间升序返回。

    System-message eligibility is applied before the global latest-N limit,
    and since/until bounds describe one stable learning-day snapshot.
    """
    normalized_limit = max(0, int(limit))
    if normalized_limit == 0:
        return []
    results = await _load_model_visible_merged_timeline(
        who,
        conv_id=conv_id,
        room_id=room_id,
        since_ts=since_ts,
        until_ts=until_ts,
        limit=normalized_limit,
    )
    results = (
        results[-normalized_limit:]
        if len(results) > normalized_limit
        else results
    )
    cards = [(message, trip_card(_parse_timeline_attachments(message.get("attachments", []))))
             for message in results if message.get("sender") == "system"]
    trip_ids = {card["trip_id"] for _, card in cards if card and card.get("trip_id")}
    products = await load_trip_products(trip_ids)
    for message, card in cards:
        if card is not None:
            message["taobao_products"] = products.get(card.get("trip_id"))
    if any(m.get("sender") in ("user", "assistant", "aion", "connor") and m.get("id") for m in results):
        async with get_db() as db:
            await attach_reactions_to_timeline(db, results)
    return results


async def count_merged_timeline(
    who: str,
    *,
    conv_id: str = None,
    room_id: str = None,
    since_ts: float = None,
    until_ts: float = None,
) -> int:
    """Count the same bounded, model-visible rows fetch_merged_timeline uses."""
    return len(
        await _load_model_visible_merged_timeline(
            who,
            conv_id=conv_id,
            room_id=room_id,
            since_ts=since_ts,
            until_ts=until_ts,
        )
    )


# ── 家庭动态：作为系统事件并入时间线 ──
FAMILY_DYNAMICS_LIMIT = 60
_FAMILY_ACTOR_TITLES = {"moment": "发布了朋友圈", "diary": "发布了日记"}
# 这些动态本身会在聊天窗口留下消息（说话、角色间聊天、台球战报卡片），不再重复。
_FAMILY_CHAT_ACTIONS = frozenset({"private_chat", "role_chat", "billiards_result"})
# 读书标题“X读了《书名》的《章节》第N段”只保留到书名。
_FAMILY_BOOK_TITLE_RE = re.compile(r"^(.+读了《.+》)的《.+》第\d+段$")


async def family_dynamics_since(
    since_ts: float,
    until_ts: float = None,
    *,
    include_xhs_detail: bool = False,
) -> list[dict]:
    """since_ts 起的家庭动态标题（时间升序，最多保留最新 FAMILY_DYNAMICS_LIMIT 条），上下文与聊天界面共用。

    只收不在聊天窗口留消息的动态，默认只给标题不带正文。
    """
    try:
        from routes.activity import list_family_timeline_items
        items = await list_family_timeline_items(
            since_ts, FAMILY_DYNAMICS_LIMIT, until=until_ts,
        )
    except Exception:
        # 动态读取失败不影响聊天。
        return []
    result = []
    for item in reversed(items[:FAMILY_DYNAMICS_LIMIT]):
        kind = item.get("kind") or ""
        action = item.get("action")
        if action in _FAMILY_CHAT_ACTIONS or item.get("has_chat_card"):
            continue
        suffix = _FAMILY_ACTOR_TITLES.get(kind)
        title = f"{item.get('actor') or ''}{suffix}" if suffix else str(item.get("title") or "")
        if action == "book_read":
            title = _FAMILY_BOOK_TITLE_RE.sub(r"\1", title.strip())
        if not title.strip():
            continue
        entry = {
            "id": f"family_{kind}_{item.get('source_id') or item['timestamp']}",
            "timestamp": item["timestamp"],
            "kind": kind,
            "title": title.strip(),
        }
        if include_xhs_detail and action == "xhs_roam":
            detail = str(item.get("detail") or "").strip()
            if detail:
                entry["detail"] = detail
            entry["href"] = "/xhs-lite-logs"
        result.append(entry)
    return result


async def with_family_dynamics(merged: list[dict]) -> list[dict]:
    """把首尾两条消息之间发生的家庭动态按时间并入时间线。"""
    if len(merged) < 2:
        return merged
    since_ts, until_ts = merged[0]["created_at"], merged[-1]["created_at"]
    rows = [
        {
            "id": item["id"],
            "sender": "system",
            "content": item["title"],
            "created_at": item["timestamp"],
            "attachments": [],
            "source": "family",
        }
        for item in await family_dynamics_since(since_ts, until_ts)
        if since_ts <= item["timestamp"] < until_ts
    ]
    if not rows:
        return merged
    # 稳定排序：同一时刻消息在前，最后一条始终是真实消息。
    return sorted([*merged, *rows], key=lambda m: m["created_at"])


def render_merged_timeline(
    merged: list[dict],
    who: str,
    *,
    include_image_attachments: bool = True,
) -> list[dict]:
    """
    将合并时间线转换为 AI 上下文 history 格式。

    - who: "aion" — Aion 视角；"connor" — Connor 视角。
    - 历史消息统一渲染为 user 角色里的“历史消息 - 说话人：内容”，不再把历史里的
      Aion/Connor 渲染成 assistant。这样可以避免模型把群聊记录误当成需要续写的多人剧本。
    - 当存在混合来源时，仅在场景切换的那条消息内容前加一行内联标记。
    - 每条消息末尾仍带 <meta>发送时间：年月日 时分秒 [群聊/私聊]</meta>，模型仍能识别每条消息的时间和来源。
    - 系统消息按关键词过滤

    返回 [{"role": ..., "content": ..., "attachments": ...}]
    """
    merged = [
        message
        for message in merged
        if _is_model_visible_timeline_message(message)
    ]
    merged = _merge_inline_pat_notices(merged)
    if not merged:
        return []

    user_name, ai_name, connor_name = _timeline_display_names()
    sources = set(m["source"] for m in merged if m["source"] != "family")
    has_mixed = len(sources) > 1

    history: list[dict] = [{
        "role": "user",
        "content": (
            "[历史记录说明]\n"
            "以下消息按时间线排列，格式为“历史消息 - 说话人：内容”或“当前用户消息 - 说话人：内容”。"
            "这是上下文记录，不是你的回复格式；你回复时只用自己的口吻直接说话，"
            "不要输出说话人标签，也不要替其他人续写。"
        ),
    }]
    if "peer_dm" in sources:
        history[0]["content"] += f"{ai_name}与{connor_name}私聊时只有双方在场，和{user_name}说话时请记得哪些事已经告诉过对方。"
    current_source = None
    pending_scene_marker = ""   # 待并入下一条消息内容的场景切换提示

    # 图片按连续未获 AI 回复的用户输入计轮：最近一轮用户消息保留图片，
    # AI 回复之后的新一轮用户发言会使上一轮用户图片退场。
    # 系统事件、家庭动态与 peer_dm 不打断也不消耗用户轮次。
    user_message_indices = [
        idx for idx, message in enumerate(merged)
        if message.get("sender") == "user"
    ]
    last_user_idx = user_message_indices[-1] if user_message_indices else None
    retained_image_user_indices = _retained_user_image_indices(
        merged, TIMELINE_IMAGE_CONTEXT_USER_TURNS
    )
    # Generated images belong to the next user turn in their own conversation.
    # Both AI speakers read the same window without consuming a separate turn.
    image_user_windows = {}
    for message in merged:
        if message.get("sender") == "user":
            channel = (message["source"], message.get("_timeline_channel"))
            previous = image_user_windows.get(channel, (float("-inf"), float("-inf")))[1]
            image_user_windows[channel] = (previous, message.get("created_at", 0))

    for idx, msg in enumerate(merged):
        source = msg["source"]
        sender = msg["sender"]
        raw_sender = sender
        content = _sanitize_timeline_content(msg.get("content", ""))
        message_attachments = _parse_timeline_attachments(
            msg.get("attachments", [])
        )
        ai_images = []
        if sender in ("assistant", "aion", "connor"):
            for att in message_attachments:
                if isinstance(att, dict) and att.get('type') == 'web_card' and is_capability_enabled('web_cards'):
                    kind = '小动画' if att.get('format') == 'svg' else '互动网页'
                    content = (content + f'\n[送了一个{kind}：' + str(att.get('title') or kind)[:60] + ']').strip()
            ai_images = [a for a in message_attachments if _is_timeline_image_attachment(a)]
            if ai_images:
                content = (content + f"\n[发送了{len(ai_images)}张图片]").strip()
        user_images = (
            [a for a in message_attachments if _is_timeline_image_attachment(a)]
            if raw_sender == "user"
            else []
        )
        user_images_retained = bool(
            include_image_attachments and idx in retained_image_user_indices
        )
        if user_images and not user_images_retained:
            content = (content + f"\n[发送了{len(user_images)}张图片]").strip()
        if raw_sender in ("user", "assistant", "aion", "connor"):
            reaction_note = format_reaction_context_note(
                msg, ai_name=ai_name, connor_name=connor_name, user_name=user_name
            )
            if reaction_note:
                content = (content + "\n" + reaction_note).strip()
        rps_context = [a['content'] for a in message_attachments
                       if isinstance(a, dict) and a.get('type') == 'rps_context' and a.get('content')]
        if rps_context:
            content = (content + '\n[随本条消息同步的猜拳信息]\n' + '\n'.join(rps_context)).strip()
        from expressive_voice import transcript_for_context
        voice_transcript = transcript_for_context(message_attachments)
        if voice_transcript:
            content = (content + '\n' + voice_transcript).strip()
        xhs_cards = [
            a for a in message_attachments
            if isinstance(a, dict) and a.get("type") == "xhs_note_card"
        ]
        xhs_card_images: list[dict[str, str]] = []
        if xhs_cards:
            from xhs_lite import format_xhs_card_context_text
            xhs_blocks = [format_xhs_card_context_text(c) for c in xhs_cards]
            xhs_text = "\n".join(b for b in xhs_blocks if b)
            if xhs_text:
                content = (content + "\n" + xhs_text).strip()
            for c in xhs_cards:
                for img_url in c.get("images") or []:
                    if isinstance(img_url, str) and img_url.startswith(("/uploads/xhs-cards/", "/uploads/xhs-images/")):
                        xhs_card_images.append({"type": "image", "url": img_url})
                        if len(xhs_card_images) >= 3:
                            break
                if len(xhs_card_images) >= 3:
                    break
        pat_command = _pat_history_command(msg) if sender == "system" else None
        if pat_command:
            sender, content = pat_command
        card = trip_card(message_attachments) if sender == "system" else None
        if card is not None:
            content = render_trip_context(
                card, msg.get("taobao_products"), {"aion": ai_name, "connor": connor_name},
            )
        acard = activity_card(message_attachments)
        if acard is not None:
            rendered_acard = render_activity_card_context(
                acard, {"aion": ai_name, "connor": connor_name},
            )
            if sender == "system":
                content = rendered_acard
            elif sender in ("assistant", "aion", "connor"):
                content = (content + "\n" + rendered_acard).strip()

        is_family = source == "family"

        # ── 场景切换标记：不再插入 fake 应答对，仅记录下来在下一条消息前内联输出 ──
        if has_mixed and not is_family and source != current_source:
            if current_source is not None:
                # 第二次及以后的切换才需要明示，第一次直接由首条消息的 [群聊/私聊] meta 表明即可
                label = chat_source_label(source, ai_name, connor_name)
                pending_scene_marker = f"（以下切换到{label}场景）\n"
            current_source = source

        # ── 说话人映射：所有历史记录都作为 user 侧 transcript 提供，避免多 assistant 污染输出格式 ──
        if is_family:
            speaker = "家庭动态"
        elif sender == "system":
            speaker = "系统事件"
        elif sender == "user":
            speaker = user_name
        elif sender in ("assistant", "aion"):
            speaker = ai_name
        elif sender == "connor":
            speaker = connor_name
        else:
            speaker = sender or "未知说话人"

        if source != "peer_dm" and sender in ("user", "assistant", "aion", "connor"):
            def _describe_transfer(match: re.Match) -> str:
                target, amount = match.groups()
                # 负数是钱包扣除标记，不描述为向对方转账。
                if float(amount) <= 0:
                    return match.group(0)
                recipient = user_name
                if sender == "user":
                    # 与入账路由一致：群聊未指定收款人时默认进入伴侣钱包。
                    if target:
                        recipient = ai_name if target.strip() == ai_name else connor_name
                    else:
                        recipient = ai_name if source == "private" and who == "aion" else connor_name
                return f"[「{speaker}」给「{recipient}」转账 {amount}元]"

            content = _TIMELINE_TRANSFER_PATTERN.sub(_describe_transfer, content)

        label = "当前用户消息" if idx == last_user_idx and sender == "user" else "历史消息"
        content = f"{label} - {speaker}：{content}"
        role = "user"

        # ── 清洗旧 meta 标签 + 添加精确时间戳 ──
        if (has_mixed and not is_family) or source == "peer_dm":
            label = chat_source_label(source, ai_name, connor_name)
            content = append_message_meta(content, msg.get("created_at"), label)
        else:
            content = append_message_meta(content, msg.get("created_at"))

        # 把待写入的场景切换提示并入本条 content 开头（家庭动态不属于任何场景，留给下一条消息）
        if pending_scene_marker and not is_family:
            content = pending_scene_marker + content
            pending_scene_marker = ""

        # API roles are all user here; retain the real speaker for attachment lifetime.
        entry = {
            "role": role,
            "content": content,
            "_timeline_sender": msg["sender"],
            "_timeline_id": str(msg.get("id") or ""),
            "_timeline_ts": float(msg.get("created_at") or 0.0),
        }
        if source == "peer_dm":
            entry["_timeline_source"] = source
        if is_family:
            entry["_family_dynamic"] = True

        # ── 附件：普通对话保留最近一轮用户图片；后台唤醒可完全关闭历史图片 ──
        attachments = []
        if idx == last_user_idx:
            attachments = (
                [
                    _prepare_user_timeline_attachment(attachment)
                    for attachment in message_attachments
                ] + [
                    _prepare_user_timeline_attachment(img)
                    for img in xhs_card_images
                ]
                if include_image_attachments
                else [
                    attachment
                    for attachment in message_attachments
                    if not _is_timeline_image_attachment(attachment)
                ]
            )
        elif (
            include_image_attachments
            and idx in retained_image_user_indices
            and raw_sender == "user"
        ):
            attachments = [
                _prepare_user_timeline_attachment(attachment)
                for attachment in message_attachments
                if _is_timeline_image_attachment(attachment)
            ] + [
                _prepare_user_timeline_attachment(img)
                for img in xhs_card_images
            ]
        elif include_image_attachments and (ai_images or (raw_sender in ("assistant", "aion", "connor") and xhs_card_images)):
            from ai_providers import prepare_image_context_attachment
            window = image_user_windows.get((source, msg.get("_timeline_channel")))
            if window:
                for attachment in ai_images:
                    completed_at = msg.get("created_at", 0)
                    if isinstance(attachment, dict):
                        completed_at = attachment.get("generated_at") or completed_at
                    if window[0] < completed_at <= window[1]:
                        attachments.append(prepare_image_context_attachment(attachment))
                if raw_sender in ("assistant", "aion", "connor") and xhs_card_images:
                    completed_at = msg.get("created_at", 0)
                    if window[0] < completed_at <= window[1]:
                        for img in xhs_card_images[:2]:
                            attachments.append(prepare_image_context_attachment(img))
        if attachments:
            entry["attachments"] = attachments
        if raw_sender == "user" and user_images_retained and user_images:
            entry["_user_ref_images"] = list(user_images)

        history.append(entry)

    return history


def collect_user_reference_images(history: list[dict]) -> list:
    """Collect raw image attachments from the active user turn in timeline order."""
    refs = []
    for entry in history or []:
        if isinstance(entry, dict) and entry.get("_user_ref_images"):
            refs.extend(entry["_user_ref_images"])
    return refs
