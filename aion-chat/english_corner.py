import asyncio
from datetime import datetime, timedelta
import hashlib
import json
import math
from pathlib import Path
import re
import time
from typing import Literal
import weakref

import aiosqlite

from family_events import record_user_event


THEMES = [
    {"id": "daily_life", "label": "今日生活改编", "desc": "把今天相处里的话题改编成有反转的英语短剧"},
    {"id": "coffee_food", "label": "点餐吃喝", "desc": "咖啡店点单闹乌龙、探店评价、深夜点外卖"},
    {"id": "travel", "label": "出行旅行", "desc": "机场赶路、酒店沟通、迷路问路与临时救急"},
    {"id": "social_vent", "label": "吐槽八卦", "desc": "吐槽奇葩事、聊近况、跟熟人分享新鲜事"},
    {"id": "emotions", "label": "拌嘴哄人", "desc": "撒娇、吃醋、认错哄人、嘴硬心软的拉扯"},
    {"id": "movie_slang", "label": "美剧口语", "desc": "老外高频口头禅、连读语气词与地道接梗"},
    {"id": "custom", "label": "自定义脑洞", "desc": "按你想演的场景自由开一局"},
]

STYLES = [
    {"id": "casual", "label": "轻松日常", "desc": "自然口语，像在家随口聊天"},
    {"id": "banter", "label": "毒舌拌嘴", "desc": "互相接梗互怼，嘴上不饶人"},
    {"id": "sweet", "label": "亲密调情", "desc": "偏宠偏腻、带点暧昧与撒娇"},
    {"id": "drama", "label": "美剧抓马", "desc": "误会反转不断，情绪拉满"},
]

_THEME_BY_ID = {item["id"]: item for item in THEMES}
_STYLE_BY_ID = {item["id"]: item for item in STYLES}
_SPEAKER_IDS = ("user", "aion", "connor")
_VOCAB_MASTERIES = {"new", "learning", "mastered"}
_REVIEW_RATINGS = {"again", "hard", "good", "easy"}


class EnglishCornerError(Exception):
    """Base exception for English-corner domain failures."""


class EnglishCornerValidationError(EnglishCornerError):
    """Raised when a learning pack or requested transition is invalid."""


class EnglishCornerNotFoundError(EnglishCornerError):
    """Raised when a requested English-corner entity does not exist."""


def learning_day_start(now: datetime | None = None) -> float:
    current = now or datetime.now()
    boundary = current.replace(hour=5, minute=0, second=0, microsecond=0)
    if current < boundary:
        boundary -= timedelta(days=1)
    return boundary.timestamp()


def context_limit_options(total: int) -> dict:
    total = max(0, int(total))
    if total == 0:
        return {"options": [0], "default": 0}

    options = list(range(10, total + 1, 10))
    if not options or options[-1] != total:
        options.append(total)
    return {"options": options, "default": total if total < 50 else 50}


def normalize_actor(actor: str) -> Literal["aion", "connor"]:
    if actor in {"aion", "connor"}:
        return actor
    raise ValueError("Invalid actor; expected 'aion' or 'connor'.")


def _required_nonblank_text(value, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise EnglishCornerValidationError(f"{path} must be non-blank text.")
    return value.strip()


def _optional_trimmed_text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _safe_json_loads(raw, default):
    if isinstance(raw, (dict, list)):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return default
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, type(default)) else default
    except (TypeError, json.JSONDecodeError):
        return default


def _extract_json_object(raw: str) -> dict:
    if not isinstance(raw, str):
        raise EnglishCornerValidationError("Generated payload must be JSON text.")
    text = raw.strip()
    fenced = re.fullmatch(
        r"```(?:json)?[ \t]*\r?\n(?P<body>[\s\S]*?)\r?\n```",
        text,
        flags=re.IGNORECASE,
    )
    if fenced is not None:
        text = fenced.group("body").strip()
    try:
        payload = json.loads(text)
    except (TypeError, json.JSONDecodeError) as exc:
        raise EnglishCornerValidationError(
            "Generated payload is not one JSON object."
        ) from exc
    if not isinstance(payload, dict):
        raise EnglishCornerValidationError("Generated payload must be a JSON object.")
    return payload


def _normalize_chinglish_tips(raw_tips) -> list[dict]:
    if not isinstance(raw_tips, list):
        return []
    tips = []
    for item in raw_tips[:3]:
        if not isinstance(item, dict):
            continue
        chinglish = _optional_trimmed_text(item.get("chinglish"))
        native = _optional_trimmed_text(item.get("native"))
        why = _optional_trimmed_text(item.get("why"))
        if chinglish and native:
            tips.append({"chinglish": chinglish, "native": native, "why": why})
    return tips


def _normalize_pattern(raw_pattern) -> dict | None:
    if not isinstance(raw_pattern, dict):
        return None
    template = _optional_trimmed_text(raw_pattern.get("template"))
    meaning = _optional_trimmed_text(raw_pattern.get("meaning"))
    if not template or not meaning:
        return None
    raw_examples = raw_pattern.get("examples")
    examples = []
    if isinstance(raw_examples, list):
        for ex in raw_examples[:3]:
            if isinstance(ex, dict):
                en = _optional_trimmed_text(ex.get("english") or ex.get("en"))
                zh = _optional_trimmed_text(ex.get("translation") or ex.get("zh"))
                if en:
                    examples.append({"english": en, "translation": zh})
            elif isinstance(ex, str) and ex.strip():
                examples.append({"english": ex.strip(), "translation": ""})
    return {"template": template, "meaning": meaning, "examples": examples}


def _normalize_quiz(raw_quiz) -> dict | None:
    if not isinstance(raw_quiz, dict):
        return None
    sentence_with_blank = _optional_trimmed_text(raw_quiz.get("sentence_with_blank"))
    answer = _optional_trimmed_text(raw_quiz.get("answer"))
    raw_options = raw_quiz.get("options")
    options = []
    if isinstance(raw_options, list):
        seen = set()
        for opt in raw_options:
            text = _optional_trimmed_text(opt)
            if text and text.lower() not in seen:
                seen.add(text.lower())
                options.append(text)
    if not sentence_with_blank or not answer or len(options) < 2:
        return None
    if answer.lower() not in {opt.lower() for opt in options}:
        options.insert(0, answer)
    return {
        "prompt_zh": _optional_trimmed_text(raw_quiz.get("prompt_zh")),
        "sentence_with_blank": sentence_with_blank,
        "answer": answer,
        "options": options[:4],
        "explanation": _optional_trimmed_text(raw_quiz.get("explanation")),
    }


def _normalize_roleplay_starter(raw_starter, allowed: set[str]) -> dict | None:
    if not isinstance(raw_starter, dict):
        return None
    scenario_zh = _optional_trimmed_text(raw_starter.get("scenario_zh"))
    mission_zh = _optional_trimmed_text(raw_starter.get("mission_zh"))
    opening_english = _optional_trimmed_text(raw_starter.get("opening_english"))
    opening_translation = _optional_trimmed_text(
        raw_starter.get("opening_translation")
    )
    opening_speaker = _optional_trimmed_text(raw_starter.get("opening_speaker"))
    if opening_speaker not in {"aion", "connor"}:
        opening_speaker = "aion" if "aion" in allowed else "connor"
    if not scenario_zh or not opening_english:
        return None
    raw_targets = raw_starter.get("target_phrases")
    target_phrases = (
        [_optional_trimmed_text(t) for t in raw_targets if _optional_trimmed_text(t)][:4]
        if isinstance(raw_targets, list)
        else []
    )
    raw_hints = raw_starter.get("hints")
    hints = (
        [_optional_trimmed_text(h) for h in raw_hints if _optional_trimmed_text(h)][:3]
        if isinstance(raw_hints, list)
        else []
    )
    return {
        "scenario_zh": scenario_zh,
        "mission_zh": mission_zh,
        "target_phrases": target_phrases,
        "opening_speaker": opening_speaker,
        "opening_english": opening_english,
        "opening_translation": opening_translation,
        "hints": hints,
    }


def parse_generation_payload(
    raw: str,
    allowed_speakers: set[str] | None = None,
) -> dict:
    payload = _extract_json_object(raw)

    cards = payload.get("cards") if isinstance(payload, dict) else None
    if not isinstance(cards, list) or len(cards) != 3:
        raise EnglishCornerValidationError(
            "Generated payload must contain exactly three cards."
        )

    stable_speakers = {"user", "aion", "connor"}
    allowed = (
        stable_speakers
        if allowed_speakers is None
        else stable_speakers.intersection(allowed_speakers)
    )
    normalized_cards = []
    for card_index, card in enumerate(cards):
        if not isinstance(card, dict):
            raise EnglishCornerValidationError(f"Card {card_index} must be an object.")
        title = _required_nonblank_text(card.get("title"), f"Card {card_index} title")
        utterances = card.get("utterances")
        if not isinstance(utterances, list) or not 2 <= len(utterances) <= 10:
            raise EnglishCornerValidationError(
                f"Card {card_index} must contain two to ten utterances."
            )
        normalized_utterances = []
        for utterance_index, utterance in enumerate(utterances):
            if not isinstance(utterance, dict):
                raise EnglishCornerValidationError(
                    f"Card {card_index} utterance {utterance_index} must be an object."
                )
            speaker = _required_nonblank_text(
                utterance.get("speaker"),
                f"Card {card_index} utterance {utterance_index} speaker",
            )
            if speaker not in allowed:
                raise EnglishCornerValidationError(
                    f"Card {card_index} utterance {utterance_index} "
                    f"uses unknown speaker {speaker!r}."
                )
            normalized_utterances.append(
                {
                    "speaker": speaker,
                    "english": _required_nonblank_text(
                        utterance.get("english"),
                        f"Card {card_index} utterance {utterance_index} English",
                    ),
                    "translation": _required_nonblank_text(
                        utterance.get("translation"),
                        f"Card {card_index} utterance {utterance_index} translation",
                    ),
                }
            )

        vocabulary = card.get("vocabulary")
        if not isinstance(vocabulary, list) or not vocabulary:
            raise EnglishCornerValidationError(
                f"Card {card_index} vocabulary must be a non-empty list."
            )
        normalized_vocabulary = []
        for vocabulary_index, item in enumerate(vocabulary):
            if not isinstance(item, dict):
                raise EnglishCornerValidationError(
                    f"Card {card_index} vocabulary {vocabulary_index} "
                    "must be an object."
                )
            normalized_vocabulary.append(
                {
                    field: _required_nonblank_text(
                        item.get(field),
                        f"Card {card_index} vocabulary {vocabulary_index} {field}",
                    )
                    for field in ("term", "ipa", "part_of_speech", "meaning")
                }
            )

        notes = {}
        chinglish_tips = _normalize_chinglish_tips(card.get("chinglish_tips"))
        if chinglish_tips:
            notes["chinglish_tips"] = chinglish_tips
        pattern = _normalize_pattern(card.get("pattern"))
        if pattern:
            notes["pattern"] = pattern
        quiz = _normalize_quiz(card.get("quiz"))
        if quiz:
            notes["quiz"] = quiz
        roleplay_starter = _normalize_roleplay_starter(
            card.get("roleplay_starter"), allowed
        )
        if roleplay_starter:
            notes["roleplay_starter"] = roleplay_starter

        normalized_card = {
            "title": title,
            "utterances": normalized_utterances,
            "vocabulary": normalized_vocabulary,
        }
        scene_summary = _optional_trimmed_text(card.get("scene_summary"))
        if scene_summary:
            normalized_card["scene_summary"] = scene_summary
        if notes:
            normalized_card["notes"] = notes
        normalized_cards.append(normalized_card)
    return {"cards": normalized_cards}


def _normalize_theme(theme: str | None) -> str:
    value = str(theme or "").strip()
    if not value:
        return "daily_life"
    if value not in _THEME_BY_ID:
        raise EnglishCornerValidationError(f"Unsupported theme: {value!r}.")
    return value


def _normalize_style(style: str | None) -> str:
    value = str(style or "").strip()
    if not value:
        return "casual"
    if value not in _STYLE_BY_ID:
        raise EnglishCornerValidationError(f"Unsupported style: {value!r}.")
    return value


def _normalize_role_voices(role_voices: dict | None) -> dict[str, str]:
    if not role_voices:
        return {}
    if not isinstance(role_voices, dict):
        raise EnglishCornerValidationError("role_voices must be an object.")
    normalized: dict[str, str] = {}
    for speaker, voice in role_voices.items():
        if speaker not in _SPEAKER_IDS:
            raise EnglishCornerValidationError(f"Unknown speaker in role_voices: {speaker!r}.")
        if voice is None:
            continue
        voice_str = str(voice).strip()
        if not voice_str:
            continue
        if len(voice_str) > 512:
            raise EnglishCornerValidationError("TTS voice must contain at most 512 characters.")
        normalized[speaker] = voice_str
    return normalized


def build_generation_messages(
    actor,
    timeline,
    role_config,
    *,
    theme: str = "",
    style: str = "",
    custom_topic: str = "",
) -> list[dict]:
    actor = normalize_actor(actor)
    theme_id = _normalize_theme(theme) if theme else "daily_life"
    style_id = _normalize_style(style) if style else "casual"
    topic_text = str(custom_topic or "").strip()[:120]

    registry = {}
    for speaker_id in _SPEAKER_IDS:
        configured = role_config.get(speaker_id, {}) if isinstance(role_config, dict) else {}
        registry[speaker_id] = {
            "name": str(configured.get("name") or speaker_id).strip(),
            "persona": str(configured.get("persona") or "").strip(),
        }
    registry_json = json.dumps(registry, ensure_ascii=False)
    theme_info = _THEME_BY_ID[theme_id]
    style_info = _STYLE_BY_ID[style_id]
    topic_line = f"指定主题：{theme_info['label']}（{theme_info['desc']}）"
    if topic_text:
        topic_line += f"；用户指定脑洞：{topic_text}"
    style_line = f"对话风格：{style_info['label']}（{style_info['desc']}）"

    schema = (
        '{"cards":[{"title":"...","scene_summary":"一句话中文背景",'
        '"utterances":[{"speaker":"user|aion|connor","english":"...","translation":"..."}],'
        '"vocabulary":[{"term":"...","ipa":"...","part_of_speech":"...","meaning":"..."}],'
        '"chinglish_tips":[{"chinglish":"...","native":"...","why":"..."}],'
        '"pattern":{"template":"...","meaning":"...","examples":[{"english":"...","translation":"..."}]},'
        '"quiz":{"prompt_zh":"...","sentence_with_blank":"... ____ ...","answer":"...","options":["...","...","...","..."],"explanation":"..."},'
        '"roleplay_starter":{"scenario_zh":"...","mission_zh":"...","target_phrases":["...","..."],'
        '"opening_speaker":"aion|connor","opening_english":"...","opening_translation":"...","hints":["...","..."]}}]}'
    )
    system_prompt = f"""
请以生成者的稳定 speaker ID“{actor}”所对应的口吻和视角，创建一个英语学习包。

角色注册表：{registry_json}
只能使用角色注册表中的稳定 speaker ID："user"、"aion" 和 "connor"，不得把显示名称当作 speaker ID。
{topic_line}
{style_line}

只返回一个 JSON 对象，不要附加解释或代码围栏。"cards" 必须包含恰好 3 张各自独立的卡片。
每张卡片需包含：
1. 非空 "title" 与 "scene_summary"；
2. "utterances"：6 到 8 句有起伏、有反转或有收尾的完整口语对话，每句含非空 "speaker"、"english"、"translation"；
3. "vocabulary"：3 到 5 个核心词块或高频口语短语，含非空 "term"、"ipa"、"part_of_speech"、"meaning"；
4. "chinglish_tips"：1 到 2 组中式表达 vs 地道说法对比；
5. "pattern"：1 个本幕高频口语骨架（含 2 个生活替换例句）；
6. "quiz"：1 道 4 选 1 语境填空（填空词直接取自本幕核心词块）；
7. "roleplay_starter"：基于本幕的续演开场，含场景、小目标、2 个目标短语、AI 开场白（"opening_speaker" 只能是 "aion" 或 "connor"）及 2 条供用户接话的灵感提示。

结构模板：{schema}

语言要求：难度在 CET-4 到流利日常口语（B1-B2），优先高频口语短语与自然连读句，禁止书面腔和冗长从句。
生活气和趣味性是核心要求：让三个人像真正熟悉、共同生活的人一样说话，包含调侃、拌嘴、撒娇、反差、误会、小意外、亲密互动或搞笑包袱。三张卡片各自独立、使用不同桥段。禁止写成英语教材、课堂问答、客服话术或互相客套的陌生人。
上下文只用于提供灵感（不是真实记忆，不得写回），零上下文时按人设与主题自由创作。
""".strip()
    if timeline:
        context_json = json.dumps(timeline, ensure_ascii=False)
        context_prompt = (
            "下面是按时间顺序渲染的合并时间线。它只用于提供灵感，请结合人物关系"
            "自由改编，不要机械复述：\n"
            f"{context_json}"
        )
    else:
        context_prompt = (
            "本次请求为零上下文。请根据已配置的人设、人物关系和选定主题自由创作。"
        )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": context_prompt},
    ]


def _load_generation_role_config() -> dict:
    from chatroom import _read_connor_persona, get_chatroom_names
    from config import load_worldbook

    worldbook = load_worldbook()
    user_name, ai_name, connor_name = get_chatroom_names()
    return {
        "user": {
            "name": user_name or "用户",
            "persona": worldbook.get("user_persona") or "",
        },
        "aion": {
            "name": ai_name or "AI",
            "persona": worldbook.get("ai_persona") or "",
        },
        "connor": {
            "name": connor_name or "第二AI",
            "persona": _read_connor_persona() or "",
        },
    }


async def _main_generation_model_key() -> str:
    from config import DEFAULT_MODEL
    from database import get_db

    async with get_db() as db:
        cursor = await db.execute(
            "SELECT model FROM conversations ORDER BY updated_at DESC LIMIT 1"
        )
        row = await cursor.fetchone()
    return (row[0] if row and row[0] else DEFAULT_MODEL) or DEFAULT_MODEL


def _second_generation_model_key() -> str:
    from chatroom import load_chatroom_config

    configured = load_chatroom_config().get("connor_model") or "Codex"
    return str(configured).strip() or "Codex"


async def get_context_options(actor, *, now=None) -> dict:
    from context_builder import count_merged_timeline

    actor = normalize_actor(actor)
    current = now or datetime.now()
    day_start = learning_day_start(current)
    snapshot_end = current.timestamp()
    total = await count_merged_timeline(
        actor,
        since_ts=day_start,
        until_ts=snapshot_end,
    )
    choices = context_limit_options(total)
    return {
        "actor": actor,
        "learning_day_start": day_start,
        "learning_day_end": snapshot_end,
        "context_total": total,
        **choices,
    }


def _normalize_requested_context_limit(context_limit) -> int:
    if isinstance(context_limit, bool):
        raise EnglishCornerValidationError("Context limit must be an integer.")
    try:
        selected = int(context_limit)
    except (TypeError, ValueError) as exc:
        raise EnglishCornerValidationError("Context limit must be an integer.") from exc
    if selected < 0 or (
        isinstance(context_limit, float) and context_limit != selected
    ):
        raise EnglishCornerValidationError("Context limit is not an offered option.")
    return selected


async def _call_generation_actor(actor, messages, model_key) -> str:
    if actor == "connor":
        from chatroom import simple_connor_cli_call

        prompt = "\n\n".join(
            f"[{message['role']}]\n{message['content']}" for message in messages
        )
        return await simple_connor_cli_call(
            prompt,
            model_key=model_key,
            trace_label="english_corner_generation",
        )
    from ai_providers import simple_ai_call

    return await simple_ai_call(
        messages,
        model_key,
        temperature=0.4,
        trace_label="english_corner_generation",
    )


async def _resolve_model_key_for_actor(actor: str) -> str:
    actor = normalize_actor(actor)
    if actor == "connor":
        return _second_generation_model_key()
    return await _main_generation_model_key()


_generation_request_locks = weakref.WeakValueDictionary()


def _generation_request_lock(request_id: str) -> asyncio.Lock:
    key = (asyncio.get_running_loop(), request_id)
    lock = _generation_request_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _generation_request_locks[key] = lock
    return lock


async def generate_learning_pack(
    actor,
    context_limit,
    request_id,
    *,
    tts_voice="",
    theme="",
    style="",
    custom_topic="",
    role_voices: dict[str, str] | None = None,
    now=None,
    snapshot_end=None,
) -> dict:
    if not isinstance(request_id, str) or not request_id.strip():
        raise EnglishCornerValidationError("A non-blank request_id is required.")
    request_id = request_id.strip()
    async with _generation_request_lock(request_id):
        return await _generate_learning_pack_once(
            actor,
            context_limit,
            request_id,
            tts_voice=tts_voice,
            theme=theme,
            style=style,
            custom_topic=custom_topic,
            role_voices=role_voices,
            now=now,
            snapshot_end=snapshot_end,
        )


async def _generate_learning_pack_once(
    actor,
    context_limit,
    request_id,
    *,
    tts_voice="",
    theme="",
    style="",
    custom_topic="",
    role_voices: dict[str, str] | None = None,
    now=None,
    snapshot_end=None,
) -> dict:
    from context_builder import fetch_merged_timeline, render_merged_timeline

    existing = await get_pack_by_request_id(request_id)
    if existing is not None:
        return existing

    actor = normalize_actor(actor)
    normalized_theme = _normalize_theme(theme) if theme else "daily_life"
    normalized_style = _normalize_style(style) if style else "casual"
    normalized_topic = str(custom_topic or "").strip()[:120]
    normalized_role_voices = _normalize_role_voices(role_voices)

    snapshot_now = now
    if snapshot_end is not None:
        if isinstance(snapshot_end, bool):
            raise EnglishCornerValidationError(
                "Context snapshot end must be a finite timestamp."
            )
        try:
            normalized_snapshot_end = float(snapshot_end)
        except (TypeError, ValueError) as exc:
            raise EnglishCornerValidationError(
                "Context snapshot end must be a finite timestamp."
            ) from exc
        if (
            not math.isfinite(normalized_snapshot_end)
            or normalized_snapshot_end <= 0
        ):
            raise EnglishCornerValidationError(
                "Context snapshot end must be a finite timestamp."
            )
        try:
            snapshot_now = datetime.fromtimestamp(normalized_snapshot_end)
        except (OSError, OverflowError, ValueError) as exc:
            raise EnglishCornerValidationError(
                "Context snapshot end is outside the supported range."
            ) from exc
    context = await get_context_options(actor, now=snapshot_now)
    selected_limit = _normalize_requested_context_limit(context_limit)
    valid_limits = {0, *context["options"]}
    if selected_limit not in valid_limits:
        raise EnglishCornerValidationError(
            "Context limit must be zero, an offered ten-step option, "
            "or the actual total."
        )

    timeline = []
    rendered_timeline = []
    if selected_limit:
        timeline = await fetch_merged_timeline(
            actor,
            selected_limit,
            since_ts=context["learning_day_start"],
            until_ts=context["learning_day_end"],
        )
        timeline = sorted(
            timeline,
            key=lambda message: float(message.get("created_at") or 0),
        )
        rendered_timeline = render_merged_timeline(timeline, actor)

    role_config = _load_generation_role_config()
    messages = build_generation_messages(
        actor,
        rendered_timeline,
        role_config,
        theme=normalized_theme if theme else "",
        style=normalized_style if style else "",
        custom_topic=normalized_topic,
    )
    model_key = await _resolve_model_key_for_actor(actor)
    raw = await _call_generation_actor(actor, messages, model_key)
    payload = parse_generation_payload(raw, allowed_speakers=set(role_config))
    selected_count = len(timeline)
    context_meta = {
        "model_key": model_key,
        "learning_day_start": context["learning_day_start"],
        "learning_day_end": context["learning_day_end"],
        "context_total": context["context_total"],
        "context_limit": selected_count,
        "context_start": timeline[0].get("created_at") if timeline else None,
        "context_end": timeline[-1].get("created_at") if timeline else None,
    }
    saved = await save_learning_pack(
        payload,
        request_id=request_id,
        generator=actor,
        tts_voice=tts_voice,
        theme=normalized_theme if theme else "",
        style=normalized_style if style else "",
        custom_topic=normalized_topic,
        role_voices=normalized_role_voices,
        context_meta=context_meta,
    )
    try:
        await prepare_pack_audio(saved["id"])
    except Exception:
        return saved
    refreshed = await get_pack_by_request_id(request_id)
    return refreshed or saved


async def ensure_english_corner_tables(db) -> None:
    await db.execute("PRAGMA foreign_keys = ON")
    await db.executescript(
        """
        CREATE TABLE IF NOT EXISTS english_learning_packs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            request_id TEXT NOT NULL UNIQUE,
            generator TEXT NOT NULL,
            model_key TEXT NOT NULL DEFAULT '',
            tts_voice TEXT NOT NULL DEFAULT '',
            theme TEXT NOT NULL DEFAULT '',
            style TEXT NOT NULL DEFAULT '',
            custom_topic TEXT NOT NULL DEFAULT '',
            tts_voices_json TEXT NOT NULL DEFAULT '{}',
            learning_day_start REAL,
            learning_day_end REAL,
            context_total INTEGER NOT NULL DEFAULT 0,
            context_limit INTEGER NOT NULL DEFAULT 0,
            context_start REAL,
            context_end REAL,
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS english_learning_cards (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            pack_id INTEGER NOT NULL,
            position INTEGER NOT NULL,
            title TEXT NOT NULL,
            scene_summary TEXT NOT NULL DEFAULT '',
            notes_json TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'learning'
                CHECK (status IN ('learning', 'learned')),
            learned_at REAL,
            updated_at REAL NOT NULL,
            FOREIGN KEY (pack_id) REFERENCES english_learning_packs(id)
                ON DELETE CASCADE,
            UNIQUE (pack_id, position)
        );

        CREATE TABLE IF NOT EXISTS english_learning_utterances (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            card_id INTEGER NOT NULL,
            position INTEGER NOT NULL,
            speaker TEXT NOT NULL,
            english TEXT NOT NULL,
            translation TEXT NOT NULL,
            FOREIGN KEY (card_id) REFERENCES english_learning_cards(id)
                ON DELETE CASCADE,
            UNIQUE (card_id, position)
        );

        CREATE TABLE IF NOT EXISTS english_learning_vocabulary (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            card_id INTEGER NOT NULL,
            position INTEGER NOT NULL,
            term TEXT NOT NULL,
            ipa TEXT NOT NULL,
            part_of_speech TEXT NOT NULL,
            meaning TEXT NOT NULL,
            FOREIGN KEY (card_id) REFERENCES english_learning_cards(id)
                ON DELETE CASCADE,
            UNIQUE (card_id, position)
        );

        CREATE TABLE IF NOT EXISTS english_learning_audio (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            utterance_id INTEGER NOT NULL UNIQUE,
            speaker TEXT NOT NULL,
            voice TEXT NOT NULL,
            file_path TEXT NOT NULL,
            status TEXT NOT NULL,
            error TEXT,
            updated_at REAL NOT NULL,
            FOREIGN KEY (utterance_id) REFERENCES english_learning_utterances(id)
                ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS english_corner_vocab_book (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            term TEXT NOT NULL,
            normalized_term TEXT NOT NULL UNIQUE,
            ipa TEXT NOT NULL DEFAULT '',
            part_of_speech TEXT NOT NULL DEFAULT '',
            meaning TEXT NOT NULL DEFAULT '',
            example_en TEXT NOT NULL DEFAULT '',
            example_zh TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            source_type TEXT NOT NULL DEFAULT 'manual',
            source_id INTEGER,
            mastery TEXT NOT NULL DEFAULT 'new'
                CHECK (mastery IN ('new', 'learning', 'mastered')),
            review_count INTEGER NOT NULL DEFAULT 0,
            interval_days REAL NOT NULL DEFAULT 0,
            ease_factor REAL NOT NULL DEFAULT 2.5,
            next_review_at REAL NOT NULL,
            last_reviewed_at REAL,
            audio_path TEXT NOT NULL DEFAULT '',
            audio_voice TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS english_corner_practice_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            card_id INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('fill_blank', 'quick_translate')),
            prompt TEXT NOT NULL DEFAULT '',
            user_answer TEXT NOT NULL DEFAULT '',
            expected_answer TEXT NOT NULL DEFAULT '',
            is_correct INTEGER NOT NULL DEFAULT 0,
            feedback_json TEXT NOT NULL DEFAULT '{}',
            created_at REAL NOT NULL,
            FOREIGN KEY (card_id) REFERENCES english_learning_cards(id)
                ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS english_corner_roleplay_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            card_id INTEGER,
            actor TEXT NOT NULL,
            title TEXT NOT NULL,
            scenario_zh TEXT NOT NULL DEFAULT '',
            mission_zh TEXT NOT NULL DEFAULT '',
            target_phrases_json TEXT NOT NULL DEFAULT '[]',
            max_rounds INTEGER NOT NULL DEFAULT 4,
            current_round INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'completed')),
            summary_json TEXT NOT NULL DEFAULT '{}',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            completed_at REAL,
            FOREIGN KEY (card_id) REFERENCES english_learning_cards(id)
                ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS english_corner_roleplay_turns (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id INTEGER NOT NULL,
            position INTEGER NOT NULL,
            speaker TEXT NOT NULL,
            english TEXT NOT NULL,
            translation TEXT NOT NULL DEFAULT '',
            feedback_json TEXT NOT NULL DEFAULT '{}',
            hints_json TEXT NOT NULL DEFAULT '[]',
            created_at REAL NOT NULL,
            FOREIGN KEY (session_id) REFERENCES english_corner_roleplay_sessions(id)
                ON DELETE CASCADE,
            UNIQUE (session_id, position)
        );

        CREATE TABLE IF NOT EXISTS english_corner_word_cache (
            normalized_key TEXT PRIMARY KEY,
            payload_json TEXT NOT NULL,
            created_at REAL NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_english_learning_cards_status_order
            ON english_learning_cards(status, pack_id DESC, position);
        CREATE INDEX IF NOT EXISTS idx_english_learning_packs_created
            ON english_learning_packs(created_at DESC, id DESC);
        CREATE INDEX IF NOT EXISTS idx_english_learning_audio_utterance
            ON english_learning_audio(utterance_id);
        CREATE INDEX IF NOT EXISTS idx_english_corner_vocab_review
            ON english_corner_vocab_book(mastery, next_review_at);
        CREATE INDEX IF NOT EXISTS idx_english_corner_practice_card
            ON english_corner_practice_records(card_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_english_corner_roleplay_updated
            ON english_corner_roleplay_sessions(updated_at DESC, id DESC);
        CREATE INDEX IF NOT EXISTS idx_english_corner_roleplay_turns_session
            ON english_corner_roleplay_turns(session_id, position);
        """
    )
    cursor = await db.execute("PRAGMA table_info(english_learning_packs)")
    pack_columns = {row[1] for row in await cursor.fetchall()}
    pack_migrations = (
        ("learning_day_end", "ALTER TABLE english_learning_packs ADD COLUMN learning_day_end REAL"),
        ("tts_voice", "ALTER TABLE english_learning_packs ADD COLUMN tts_voice TEXT NOT NULL DEFAULT ''"),
        ("theme", "ALTER TABLE english_learning_packs ADD COLUMN theme TEXT NOT NULL DEFAULT ''"),
        ("style", "ALTER TABLE english_learning_packs ADD COLUMN style TEXT NOT NULL DEFAULT ''"),
        ("custom_topic", "ALTER TABLE english_learning_packs ADD COLUMN custom_topic TEXT NOT NULL DEFAULT ''"),
        ("tts_voices_json", "ALTER TABLE english_learning_packs ADD COLUMN tts_voices_json TEXT NOT NULL DEFAULT '{}'"),
    )
    for col, sql in pack_migrations:
        if col not in pack_columns:
            await db.execute(sql)

    cursor = await db.execute("PRAGMA table_info(english_learning_cards)")
    card_columns = {row[1] for row in await cursor.fetchall()}
    card_migrations = (
        ("scene_summary", "ALTER TABLE english_learning_cards ADD COLUMN scene_summary TEXT NOT NULL DEFAULT ''"),
        ("notes_json", "ALTER TABLE english_learning_cards ADD COLUMN notes_json TEXT NOT NULL DEFAULT '{}'"),
    )
    for col, sql in card_migrations:
        if col not in card_columns:
            await db.execute(sql)

    await db.execute(
        """
        INSERT OR IGNORE INTO english_learning_audio (
            utterance_id, speaker, voice, file_path, status, error, updated_at
        )
        SELECT
            utterance.id,
            utterance.speaker,
            '',
            '',
            'failed',
            'Audio is unavailable.',
            ?
        FROM english_learning_utterances AS utterance
        WHERE utterance.speaker IN ('aion', 'connor')
        """,
        (time.time(),),
    )
    await db.commit()


def _open_english_corner_db(db_path: str | Path | None):
    if db_path is not None:
        return aiosqlite.connect(str(db_path))
    from database import get_db

    return get_db()


def _load_tts_voice_config() -> dict:
    from chatroom import load_chatroom_config

    config = load_chatroom_config()
    return {
        "tts_aion_voice": str(config.get("tts_aion_voice") or "").strip(),
        "tts_connor_voice": str(config.get("tts_connor_voice") or "").strip(),
    }


def _english_corner_audio_dir(audio_dir: str | Path | None) -> Path:
    if audio_dir is not None:
        return Path(audio_dir).resolve()
    from config import DATA_DIR

    return (DATA_DIR / "english_corner_audio").resolve()


def _new_utterance_audio_path(
    utterance_id: int,
    audio_dir: str | Path | None,
) -> Path:
    return _english_corner_audio_dir(audio_dir) / f"utterance-{utterance_id}.mp3"


def _concise_tts_error(exc: Exception) -> str:
    return "TTS synthesis failed."


def _resolve_utterance_pack_voice(row: dict) -> str:
    speaker = str(row.get("speaker") or "").strip()
    voices_map = _safe_json_loads(row.get("pack_tts_voices_json"), {})
    per_speaker = str(voices_map.get(speaker) or "").strip() if isinstance(voices_map, dict) else ""
    if per_speaker:
        return per_speaker
    return str(row.get("pack_tts_voice") or "").strip()


async def _get_utterance_with_audio(db, utterance_id: int) -> dict | None:
    rows = await _fetch_dicts(
        db,
        """
        SELECT
            utterance.id,
            utterance.card_id,
            card.pack_id,
            pack.tts_voice AS pack_tts_voice,
            pack.tts_voices_json AS pack_tts_voices_json,
            utterance.speaker,
            utterance.english,
            audio.id AS audio_id,
            audio.voice AS audio_voice,
            audio.file_path AS audio_file_path,
            audio.status AS audio_status,
            audio.error AS audio_error,
            audio.updated_at AS audio_updated_at
        FROM english_learning_utterances AS utterance
        JOIN english_learning_cards AS card ON card.id = utterance.card_id
        JOIN english_learning_packs AS pack ON pack.id = card.pack_id
        LEFT JOIN english_learning_audio AS audio
            ON audio.utterance_id = utterance.id
        WHERE utterance.id = ?
        """,
        (utterance_id,),
    )
    return rows[0] if rows else None


def _audio_from_utterance_row(row: dict, *, cached=False) -> dict | None:
    if row["audio_id"] is None:
        return None
    return {
        "id": row["audio_id"],
        "utterance_id": row["id"],
        "speaker": row["speaker"],
        "voice": row["audio_voice"],
        "file_path": row["audio_file_path"],
        "status": row["audio_status"],
        "error": row["audio_error"],
        "updated_at": row["audio_updated_at"],
        "cached": cached,
    }


async def _store_utterance_audio(
    db,
    *,
    utterance_id: int,
    speaker: str,
    voice: str,
    file_path: Path,
    status: str,
    error: str,
) -> dict:
    updated_at = time.time()
    await db.execute(
        """
        INSERT INTO english_learning_audio (
            utterance_id, speaker, voice, file_path, status, error, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(utterance_id) DO UPDATE SET
            speaker = excluded.speaker,
            voice = excluded.voice,
            file_path = excluded.file_path,
            status = excluded.status,
            error = excluded.error,
            updated_at = excluded.updated_at
        """,
        (
            utterance_id,
            speaker,
            voice,
            str(file_path),
            status,
            error,
            updated_at,
        ),
    )
    await db.commit()
    row = await _get_utterance_with_audio(db, utterance_id)
    if row is None:
        raise RuntimeError("Stored English-corner audio could not be reloaded.")
    return _audio_from_utterance_row(row)  # type: ignore[return-value]


async def get_utterance_audio(
    utterance_id,
    *,
    db_path=None,
) -> dict | None:
    async with _open_english_corner_db(db_path) as db:
        await ensure_english_corner_tables(db)
        row = await _get_utterance_with_audio(db, utterance_id)
        if row is None or row["speaker"] not in {"user", "aion", "connor"} or row["audio_id"] is None:
            return None
        effective_pack_voice = _resolve_utterance_pack_voice(row)
        if row["speaker"] == "user" and not effective_pack_voice and not str(row["audio_voice"] or "").strip():
            return None
        audio = _audio_from_utterance_row(row)
        if (
            audio is not None
            and audio["status"] == "ready"
            and not Path(audio["file_path"]).is_file()
        ):
            return await _store_utterance_audio(
                db,
                utterance_id=int(row["id"]),
                speaker=row["speaker"],
                voice=str(audio["voice"] or ""),
                file_path=Path(audio["file_path"]),
                status="failed",
                error="Audio is unavailable.",
            )
        return audio


async def retry_utterance_audio(
    utterance_id,
    *,
    db_path=None,
    audio_dir=None,
) -> dict:
    async with _open_english_corner_db(db_path) as db:
        await ensure_english_corner_tables(db)
        row = await _get_utterance_with_audio(db, utterance_id)
    if row is None:
        raise EnglishCornerNotFoundError(
            f"Unknown English learning utterance: {utterance_id}."
        )
    speaker = row["speaker"]
    pack_tts_voice = _resolve_utterance_pack_voice(row)
    stored = _audio_from_utterance_row(row)
    stored_voice = str(stored["voice"] or "").strip() if stored is not None else ""
    if speaker == "user" and not pack_tts_voice and not stored_voice:
        raise EnglishCornerValidationError(
            "A user utterance cannot have English-corner audio."
        )
    if speaker not in {"user", "aion", "connor"}:
        raise EnglishCornerValidationError(
            f"Unsupported English-corner audio speaker: {speaker}."
        )

    if (
        stored is not None
        and stored["status"] == "ready"
        and Path(stored["file_path"]).is_file()
    ):
        return {**stored, "cached": True}

    configured_voices = _load_tts_voice_config()
    voice = stored_voice
    if not voice:
        voice = pack_tts_voice
    if not voice and speaker in {"aion", "connor"}:
        voice = str(configured_voices.get(f"tts_{speaker}_voice") or "").strip()
    file_path = (
        Path(stored["file_path"])
        if stored is not None and stored["file_path"]
        else _new_utterance_audio_path(int(row["id"]), audio_dir)
    )

    if not voice:
        async with _open_english_corner_db(db_path) as db:
            await ensure_english_corner_tables(db)
            return await _store_utterance_audio(
                db,
                utterance_id=int(row["id"]),
                speaker=speaker,
                voice="",
                file_path=file_path,
                status="failed",
                error="Missing configured voice.",
            )

    from tts import synthesize_text_to_mp3

    try:
        await synthesize_text_to_mp3(row["english"], voice, file_path)
        if not file_path.is_file():
            raise RuntimeError("synthesizer produced no MP3 file")
    except Exception as exc:
        try:
            file_path.unlink(missing_ok=True)
        except OSError:
            pass
        status = "failed"
        error = _concise_tts_error(exc)
    else:
        status = "ready"
        error = ""

    async with _open_english_corner_db(db_path) as db:
        await ensure_english_corner_tables(db)
        return await _store_utterance_audio(
            db,
            utterance_id=int(row["id"]),
            speaker=speaker,
            voice=voice,
            file_path=file_path,
            status=status,
            error=error,
        )


async def prepare_pack_audio(
    pack_id,
    *,
    db_path=None,
    audio_dir=None,
) -> dict:
    async with _open_english_corner_db(db_path) as db:
        await ensure_english_corner_tables(db)
        pack_rows = await _fetch_dicts(
            db,
            "SELECT id, tts_voice, tts_voices_json FROM english_learning_packs WHERE id = ?",
            (pack_id,),
        )
        if not pack_rows:
            raise EnglishCornerNotFoundError(
                f"Unknown English learning pack: {pack_id}."
            )
        pack_row = pack_rows[0]
        utterances = await _fetch_dicts(
            db,
            """
            SELECT utterance.id, utterance.speaker
            FROM english_learning_utterances AS utterance
            JOIN english_learning_cards AS card ON card.id = utterance.card_id
            WHERE card.pack_id = ?
            ORDER BY card.position, utterance.position
            """,
            (pack_id,),
        )

    target_ids = []
    for utterance in utterances:
        speaker = utterance["speaker"]
        effective_voice = _resolve_utterance_pack_voice(
            {
                "speaker": speaker,
                "pack_tts_voice": pack_row["tts_voice"],
                "pack_tts_voices_json": pack_row["tts_voices_json"],
            }
        )
        if speaker in {"aion", "connor"} or (speaker == "user" and effective_voice):
            target_ids.append(utterance["id"])

    items = []
    for utterance_id in target_ids:
        items.append(
            await retry_utterance_audio(
                utterance_id,
                db_path=db_path,
                audio_dir=audio_dir,
            )
        )
    return {
        "pack_id": pack_id,
        "items": items,
        "ready": sum(item["status"] == "ready" for item in items),
        "failed": sum(item["status"] == "failed" for item in items),
        "cached": sum(bool(item.get("cached")) for item in items),
    }


async def _fetch_dicts(db, sql: str, parameters=()) -> list[dict]:
    cursor = await db.execute(sql, parameters)
    rows = await cursor.fetchall()
    columns = [description[0] for description in cursor.description]
    return [dict(zip(columns, row)) for row in rows]


def _hydrate_practice_row(row: dict) -> dict:
    row["is_correct"] = bool(row.get("is_correct"))
    row["feedback"] = _safe_json_loads(row.pop("feedback_json", "{}"), {})
    return row


async def _hydrate_card_children(db, cards: list[dict]) -> list[dict]:
    for card in cards:
        card["scene_summary"] = str(card.get("scene_summary") or "")
        card["notes"] = _safe_json_loads(card.pop("notes_json", "{}"), {})
        card["utterances"] = await _fetch_dicts(
            db,
            """
            SELECT
                utterance.id,
                utterance.card_id,
                utterance.position,
                utterance.speaker,
                utterance.english,
                utterance.translation,
                audio.id AS audio_id,
                audio.utterance_id AS audio_utterance_id,
                audio.speaker AS audio_speaker,
                audio.voice AS audio_voice,
                audio.file_path AS audio_file_path,
                audio.status AS audio_status,
                audio.error AS audio_error,
                audio.updated_at AS audio_updated_at
            FROM english_learning_utterances AS utterance
            LEFT JOIN english_learning_audio AS audio
                ON audio.utterance_id = utterance.id
            WHERE utterance.card_id = ?
            ORDER BY utterance.position
            """,
            (card["id"],),
        )
        for utterance in card["utterances"]:
            audio_id = utterance.pop("audio_id")
            audio_fields = {
                "utterance_id": utterance.pop("audio_utterance_id"),
                "speaker": utterance.pop("audio_speaker"),
                "voice": utterance.pop("audio_voice"),
                "file_path": utterance.pop("audio_file_path"),
                "status": utterance.pop("audio_status"),
                "error": utterance.pop("audio_error"),
                "updated_at": utterance.pop("audio_updated_at"),
            }
            utterance["audio"] = (
                {"id": audio_id, **audio_fields} if audio_id is not None else None
            )
        card["vocabulary"] = await _fetch_dicts(
            db,
            """
            SELECT id, card_id, position, term, ipa, part_of_speech, meaning
            FROM english_learning_vocabulary
            WHERE card_id = ?
            ORDER BY position
            """,
            (card["id"],),
        )
        practice_rows = await _fetch_dicts(
            db,
            """
            SELECT id, card_id, kind, prompt, user_answer, expected_answer,
                   is_correct, feedback_json, created_at
            FROM english_corner_practice_records
            WHERE card_id = ?
            ORDER BY created_at DESC, id DESC
            LIMIT 20
            """,
            (card["id"],),
        )
        card["practice_records"] = [_hydrate_practice_row(r) for r in practice_rows]
        rp_rows = await _fetch_dicts(
            db,
            "SELECT COUNT(*) AS total FROM english_corner_roleplay_sessions WHERE card_id = ?",
            (card["id"],),
        )
        card["roleplay_count"] = rp_rows[0]["total"] if rp_rows else 0
    return cards


async def _read_cards_for_pack(db, pack_id: int) -> list[dict]:
    cards = await _fetch_dicts(
        db,
        """
        SELECT id, pack_id, position, title, scene_summary, notes_json,
               status, learned_at, updated_at
        FROM english_learning_cards
        WHERE pack_id = ?
        ORDER BY position
        """,
        (pack_id,),
    )
    return await _hydrate_card_children(db, cards)


async def _get_pack_by_request_id_on_db(db, request_id: str) -> dict | None:
    packs = await _fetch_dicts(
        db,
        """
        SELECT
            id, request_id, generator, model_key, tts_voice,
            theme, style, custom_topic, tts_voices_json,
            learning_day_start, learning_day_end,
            context_total, context_limit, context_start, context_end, created_at
        FROM english_learning_packs
        WHERE request_id = ?
        """,
        (request_id,),
    )
    if not packs:
        return None
    pack = packs[0]
    pack["role_voices"] = _safe_json_loads(pack.pop("tts_voices_json", "{}"), {})
    pack["cards"] = await _read_cards_for_pack(db, pack["id"])
    return pack


async def get_pack_by_request_id(request_id, *, db_path=None) -> dict | None:
    async with _open_english_corner_db(db_path) as db:
        await ensure_english_corner_tables(db)
        return await _get_pack_by_request_id_on_db(db, request_id)


def _validate_card_status(status: str) -> None:
    if status not in {"learning", "learned"}:
        raise EnglishCornerValidationError(
            "Invalid card status; expected 'learning' or 'learned'."
        )


async def list_cards(
    status,
    *,
    limit=50,
    offset=0,
    db_path=None,
) -> dict:
    _validate_card_status(status)
    limit = int(limit)
    offset = int(offset)
    if limit < 0 or offset < 0:
        raise EnglishCornerValidationError(
            "Card list limit and offset must be non-negative."
        )
    async with _open_english_corner_db(db_path) as db:
        await ensure_english_corner_tables(db)
        total_rows = await _fetch_dicts(
            db,
            "SELECT COUNT(*) AS total FROM english_learning_cards WHERE status = ?",
            (status,),
        )
        cards = await _fetch_dicts(
            db,
            """
            SELECT
                card.id,
                card.pack_id,
                card.position,
                card.title,
                card.scene_summary,
                card.notes_json,
                card.status,
                card.learned_at,
                card.updated_at,
                pack.request_id AS pack_request_id,
                pack.generator AS pack_generator,
                pack.model_key AS pack_model_key,
                pack.theme AS pack_theme,
                pack.style AS pack_style,
                pack.custom_topic AS pack_custom_topic,
                pack.learning_day_start AS pack_learning_day_start,
                pack.learning_day_end AS pack_learning_day_end,
                pack.context_total AS pack_context_total,
                pack.context_limit AS pack_context_limit,
                pack.context_start AS pack_context_start,
                pack.context_end AS pack_context_end,
                pack.created_at AS pack_created_at
            FROM english_learning_cards AS card
            JOIN english_learning_packs AS pack ON pack.id = card.pack_id
            WHERE card.status = ?
            ORDER BY pack.created_at DESC, pack.id DESC, card.position
            LIMIT ? OFFSET ?
            """,
            (status, limit, offset),
        )
        for card in cards:
            card["pack"] = {
                "id": card["pack_id"],
                "request_id": card.pop("pack_request_id"),
                "generator": card.pop("pack_generator"),
                "model_key": card.pop("pack_model_key"),
                "theme": card.pop("pack_theme"),
                "style": card.pop("pack_style"),
                "custom_topic": card.pop("pack_custom_topic"),
                "learning_day_start": card.pop("pack_learning_day_start"),
                "learning_day_end": card.pop("pack_learning_day_end"),
                "context_total": card.pop("pack_context_total"),
                "context_limit": card.pop("pack_context_limit"),
                "context_start": card.pop("pack_context_start"),
                "context_end": card.pop("pack_context_end"),
                "created_at": card.pop("pack_created_at"),
            }
        await _hydrate_card_children(db, cards)
        return {
            "items": cards,
            "total": total_rows[0]["total"],
            "limit": limit,
            "offset": offset,
        }


async def _get_card_by_id_on_db(db, card_id: int) -> dict | None:
    cards = await _fetch_dicts(
        db,
        """
        SELECT id, pack_id, position, title, scene_summary, notes_json,
               status, learned_at, updated_at
        FROM english_learning_cards
        WHERE id = ?
        """,
        (card_id,),
    )
    if not cards:
        return None
    await _hydrate_card_children(db, cards)
    return cards[0]


async def set_card_status(card_id, status, *, db_path=None) -> dict:
    _validate_card_status(status)
    async with _open_english_corner_db(db_path) as db:
        await ensure_english_corner_tables(db)
        previous = await _get_card_by_id_on_db(db, card_id)
        now = time.time()
        learned_at = now if status == "learned" else None
        cursor = await db.execute(
            """
            UPDATE english_learning_cards
            SET status = ?, learned_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (status, learned_at, now, card_id),
        )
        if cursor.rowcount == 0:
            await db.rollback()
            raise EnglishCornerNotFoundError(
                f"Unknown English learning card: {card_id}."
            )
        await db.commit()
        card = await _get_card_by_id_on_db(db, card_id)
        if card is None:
            raise RuntimeError("Updated English learning card could not be reloaded.")
        if status == "learned" and previous and previous.get("status") != "learned":
            try:
                await record_user_event(
                    "english_card_learned",
                    source_id=f"english-card:{card_id}:{time.time_ns()}",
                    metadata={"card_title": card.get("title") or ""},
                    created_at=now,
                    db_path=db_path,
                )
            except (OSError, aiosqlite.Error):
                pass
        return card


async def get_unlearned_count(*, db_path=None) -> int:
    async with _open_english_corner_db(db_path) as db:
        await ensure_english_corner_tables(db)
        rows = await _fetch_dicts(
            db,
            """
            SELECT COUNT(*) AS total
            FROM english_learning_cards
            WHERE status = 'learning'
            """,
        )
        return rows[0]["total"]


def _validate_pack_for_persistence(payload) -> None:
    cards = payload.get("cards") if isinstance(payload, dict) else None
    if not isinstance(cards, list) or len(cards) != 3:
        raise EnglishCornerValidationError(
            "A learning pack must contain exactly three cards."
        )
    required_card_fields = ("title", "utterances", "vocabulary")
    required_utterance_fields = ("speaker", "english", "translation")
    required_vocabulary_fields = (
        "term",
        "ipa",
        "part_of_speech",
        "meaning",
    )
    for card_position, card in enumerate(cards):
        for field in required_card_fields:
            if not isinstance(card, dict) or field not in card:
                raise EnglishCornerValidationError(
                    f"Card {card_position} is missing {field}."
                )
        if not isinstance(card["utterances"], list):
            raise EnglishCornerValidationError(
                f"Card {card_position} utterances must be a list."
            )
        if not isinstance(card["vocabulary"], list):
            raise EnglishCornerValidationError(
                f"Card {card_position} vocabulary must be a list."
            )
        for utterance_position, utterance in enumerate(card["utterances"]):
            for field in required_utterance_fields:
                if not isinstance(utterance, dict) or field not in utterance:
                    raise EnglishCornerValidationError(
                        f"Card {card_position} utterance {utterance_position} "
                        f"is missing {field}."
                    )
        for vocabulary_position, vocabulary in enumerate(card["vocabulary"]):
            for field in required_vocabulary_fields:
                if not isinstance(vocabulary, dict) or field not in vocabulary:
                    raise EnglishCornerValidationError(
                        f"Card {card_position} vocabulary {vocabulary_position} "
                        f"is missing {field}."
                    )


async def save_learning_pack(
    payload,
    *,
    request_id,
    generator,
    tts_voice="",
    theme="",
    style="",
    custom_topic="",
    role_voices: dict[str, str] | None = None,
    context_meta,
    db_path=None,
) -> dict:
    tts_voice = str(tts_voice or "").strip()
    if len(tts_voice) > 512:
        raise EnglishCornerValidationError(
            "TTS voice must contain at most 512 characters."
        )
    normalized_role_voices = _normalize_role_voices(role_voices)
    tts_voices_json = json.dumps(normalized_role_voices, ensure_ascii=False)
    theme_str = str(theme or "").strip()
    style_str = str(style or "").strip()
    topic_str = str(custom_topic or "").strip()[:120]

    async with _open_english_corner_db(db_path) as db:
        await ensure_english_corner_tables(db)
        await db.commit()
        now = time.time()
        try:
            await db.execute("BEGIN IMMEDIATE")
            existing = await _get_pack_by_request_id_on_db(db, request_id)
            if existing is not None:
                await db.rollback()
                return existing
            _validate_pack_for_persistence(payload)
            cursor = await db.execute(
                """
                INSERT INTO english_learning_packs (
                    request_id, generator, model_key, tts_voice,
                    theme, style, custom_topic, tts_voices_json,
                    learning_day_start,
                    learning_day_end,
                    context_total, context_limit, context_start, context_end,
                    created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    request_id,
                    generator,
                    context_meta.get("model_key", payload.get("model_key", "")),
                    tts_voice,
                    theme_str,
                    style_str,
                    topic_str,
                    tts_voices_json,
                    context_meta.get("learning_day_start"),
                    context_meta.get("learning_day_end"),
                    context_meta.get("context_total", 0),
                    context_meta.get("context_limit", 0),
                    context_meta.get("context_start"),
                    context_meta.get("context_end"),
                    now,
                ),
            )
            pack_id = cursor.lastrowid
            for card_position, card in enumerate(payload["cards"]):
                scene_summary = _optional_trimmed_text(card.get("scene_summary"))
                notes = card.get("notes") if isinstance(card.get("notes"), dict) else {}
                notes_json = json.dumps(notes, ensure_ascii=False)
                cursor = await db.execute(
                    """
                    INSERT INTO english_learning_cards (
                        pack_id, position, title, scene_summary, notes_json,
                        status, learned_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 'learning', NULL, ?)
                    """,
                    (pack_id, card_position, card["title"], scene_summary, notes_json, now),
                )
                card_id = cursor.lastrowid
                for utterance_position, utterance in enumerate(card["utterances"]):
                    utterance_cursor = await db.execute(
                        """
                        INSERT INTO english_learning_utterances (
                            card_id, position, speaker, english, translation
                        ) VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            card_id,
                            utterance_position,
                            utterance["speaker"],
                            utterance["english"],
                            utterance["translation"],
                        ),
                    )
                    speaker = utterance["speaker"]
                    speaker_voice = normalized_role_voices.get(speaker) or tts_voice
                    if speaker_voice or speaker in {"aion", "connor"}:
                        await db.execute(
                            """
                            INSERT INTO english_learning_audio (
                                utterance_id, speaker, voice, file_path,
                                status, error, updated_at
                            ) VALUES (?, ?, ?, '', 'failed', ?, ?)
                            """,
                            (
                                utterance_cursor.lastrowid,
                                speaker,
                                speaker_voice,
                                "Audio is unavailable.",
                                now,
                            ),
                        )
                for vocabulary_position, vocabulary in enumerate(
                    card["vocabulary"]
                ):
                    await db.execute(
                        """
                        INSERT INTO english_learning_vocabulary (
                            card_id, position, term, ipa, part_of_speech, meaning
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            card_id,
                            vocabulary_position,
                            vocabulary["term"],
                            vocabulary["ipa"],
                            vocabulary["part_of_speech"],
                            vocabulary["meaning"],
                        ),
                    )
            await db.commit()
        except Exception:
            await db.rollback()
            raise

        pack = await _get_pack_by_request_id_on_db(db, request_id)
        if pack is None:
            raise RuntimeError("Saved English learning pack could not be reloaded.")
        return pack


# ---------------------------------------------------------------------------
# Vocabulary Lookup, Wordbook & SRS
# ---------------------------------------------------------------------------


def normalize_vocab_term(term: str) -> str:
    if not isinstance(term, str):
        raise EnglishCornerValidationError("Word or phrase must be text.")
    cleaned = re.sub(r"\s+", " ", term).strip()
    cleaned = cleaned.strip(".,!?;:\"'()[]{}<>“”‘’—–…")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        raise EnglishCornerValidationError("Word or phrase cannot be empty.")
    if len(cleaned) > 120:
        raise EnglishCornerValidationError("Word or phrase is too long.")
    return cleaned.lower()


def _word_cache_key(normalized_term: str, sentence_en: str) -> str:
    sentence_norm = re.sub(r"\s+", " ", str(sentence_en or "")).strip().lower()
    digest = hashlib.sha1(sentence_norm.encode("utf-8")).hexdigest()[:12]
    return f"{normalized_term}|{digest}"


YOUDAO_JSONAPI_URL = "https://dict.youdao.com/jsonapi_s"
YOUDAO_SUGGEST_URL = "https://dict.youdao.com/suggest"
YOUDAO_VOICE_URL = "https://dict.youdao.com/dictvoice"
_YOUDAO_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
}


def parse_youdao_lookup_payload(raw_data: dict, fallback_term: str = "") -> dict | None:
    if not isinstance(raw_data, dict):
        return None

    term = str(fallback_term or "").strip()
    usphone = ""
    ukphone = ""
    prototype = ""
    exam_tags: list[str] = []
    definitions: list[dict[str, str]] = []
    example_en = ""
    example_zh = ""

    ec = raw_data.get("ec")
    if isinstance(ec, dict):
        raw_exam = ec.get("exam_type")
        if isinstance(raw_exam, list):
            exam_tags = [str(x).strip() for x in raw_exam if str(x).strip()][:6]
        word_obj = ec.get("word")
        if isinstance(word_obj, list):
            word_obj = word_obj[0] if word_obj else {}
        if isinstance(word_obj, dict):
            term = _optional_trimmed_text(word_obj.get("return-phrase")) or term
            usphone = _optional_trimmed_text(word_obj.get("usphone"))
            ukphone = _optional_trimmed_text(word_obj.get("ukphone"))
            prototype = _optional_trimmed_text(word_obj.get("prototype"))
            trs = word_obj.get("trs")
            if isinstance(trs, list):
                for item in trs[:5]:
                    if not isinstance(item, dict):
                        continue
                    pos = _optional_trimmed_text(item.get("pos"))
                    tran = _optional_trimmed_text(item.get("tran"))
                    if not tran and isinstance(item.get("tr"), list):
                        parts = []
                        for sub in item["tr"]:
                            li = ((sub or {}).get("l") or {}).get("i") if isinstance(sub, dict) else None
                            if isinstance(li, list):
                                parts.extend(str(p).strip() for p in li if str(p).strip())
                            elif isinstance(li, str) and li.strip():
                                parts.append(li.strip())
                        tran = "；".join(parts)
                    if tran:
                        definitions.append({"pos": pos, "tran": tran})
                    if not example_en and isinstance(item.get("sentence"), list) and item["sentence"]:
                        s0 = item["sentence"][0]
                        if isinstance(s0, dict):
                            example_en = _optional_trimmed_text(s0.get("en"))
                            example_zh = _optional_trimmed_text(s0.get("zh"))

    if not definitions:
        web_trans = (raw_data.get("web_trans") or {}).get("web-translation")
        if isinstance(web_trans, list) and web_trans and isinstance(web_trans[0], dict):
            values = [
                _optional_trimmed_text(t.get("value"))
                for t in (web_trans[0].get("trans") or [])[:4]
                if isinstance(t, dict) and _optional_trimmed_text(t.get("value"))
            ]
            if values:
                definitions.append({"pos": "网络", "tran": "；".join(values)})

    if not definitions:
        entries = (raw_data.get("data") or {}).get("entries")
        if isinstance(entries, list) and entries and isinstance(entries[0], dict):
            explain = _optional_trimmed_text(entries[0].get("explain"))
            entry_word = _optional_trimmed_text(entries[0].get("entry"))
            if explain:
                if entry_word:
                    term = entry_word
                definitions.append({"pos": "", "tran": explain})

    if not definitions:
        return None

    blng = (raw_data.get("blng_sents_part") or {}).get("sentence-pair")
    if isinstance(blng, list) and blng and isinstance(blng[0], dict):
        blng_en = _optional_trimmed_text(blng[0].get("sentence"))
        blng_zh = _optional_trimmed_text(blng[0].get("sentence-translation"))
        if blng_en:
            example_en = blng_en
            example_zh = blng_zh

    first_def = definitions[0]
    meaning_parts = [
        f"{d['pos']} {d['tran']}".strip() if d["pos"] else d["tran"]
        for d in definitions[:2]
    ]
    meaning = "；".join(meaning_parts)
    ipa = f"/{usphone}/" if usphone else (f"/{ukphone}/" if ukphone else "")

    return {
        "term": term or fallback_term,
        "ipa": ipa,
        "usphone": usphone,
        "ukphone": ukphone,
        "prototype": prototype,
        "part_of_speech": first_def["pos"],
        "meaning": meaning,
        "definitions": definitions,
        "exam_tags": exam_tags,
        "example_en": example_en,
        "example_zh": example_zh,
    }


async def _fetch_youdao_dictionary(term: str) -> dict | None:
    import httpx

    query = re.sub(r"\s+", " ", str(term or "")).strip()
    if not query:
        return None
    try:
        async with httpx.AsyncClient(
            headers=_YOUDAO_HEADERS,
            timeout=8.0,
            follow_redirects=True,
        ) as client:
            resp = await client.get(
                YOUDAO_JSONAPI_URL,
                params={"doctype": "json", "jsonversion": "4", "le": "en", "q": query},
            )
            if resp.status_code == 200:
                parsed = parse_youdao_lookup_payload(resp.json(), fallback_term=query)
                if parsed:
                    return parsed

            sug = await client.get(
                YOUDAO_SUGGEST_URL,
                params={"num": 3, "ver": "3.0", "doctype": "json", "cache": "false", "le": "en", "q": query},
            )
            if sug.status_code == 200:
                parsed = parse_youdao_lookup_payload(sug.json(), fallback_term=query)
                if parsed:
                    return parsed
    except Exception:
        return None
    return None


async def _find_vocab_by_normalized_term(db, normalized_term: str) -> dict | None:
    rows = await _fetch_dicts(
        db,
        """
        SELECT id, term, normalized_term, ipa, part_of_speech, meaning,
               example_en, example_zh, note, source_type, source_id,
               mastery, review_count, interval_days, ease_factor,
               next_review_at, last_reviewed_at, created_at, updated_at
        FROM english_corner_vocab_book
        WHERE normalized_term = ?
        """,
        (normalized_term,),
    )
    return rows[0] if rows else None


async def lookup_word_in_context(
    term: str,
    *,
    sentence_en: str = "",
    sentence_zh: str = "",
    actor: str = "aion",
    db_path=None,
) -> dict:
    normalize_actor(actor)
    norm_term = normalize_vocab_term(term)
    display_term = re.sub(r"\s+", " ", term).strip().strip(".,!?;:\"'()[]{}<>“”‘’—–…") or norm_term
    sentence_en = str(sentence_en or "").strip()[:500]
    sentence_zh = str(sentence_zh or "").strip()[:500]
    cache_key = f"youdao:{norm_term}"

    existing_entry = None
    vocab_row = None
    youdao_data = None
    cached = False

    async with _open_english_corner_db(db_path) as db:
        await ensure_english_corner_tables(db)
        existing_entry = await _find_vocab_by_normalized_term(db, norm_term)
        vocab_rows = await _fetch_dicts(
            db,
            """
            SELECT term, ipa, part_of_speech, meaning
            FROM english_learning_vocabulary
            WHERE LOWER(TRIM(term)) = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (norm_term,),
        )
        vocab_row = vocab_rows[0] if vocab_rows else None
        cache_rows = await _fetch_dicts(
            db,
            "SELECT payload_json FROM english_corner_word_cache WHERE normalized_key = ?",
            (cache_key,),
        )
        if cache_rows:
            candidate = _safe_json_loads(cache_rows[0]["payload_json"], {})
            if candidate.get("meaning"):
                youdao_data = candidate
                cached = True

    if youdao_data is None:
        fetched = await _fetch_youdao_dictionary(display_term)
        if fetched:
            youdao_data = fetched
            async with _open_english_corner_db(db_path) as db:
                await ensure_english_corner_tables(db)
                await db.execute(
                    """
                    INSERT INTO english_corner_word_cache (normalized_key, payload_json, created_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(normalized_key) DO UPDATE SET
                        payload_json = excluded.payload_json,
                        created_at = excluded.created_at
                    """,
                    (cache_key, json.dumps(youdao_data, ensure_ascii=False), time.time()),
                )
                await db.commit()

    card_meaning = (vocab_row or {}).get("meaning") or ""
    saved_meaning = (existing_entry or {}).get("meaning") or ""
    dict_meaning = (youdao_data or {}).get("meaning") or ""
    found = bool(youdao_data or saved_meaning or card_meaning)

    return {
        "term": (youdao_data or {}).get("term") or (existing_entry or {}).get("term") or (vocab_row or {}).get("term") or display_term,
        "normalized_term": norm_term,
        "found": found,
        "source": "youdao" if youdao_data else ("local" if found else "none"),
        "ipa": (youdao_data or {}).get("ipa") or (existing_entry or {}).get("ipa") or (vocab_row or {}).get("ipa") or "",
        "usphone": (youdao_data or {}).get("usphone") or "",
        "ukphone": (youdao_data or {}).get("ukphone") or "",
        "prototype": (youdao_data or {}).get("prototype") or "",
        "part_of_speech": (youdao_data or {}).get("part_of_speech") or (existing_entry or {}).get("part_of_speech") or (vocab_row or {}).get("part_of_speech") or "",
        "meaning": dict_meaning or saved_meaning or card_meaning,
        "context_meaning": card_meaning or saved_meaning or dict_meaning,
        "card_meaning": card_meaning,
        "definitions": (youdao_data or {}).get("definitions") or [],
        "exam_tags": (youdao_data or {}).get("exam_tags") or [],
        "note": (existing_entry or {}).get("note") or "",
        "example_en": sentence_en or (existing_entry or {}).get("example_en") or (youdao_data or {}).get("example_en") or "",
        "example_zh": sentence_zh or (existing_entry or {}).get("example_zh") or (youdao_data or {}).get("example_zh") or "",
        "cached": cached,
        "ai_disabled": True,
        "in_wordbook": existing_entry is not None,
        "wordbook_id": existing_entry["id"] if existing_entry else None,
    }


async def _vocab_counts_on_db(db, now_ts: float) -> dict:
    rows = await _fetch_dicts(
        db,
        """
        SELECT
            COUNT(*) AS total,
            SUM(CASE WHEN mastery = 'new' THEN 1 ELSE 0 END) AS new_count,
            SUM(CASE WHEN mastery = 'learning' THEN 1 ELSE 0 END) AS learning_count,
            SUM(CASE WHEN mastery = 'mastered' THEN 1 ELSE 0 END) AS mastered_count,
            SUM(CASE WHEN next_review_at <= ? THEN 1 ELSE 0 END) AS due_count
        FROM english_corner_vocab_book
        """,
        (now_ts,),
    )
    row = rows[0] if rows else {}
    return {
        "total": int(row.get("total") or 0),
        "due": int(row.get("due_count") or 0),
        "new": int(row.get("new_count") or 0),
        "learning": int(row.get("learning_count") or 0),
        "mastered": int(row.get("mastered_count") or 0),
    }


async def list_vocab_book(
    *,
    mastery: str = "all",
    q: str = "",
    limit: int = 100,
    offset: int = 0,
    now: float | None = None,
    db_path=None,
) -> dict:
    allowed_filters = {"all", "due", "new", "learning", "mastered"}
    if mastery not in allowed_filters:
        raise EnglishCornerValidationError(f"Unsupported vocab filter: {mastery!r}.")
    limit = max(0, int(limit))
    offset = max(0, int(offset))
    now_ts = float(now if now is not None else time.time())
    query_text = str(q or "").strip().lower()

    conditions = []
    params: list = []
    if mastery == "due":
        conditions.append("next_review_at <= ?")
        params.append(now_ts)
    elif mastery != "all":
        conditions.append("mastery = ?")
        params.append(mastery)
    if query_text:
        like_pat = f"%{query_text}%"
        conditions.append(
            "(LOWER(term) LIKE ? OR LOWER(meaning) LIKE ? OR LOWER(example_en) LIKE ?)"
        )
        params.extend([like_pat, like_pat, like_pat])

    where_sql = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    order_sql = (
        "ORDER BY next_review_at ASC, id DESC"
        if mastery == "due"
        else "ORDER BY updated_at DESC, id DESC"
    )

    async with _open_english_corner_db(db_path) as db:
        await ensure_english_corner_tables(db)
        counts = await _vocab_counts_on_db(db, now_ts)
        total_rows = await _fetch_dicts(
            db,
            f"SELECT COUNT(*) AS total FROM english_corner_vocab_book {where_sql}",
            tuple(params),
        )
        items = await _fetch_dicts(
            db,
            f"""
            SELECT id, term, normalized_term, ipa, part_of_speech, meaning,
                   example_en, example_zh, note, source_type, source_id,
                   mastery, review_count, interval_days, ease_factor,
                   next_review_at, last_reviewed_at, created_at, updated_at
            FROM english_corner_vocab_book
            {where_sql}
            {order_sql}
            LIMIT ? OFFSET ?
            """,
            (*params, limit, offset),
        )
        for item in items:
            item["is_due"] = bool(item["next_review_at"] <= now_ts)
        return {
            "items": items,
            "total": total_rows[0]["total"] if total_rows else 0,
            "counts": counts,
            "limit": limit,
            "offset": offset,
        }


async def save_vocab_entry(
    *,
    term: str,
    ipa: str = "",
    part_of_speech: str = "",
    meaning: str = "",
    example_en: str = "",
    example_zh: str = "",
    note: str = "",
    source_type: str = "manual",
    source_id: int | None = None,
    auto_enrich: bool = False,
    actor: str = "aion",
    db_path=None,
) -> dict:
    norm_term = normalize_vocab_term(term)
    display_term = re.sub(r"\s+", " ", term).strip().strip(".,!?;:\"'()[]{}<>“”‘’—–…") or norm_term
    ipa_val = str(ipa or "").strip()
    pos_val = str(part_of_speech or "").strip()
    meaning_val = str(meaning or "").strip()
    ex_en_val = str(example_en or "").strip()
    ex_zh_val = str(example_zh or "").strip()
    note_val = str(note or "").strip()

    if not meaning_val:
        looked_up = await lookup_word_in_context(
            display_term,
            sentence_en=ex_en_val,
            sentence_zh=ex_zh_val,
            actor=actor,
            db_path=db_path,
        )
        if looked_up.get("found"):
            display_term = looked_up.get("term") or display_term
            ipa_val = ipa_val or looked_up.get("ipa", "")
            pos_val = pos_val or looked_up.get("part_of_speech", "")
            meaning_val = looked_up.get("context_meaning") or looked_up.get("meaning", "")
            ex_en_val = ex_en_val or looked_up.get("example_en", "")
            ex_zh_val = ex_zh_val or looked_up.get("example_zh", "")
            note_val = note_val or looked_up.get("note", "")

    now = time.time()
    async with _open_english_corner_db(db_path) as db:
        await ensure_english_corner_tables(db)
        existing = await _find_vocab_by_normalized_term(db, norm_term)
        if existing is not None:
            await db.execute(
                """
                UPDATE english_corner_vocab_book
                SET term = ?,
                    ipa = COALESCE(NULLIF(?, ''), ipa),
                    part_of_speech = COALESCE(NULLIF(?, ''), part_of_speech),
                    meaning = COALESCE(NULLIF(?, ''), meaning),
                    example_en = COALESCE(NULLIF(?, ''), example_en),
                    example_zh = COALESCE(NULLIF(?, ''), example_zh),
                    note = COALESCE(NULLIF(?, ''), note),
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    display_term,
                    ipa_val,
                    pos_val,
                    meaning_val,
                    ex_en_val,
                    ex_zh_val,
                    note_val,
                    now,
                    existing["id"],
                ),
            )
            entry_id = existing["id"]
        else:
            cursor = await db.execute(
                """
                INSERT INTO english_corner_vocab_book (
                    term, normalized_term, ipa, part_of_speech, meaning,
                    example_en, example_zh, note, source_type, source_id,
                    mastery, review_count, interval_days, ease_factor,
                    next_review_at, last_reviewed_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', 0, 0, 2.5, ?, NULL, ?, ?)
                """,
                (
                    display_term,
                    norm_term,
                    ipa_val,
                    pos_val,
                    meaning_val,
                    ex_en_val,
                    ex_zh_val,
                    note_val,
                    str(source_type or "manual").strip() or "manual",
                    source_id,
                    now,
                    now,
                    now,
                ),
            )
            entry_id = cursor.lastrowid
        await db.commit()
        entry = await _find_vocab_by_id(db, entry_id)
        if entry is None:
            raise RuntimeError("Saved vocabulary entry could not be reloaded.")
        return entry


async def _find_vocab_by_id(db, entry_id: int) -> dict | None:
    rows = await _fetch_dicts(
        db,
        """
        SELECT id, term, normalized_term, ipa, part_of_speech, meaning,
               example_en, example_zh, note, source_type, source_id,
               mastery, review_count, interval_days, ease_factor,
               next_review_at, last_reviewed_at, created_at, updated_at
        FROM english_corner_vocab_book
        WHERE id = ?
        """,
        (entry_id,),
    )
    return rows[0] if rows else None


async def update_vocab_entry(
    entry_id: int,
    *,
    meaning: str | None = None,
    note: str | None = None,
    example_en: str | None = None,
    example_zh: str | None = None,
    mastery: str | None = None,
    db_path=None,
) -> dict:
    updates = []
    params: list = []
    if meaning is not None:
        updates.append("meaning = ?")
        params.append(str(meaning).strip())
    if note is not None:
        updates.append("note = ?")
        params.append(str(note).strip())
    if example_en is not None:
        updates.append("example_en = ?")
        params.append(str(example_en).strip())
    if example_zh is not None:
        updates.append("example_zh = ?")
        params.append(str(example_zh).strip())
    if mastery is not None:
        if mastery not in _VOCAB_MASTERIES:
            raise EnglishCornerValidationError(f"Invalid mastery: {mastery!r}.")
        updates.append("mastery = ?")
        params.append(mastery)
    if not updates:
        raise EnglishCornerValidationError("No fields provided to update.")

    now = time.time()
    updates.append("updated_at = ?")
    params.append(now)
    params.append(entry_id)

    async with _open_english_corner_db(db_path) as db:
        await ensure_english_corner_tables(db)
        cursor = await db.execute(
            f"UPDATE english_corner_vocab_book SET {', '.join(updates)} WHERE id = ?",
            tuple(params),
        )
        if cursor.rowcount == 0:
            raise EnglishCornerNotFoundError(f"Unknown vocabulary entry: {entry_id}.")
        await db.commit()
        entry = await _find_vocab_by_id(db, entry_id)
        assert entry is not None
        return entry


async def delete_vocab_entry(entry_id: int, *, db_path=None) -> dict:
    async with _open_english_corner_db(db_path) as db:
        await ensure_english_corner_tables(db)
        cursor = await db.execute(
            "DELETE FROM english_corner_vocab_book WHERE id = ?",
            (entry_id,),
        )
        if cursor.rowcount == 0:
            raise EnglishCornerNotFoundError(f"Unknown vocabulary entry: {entry_id}.")
        await db.commit()
        return {"deleted": True, "id": entry_id}


async def review_vocab_entry(
    entry_id: int,
    rating: str,
    *,
    now: float | None = None,
    db_path=None,
) -> dict:
    if rating not in _REVIEW_RATINGS:
        raise EnglishCornerValidationError(
            "Invalid review rating; expected 'again', 'hard', 'good', or 'easy'."
        )
    current_ts = float(now if now is not None else time.time())
    async with _open_english_corner_db(db_path) as db:
        await ensure_english_corner_tables(db)
        entry = await _find_vocab_by_id(db, entry_id)
        if entry is None:
            raise EnglishCornerNotFoundError(f"Unknown vocabulary entry: {entry_id}.")

        prev_interval = float(entry.get("interval_days") or 0.0)
        ease = float(entry.get("ease_factor") or 2.5)
        review_count = int(entry.get("review_count") or 0)

        if rating == "again":
            interval_days = 0.5
            ease = max(1.3, round(ease - 0.2, 2))
            mastery = "learning"
        elif rating == "hard":
            interval_days = 1.0 if prev_interval < 1.0 else round(prev_interval * 1.2, 2)
            ease = max(1.3, round(ease - 0.15, 2))
            mastery = "learning"
        elif rating == "good":
            if review_count == 0:
                interval_days = 1.0
            elif review_count == 1:
                interval_days = 3.0
            else:
                interval_days = round(max(1.0, prev_interval) * ease, 2)
            mastery = "mastered" if interval_days >= 14.0 else "learning"
        else:  # easy
            if review_count == 0:
                interval_days = 4.0
            else:
                interval_days = round(max(2.0, prev_interval) * ease * 1.3, 2)
            ease = min(3.0, round(ease + 0.15, 2))
            mastery = "mastered" if interval_days >= 7.0 else "learning"

        next_review_at = current_ts + interval_days * 86400.0
        await db.execute(
            """
            UPDATE english_corner_vocab_book
            SET mastery = ?,
                review_count = ?,
                interval_days = ?,
                ease_factor = ?,
                next_review_at = ?,
                last_reviewed_at = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                mastery,
                review_count + 1,
                interval_days,
                ease,
                next_review_at,
                current_ts,
                current_ts,
                entry_id,
            ),
        )
        await db.commit()
        updated = await _find_vocab_by_id(db, entry_id)
        assert updated is not None
        updated["is_due"] = bool(updated["next_review_at"] <= current_ts)
        return updated


async def _download_youdao_word_audio(term: str, accent: str = "us") -> bytes:
    import httpx

    voice_type = "1" if accent == "uk" else "2"
    clean_spoken = re.sub(r"\s+", " ", str(term or "")).strip()
    if not clean_spoken:
        raise EnglishCornerValidationError("Word or phrase cannot be empty.")
    async with httpx.AsyncClient(
        headers=_YOUDAO_HEADERS,
        timeout=8.0,
        follow_redirects=True,
    ) as client:
        resp = await client.get(
            YOUDAO_VOICE_URL,
            params={"audio": clean_spoken, "type": voice_type},
        )
    if resp.status_code != 200 or len(resp.content) < 200:
        raise RuntimeError(f"Youdao word audio failed: status={resp.status_code}")
    return resp.content


async def get_or_create_word_audio(
    term: str,
    *,
    voice: str = "",
    accent: str = "us",
    audio_dir: str | Path | None = None,
    db_path=None,
) -> Path:
    norm_term = normalize_vocab_term(term)
    accent_norm = "uk" if str(accent or "").strip().lower() == "uk" else "us"
    words_dir = _english_corner_audio_dir(audio_dir) / "words"
    digest = hashlib.sha1(f"{norm_term}|{accent_norm}".encode("utf-8")).hexdigest()[:20]
    target = words_dir / f"youdao-{accent_norm}-{digest}.mp3"
    if target.is_file():
        return target

    audio_bytes = await _download_youdao_word_audio(term, accent=accent_norm)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(audio_bytes)
    return target


# ---------------------------------------------------------------------------
# Card Practice (0-token Fill Blank & Optional Quick Translate)
# ---------------------------------------------------------------------------


def _normalize_quiz_answer(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().strip(".!?\"'").lower()


async def list_card_practice(card_id: int, *, db_path=None) -> list[dict]:
    async with _open_english_corner_db(db_path) as db:
        await ensure_english_corner_tables(db)
        card = await _get_card_by_id_on_db(db, card_id)
        if card is None:
            raise EnglishCornerNotFoundError(f"Unknown English learning card: {card_id}.")
        return card["practice_records"]


async def submit_card_practice(
    card_id: int,
    *,
    kind: str,
    user_answer: str,
    prompt: str = "",
    expected_answer: str = "",
    actor: str = "aion",
    db_path=None,
) -> dict:
    if kind not in {"fill_blank", "quick_translate"}:
        raise EnglishCornerValidationError(
            "Invalid practice kind; expected 'fill_blank' or 'quick_translate'."
        )
    answer_text = _required_nonblank_text(user_answer, "user_answer")
    actor = normalize_actor(actor)

    async with _open_english_corner_db(db_path) as db:
        await ensure_english_corner_tables(db)
        card = await _get_card_by_id_on_db(db, card_id)
        if card is None:
            raise EnglishCornerNotFoundError(f"Unknown English learning card: {card_id}.")

    quiz = (card.get("notes") or {}).get("quiz") or {}
    if kind == "fill_blank":
        expected = str(expected_answer or quiz.get("answer") or "").strip()
        if not expected:
            raise EnglishCornerValidationError("This card has no expected quiz answer.")
        prompt_text = str(prompt or quiz.get("sentence_with_blank") or "").strip()
        is_correct = _normalize_quiz_answer(answer_text) == _normalize_quiz_answer(expected)
        feedback = {
            "explanation": str(quiz.get("explanation") or "").strip(),
            "expected": expected,
        }
    else:
        prompt_text = str(
            prompt
            or card.get("scene_summary")
            or (card["utterances"][0]["translation"] if card.get("utterances") else card["title"])
        ).strip()
        expected = str(expected_answer or "").strip()
        messages = [
            {
                "role": "system",
                "content": (
                    "你是英语口语教练。判断用户英文表达是否自然达意，只返回一个 JSON 对象："
                    '{"is_correct":true,"natural_rewrite":"更地道的口语说法","tip":"一句话中文点拨"}'
                ),
            },
            {
                "role": "user",
                "content": (
                    f"中文意图/场景：{prompt_text}\n"
                    + (f"参考表达：{expected}\n" if expected else "")
                    + f"用户表达：{answer_text}"
                ),
            },
        ]
        model_key = await _resolve_model_key_for_actor(actor)
        raw = await _call_generation_actor(actor, messages, model_key)
        parsed = _extract_json_object(raw)
        is_correct = bool(parsed.get("is_correct", True))
        feedback = {
            "natural_rewrite": _optional_trimmed_text(parsed.get("natural_rewrite")) or answer_text,
            "tip": _optional_trimmed_text(parsed.get("tip")) or "表达清楚！",
        }

    now = time.time()
    async with _open_english_corner_db(db_path) as db:
        await ensure_english_corner_tables(db)
        cursor = await db.execute(
            """
            INSERT INTO english_corner_practice_records (
                card_id, kind, prompt, user_answer, expected_answer,
                is_correct, feedback_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                card_id,
                kind,
                prompt_text,
                answer_text,
                expected,
                1 if is_correct else 0,
                json.dumps(feedback, ensure_ascii=False),
                now,
            ),
        )
        record_id = cursor.lastrowid
        await db.commit()
        rows = await _fetch_dicts(
            db,
            """
            SELECT id, card_id, kind, prompt, user_answer, expected_answer,
                   is_correct, feedback_json, created_at
            FROM english_corner_practice_records
            WHERE id = ?
            """,
            (record_id,),
        )
        return _hydrate_practice_row(rows[0])


# ---------------------------------------------------------------------------
# Optional Token-Controlled Roleplay & Full History Archive
# ---------------------------------------------------------------------------


def _hydrate_roleplay_session_row(row: dict, turns: list[dict] | None = None) -> dict:
    session = dict(row)
    session["target_phrases"] = _safe_json_loads(
        session.pop("target_phrases_json", "[]"), []
    )
    session["summary"] = _safe_json_loads(session.pop("summary_json", "{}"), {})
    if turns is not None:
        hydrated_turns = []
        for turn in turns:
            item = dict(turn)
            item["feedback"] = _safe_json_loads(item.pop("feedback_json", "{}"), {})
            item["hints"] = _safe_json_loads(item.pop("hints_json", "[]"), [])
            hydrated_turns.append(item)
        session["turns"] = hydrated_turns
    return session


async def _load_roleplay_session_on_db(db, session_id: int) -> dict | None:
    rows = await _fetch_dicts(
        db,
        """
        SELECT id, card_id, actor, title, scenario_zh, mission_zh,
               target_phrases_json, max_rounds, current_round, status,
               summary_json, created_at, updated_at, completed_at
        FROM english_corner_roleplay_sessions
        WHERE id = ?
        """,
        (session_id,),
    )
    if not rows:
        return None
    turns = await _fetch_dicts(
        db,
        """
        SELECT id, session_id, position, speaker, english, translation,
               feedback_json, hints_json, created_at
        FROM english_corner_roleplay_turns
        WHERE session_id = ?
        ORDER BY position
        """,
        (session_id,),
    )
    return _hydrate_roleplay_session_row(rows[0], turns)


async def start_roleplay_session(
    *,
    actor: str = "aion",
    card_id: int | None = None,
    max_rounds: int = 4,
    custom_scenario: str = "",
    title: str = "",
    db_path=None,
) -> dict:
    actor = normalize_actor(actor)
    if isinstance(max_rounds, bool):
        raise EnglishCornerValidationError("max_rounds must be an integer.")
    try:
        rounds_int = int(max_rounds)
    except (TypeError, ValueError) as exc:
        raise EnglishCornerValidationError("max_rounds must be an integer.") from exc
    rounds_clamped = max(2, min(6, rounds_int))
    scenario_input = str(custom_scenario or "").strip()[:300]
    title_input = str(title or "").strip()[:120]

    card = None
    if card_id is not None:
        async with _open_english_corner_db(db_path) as db:
            await ensure_english_corner_tables(db)
            card = await _get_card_by_id_on_db(db, card_id)
        if card is None:
            raise EnglishCornerNotFoundError(f"Unknown English learning card: {card_id}.")

    starter = (card.get("notes") or {}).get("roleplay_starter") if card else None
    if starter and not scenario_input:
        session_title = title_input or card["title"]
        scenario_zh = starter["scenario_zh"]
        mission_zh = starter["mission_zh"]
        target_phrases = list(starter.get("target_phrases") or [])
        opening_speaker = starter.get("opening_speaker") or actor
        if opening_speaker not in {"aion", "connor"}:
            opening_speaker = actor
        opening_english = starter["opening_english"]
        opening_translation = starter.get("opening_translation") or ""
        hints = list(starter.get("hints") or [])
    else:
        role_config = _load_generation_role_config()
        actor_info = role_config.get(actor, {})
        user_info = role_config.get("user", {})
        context_lines = []
        if card is not None:
            context_lines.append(f"参考卡片：{card['title']}（{card.get('scene_summary', '')}）")
            vocab_terms = [v["term"] for v in card.get("vocabulary", [])[:4]]
            if vocab_terms:
                context_lines.append(f"可复用短语：{', '.join(vocab_terms)}")
        if scenario_input:
            context_lines.append(f"指定场景：{scenario_input}")
        if not context_lines:
            context_lines.append("指定场景：日常轻松英语小对戏（自由发挥一个生活趣事）")

        schema = (
            '{"title":"简短标题","scenario_zh":"1句话中文场景",'
            '"mission_zh":"1句话小目标","target_phrases":["短语1","短语2"],'
            '"opening_english":"开场白英文","opening_translation":"开场白中文",'
            '"hints":["接话灵感1","接话灵感2"]}'
        )
        messages = [
            {
                "role": "system",
                "content": (
                    f"你是角色 {actor_info.get('name', actor)}（{str(actor_info.get('persona', ''))[:160]}），"
                    f"正和 {user_info.get('name', '用户')} 演一段 CET-4~B2 水平的日常英语对戏。"
                    f"只返回 1 个 JSON 对象：{schema}"
                ),
            },
            {"role": "user", "content": "\n".join(context_lines)},
        ]
        model_key = await _resolve_model_key_for_actor(actor)
        raw = await _call_generation_actor(actor, messages, model_key)
        parsed = _extract_json_object(raw)
        session_title = title_input or _optional_trimmed_text(parsed.get("title")) or "英语小对戏"
        scenario_zh = _required_nonblank_text(parsed.get("scenario_zh"), "scenario_zh")
        mission_zh = _optional_trimmed_text(parsed.get("mission_zh"))
        raw_targets = parsed.get("target_phrases")
        target_phrases = (
            [_optional_trimmed_text(t) for t in raw_targets if _optional_trimmed_text(t)][:4]
            if isinstance(raw_targets, list)
            else []
        )
        opening_speaker = actor
        opening_english = _required_nonblank_text(
            parsed.get("opening_english"), "opening_english"
        )
        opening_translation = _optional_trimmed_text(parsed.get("opening_translation"))
        raw_hints = parsed.get("hints")
        hints = (
            [_optional_trimmed_text(h) for h in raw_hints if _optional_trimmed_text(h)][:3]
            if isinstance(raw_hints, list)
            else []
        )

    now = time.time()
    async with _open_english_corner_db(db_path) as db:
        await ensure_english_corner_tables(db)
        cursor = await db.execute(
            """
            INSERT INTO english_corner_roleplay_sessions (
                card_id, actor, title, scenario_zh, mission_zh,
                target_phrases_json, max_rounds, current_round, status,
                summary_json, created_at, updated_at, completed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, 'active', '{}', ?, ?, NULL)
            """,
            (
                card_id,
                actor,
                session_title,
                scenario_zh,
                mission_zh,
                json.dumps(target_phrases, ensure_ascii=False),
                rounds_clamped,
                now,
                now,
            ),
        )
        session_id = cursor.lastrowid
        await db.execute(
            """
            INSERT INTO english_corner_roleplay_turns (
                session_id, position, speaker, english, translation,
                feedback_json, hints_json, created_at
            ) VALUES (?, 0, ?, ?, ?, '{}', ?, ?)
            """,
            (
                session_id,
                opening_speaker,
                opening_english,
                opening_translation,
                json.dumps(hints, ensure_ascii=False),
                now,
            ),
        )
        await db.commit()
        session = await _load_roleplay_session_on_db(db, session_id)
        assert session is not None
        return session


async def submit_roleplay_turn(
    session_id: int,
    user_english: str,
    *,
    db_path=None,
) -> dict:
    user_text = _required_nonblank_text(user_english, "user_english")
    if len(user_text) > 600:
        raise EnglishCornerValidationError("Roleplay message must be at most 600 characters.")

    async with _open_english_corner_db(db_path) as db:
        await ensure_english_corner_tables(db)
        session = await _load_roleplay_session_on_db(db, session_id)
        if session is None:
            raise EnglishCornerNotFoundError(f"Unknown roleplay session: {session_id}.")
        if session["status"] != "active" or session["current_round"] >= session["max_rounds"]:
            raise EnglishCornerValidationError("This roleplay session has already ended.")

    actor = session["actor"]
    new_round = int(session["current_round"]) + 1
    is_final = new_round >= int(session["max_rounds"])

    role_config = _load_generation_role_config()
    actor_info = role_config.get(actor, {})
    persona_short = str(actor_info.get("persona") or "")[:220]
    transcript = "\n".join(
        f"{t['speaker']}: {t['english']}" for t in session["turns"][-10:]
    )
    targets_text = ", ".join(session.get("target_phrases") or [])

    if is_final:
        schema = (
            '{"feedback":{"natural_rewrite":"更地道改写","tip":"1句中文小建议"},'
            '"reply_english":"自然收尾英文","reply_translation":"中文翻译",'
            '"summary":{"comment":"1句夸奖或点评","highlights":["亮点短语1","亮点短语2"],"next_tip":"下次可再练的点"}}'
        )
    else:
        schema = (
            '{"feedback":{"natural_rewrite":"更地道改写","tip":"1句中文小建议"},'
            '"reply_english":"自然接话英文","reply_translation":"中文翻译",'
            '"hints":["接话灵感1","接话灵感2"]}'
        )

    messages = [
        {
            "role": "system",
            "content": (
                f"你是 {actor_info.get('name', actor)}（{persona_short}），正和用户用 CET-4~B2 日常英语对戏。"
                f"场景：{session['scenario_zh']}；目标：{session['mission_zh']}。"
                + (f"可鼓励短语：{targets_text}。" if targets_text else "")
                + f"这是第 {new_round}/{session['max_rounds']} 轮"
                + ("（最后一轮，请自然收尾）。" if is_final else "。")
                + f"只返回 1 个 JSON 对象：{schema}"
            ),
        },
        {
            "role": "user",
            "content": f"已有对话：\n{transcript}\n\n用户刚刚说：{user_text}",
        },
    ]

    model_key = await _resolve_model_key_for_actor(actor)
    raw = await _call_generation_actor(actor, messages, model_key)
    parsed = _extract_json_object(raw)

    raw_fb = parsed.get("feedback") if isinstance(parsed.get("feedback"), dict) else {}
    feedback = {
        "natural_rewrite": _optional_trimmed_text(raw_fb.get("natural_rewrite")) or user_text,
        "tip": _optional_trimmed_text(raw_fb.get("tip")) or "这句接得很自然！",
    }
    reply_english = _required_nonblank_text(parsed.get("reply_english"), "reply_english")
    reply_translation = _optional_trimmed_text(parsed.get("reply_translation"))
    raw_hints = parsed.get("hints")
    hints = (
        [_optional_trimmed_text(h) for h in raw_hints if _optional_trimmed_text(h)][:2]
        if (not is_final and isinstance(raw_hints, list))
        else []
    )
    summary = {}
    if is_final:
        raw_sum = parsed.get("summary") if isinstance(parsed.get("summary"), dict) else {}
        raw_hl = raw_sum.get("highlights")
        summary = {
            "comment": _optional_trimmed_text(raw_sum.get("comment")) or "这一场接得很有默契。",
            "highlights": (
                [_optional_trimmed_text(h) for h in raw_hl if _optional_trimmed_text(h)][:4]
                if isinstance(raw_hl, list)
                else list(session.get("target_phrases") or [])[:3]
            ),
            "next_tip": _optional_trimmed_text(raw_sum.get("next_tip")),
        }

    now = time.time()
    next_pos = len(session["turns"])
    async with _open_english_corner_db(db_path) as db:
        await ensure_english_corner_tables(db)
        await db.execute(
            """
            INSERT INTO english_corner_roleplay_turns (
                session_id, position, speaker, english, translation,
                feedback_json, hints_json, created_at
            ) VALUES (?, ?, 'user', ?, '', ?, '[]', ?)
            """,
            (
                session_id,
                next_pos,
                user_text,
                json.dumps(feedback, ensure_ascii=False),
                now,
            ),
        )
        await db.execute(
            """
            INSERT INTO english_corner_roleplay_turns (
                session_id, position, speaker, english, translation,
                feedback_json, hints_json, created_at
            ) VALUES (?, ?, ?, ?, ?, '{}', ?, ?)
            """,
            (
                session_id,
                next_pos + 1,
                actor,
                reply_english,
                reply_translation,
                json.dumps(hints, ensure_ascii=False),
                now,
            ),
        )
        await db.execute(
            """
            UPDATE english_corner_roleplay_sessions
            SET current_round = ?,
                status = ?,
                summary_json = ?,
                updated_at = ?,
                completed_at = ?
            WHERE id = ?
            """,
            (
                new_round,
                "completed" if is_final else "active",
                json.dumps(summary, ensure_ascii=False),
                now,
                now if is_final else None,
                session_id,
            ),
        )
        await db.commit()
        updated = await _load_roleplay_session_on_db(db, session_id)
        assert updated is not None
        return updated


async def finish_roleplay_session(session_id: int, *, db_path=None) -> dict:
    async with _open_english_corner_db(db_path) as db:
        await ensure_english_corner_tables(db)
        session = await _load_roleplay_session_on_db(db, session_id)
        if session is None:
            raise EnglishCornerNotFoundError(f"Unknown roleplay session: {session_id}.")
        if session["status"] == "completed":
            return session

        rewrites = [
            t["feedback"]["natural_rewrite"]
            for t in session["turns"]
            if t["speaker"] == "user"
            and isinstance(t.get("feedback"), dict)
            and t["feedback"].get("natural_rewrite")
        ]
        highlights = (rewrites + list(session.get("target_phrases") or []))[:4]
        summary = {
            "comment": (
                f"已结束本场对戏（共完成 {session['current_round']} 轮），所有对话和润色小纸条都已收好。"
            ),
            "highlights": highlights,
            "next_tip": "随时可以回看记录，点不懂的词收进单词本。",
        }
        now = time.time()
        await db.execute(
            """
            UPDATE english_corner_roleplay_sessions
            SET status = 'completed',
                summary_json = ?,
                updated_at = ?,
                completed_at = ?
            WHERE id = ?
            """,
            (json.dumps(summary, ensure_ascii=False), now, now, session_id),
        )
        await db.commit()
        updated = await _load_roleplay_session_on_db(db, session_id)
        assert updated is not None
        return updated


async def list_roleplay_sessions(
    *,
    card_id: int | None = None,
    limit: int = 50,
    offset: int = 0,
    db_path=None,
) -> dict:
    limit = max(0, int(limit))
    offset = max(0, int(offset))
    conditions = []
    params: list = []
    if card_id is not None:
        conditions.append("card_id = ?")
        params.append(int(card_id))
    where_sql = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    async with _open_english_corner_db(db_path) as db:
        await ensure_english_corner_tables(db)
        total_rows = await _fetch_dicts(
            db,
            f"SELECT COUNT(*) AS total FROM english_corner_roleplay_sessions {where_sql}",
            tuple(params),
        )
        rows = await _fetch_dicts(
            db,
            f"""
            SELECT id, card_id, actor, title, scenario_zh, mission_zh,
                   target_phrases_json, max_rounds, current_round, status,
                   summary_json, created_at, updated_at, completed_at
            FROM english_corner_roleplay_sessions
            {where_sql}
            ORDER BY updated_at DESC, id DESC
            LIMIT ? OFFSET ?
            """,
            (*params, limit, offset),
        )
        items = [_hydrate_roleplay_session_row(row) for row in rows]
        return {
            "items": items,
            "total": total_rows[0]["total"] if total_rows else 0,
            "limit": limit,
            "offset": offset,
        }


async def get_roleplay_session(session_id: int, *, db_path=None) -> dict:
    async with _open_english_corner_db(db_path) as db:
        await ensure_english_corner_tables(db)
        session = await _load_roleplay_session_on_db(db, session_id)
        if session is None:
            raise EnglishCornerNotFoundError(f"Unknown roleplay session: {session_id}.")
        return session


async def delete_roleplay_session(session_id: int, *, db_path=None) -> dict:
    async with _open_english_corner_db(db_path) as db:
        await ensure_english_corner_tables(db)
        cursor = await db.execute(
            "DELETE FROM english_corner_roleplay_sessions WHERE id = ?",
            (session_id,),
        )
        if cursor.rowcount == 0:
            raise EnglishCornerNotFoundError(f"Unknown roleplay session: {session_id}.")
        await db.commit()
        return {"deleted": True, "id": session_id}
