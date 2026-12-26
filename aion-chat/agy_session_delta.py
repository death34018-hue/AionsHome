"""Pure-Python delta slicer and sync state for reusable AGY ACP sessions."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Callable


_FAKE_ACK_PREFIXES = (
    "收到，我会",
    "好的，需要时我会",
    "好的，我会",
    "明白了，我会",
    "收到，我会自然",
    "收到，我会按照",
    "明白了。",
    "收到。",
)

_DYNAMIC_PREFIXES = (
    "[相关记忆]",
    "[当前设备状态]",
    "[当前手机状态]",
    "[设备状态]",
    "[当前共读上下文]",
    "[剧场·场外求助]",
)

_HISTORY_BANNER_PREFIX = "[历史记录说明]"
_ABILITY_PREFIX = "[系统能力]"
_TIME_PREFIX = "系统当前的准确时间是"
_PERSONA_PREFIX = "[系统设定"
_SYSTEM_PROMPT_PREFIX = "[系统提示]"
_META_CLOSE = "</meta>"


def _short_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _message_text(message: dict) -> str:
    content = message.get("content")
    return content if isinstance(content, str) else str(content or "")


def _timeline_content_hash(message: dict) -> str:
    """Hash a timeline entry's content excluding volatile trailing label shifts."""
    text = _message_text(message).strip()
    # Normalize "当前用户消息 - " vs "历史消息 - " so turning a message into history
    # on the next turn does not trigger a false-positive edit reset.
    if text.startswith("当前用户消息 - "):
        text = "历史消息 - " + text[len("当前用户消息 - "):]
    elif text.startswith("历史消息 - "):
        pass
    # Also normalize inline scene marker prefix if a later message moves around it.
    return _short_hash(text)


@dataclass
class ReusableSessionState:
    key: str
    kind: str
    session_id: str
    model: str
    static_hash: str
    epoch: tuple[int, int]
    config_options: list[dict] = field(default_factory=list)
    turns: int = 0
    last_input_tokens: int = 0
    media_weight: int = 0
    has_audio_or_video: bool = False
    last_used_at: float = 0.0
    synced_ids: set[str] = field(default_factory=set)
    synced_hashes: dict[str, str] = field(default_factory=dict)
    last_synced_id: str = ""
    last_dynamic_hashes: dict[str, str] = field(default_factory=dict)
    seen_memory_lines: set[str] = field(default_factory=set)


@dataclass
class PreparedTurn:
    use_existing: bool
    prompt: str
    image_paths: tuple[str, ...]
    audio_paths: tuple[str, ...]
    video_paths: tuple[str, ...]
    static_hash: str
    commit_state: Callable[[ReusableSessionState], None]


def split_leading_setup(messages: list[dict]) -> tuple[list[str], list[dict]]:
    """Split leading system messages and (user, fake_ack_assistant) setup pairs."""
    setup_chunks: list[str] = []
    consume_until = 0
    i = 0
    while i < len(messages):
        m1 = messages[i]
        if not isinstance(m1, dict):
            break
        role = m1.get("role")
        if role == "system":
            content = _message_text(m1).strip()
            if content:
                setup_chunks.append(content)
            i += 1
            consume_until = i
            continue
        if i + 1 >= len(messages):
            break
        m2 = messages[i + 1]
        if (
            role == "user"
            and isinstance(m2, dict)
            and m2.get("role") in ("assistant", "model")
        ):
            ack_text = _message_text(m2).strip()
            if any(ack_text.startswith(prefix) for prefix in _FAKE_ACK_PREFIXES):
                cfg = _message_text(m1).strip()
                if cfg:
                    setup_chunks.append(cfg)
                consume_until = i + 2
                i += 2
                continue
        break
    return setup_chunks, list(messages[consume_until:])


def classify_setup_chunks(setup_chunks: list[str]) -> tuple[str, dict[str, str]]:
    """Separate stable static setup (hashed) from volatile dynamic blocks."""
    static_parts: list[str] = []
    dynamic_blocks: dict[str, str] = {}
    ability_tail_idx = 0

    for chunk in setup_chunks:
        text = chunk.replace("\r\n", "\n").strip()
        if not text:
            continue
        if text.startswith(_ABILITY_PREFIX):
            meta_idx = text.find(_META_CLOSE)
            if meta_idx != -1:
                cut = meta_idx + len(_META_CLOSE)
                static_parts.append(text[:cut].strip())
                tail = text[cut:].strip()
                if tail:
                    for para in tail.split("\n\n"):
                        para = para.strip()
                        if para:
                            dynamic_blocks[f"ability_tail_{ability_tail_idx}"] = para
                            ability_tail_idx += 1
            else:
                static_parts.append(text)
            continue
        if text.startswith("[当前实时状态]"):
            lines = text.split("\n", 1)
            tail = lines[1].strip() if len(lines) > 1 else ""
            if tail:
                for para in tail.split("\n\n"):
                    para = para.strip()
                    if para:
                        dynamic_blocks[f"ability_tail_{ability_tail_idx}"] = para
                        ability_tail_idx += 1
            continue
        if text.startswith(_TIME_PREFIX):
            lines = text.split("\n", 1)
            dynamic_blocks["current_time"] = lines[0].strip()
            if len(lines) > 1 and lines[1].strip():
                dynamic_blocks["bg_context"] = lines[1].strip()
            continue
        if text.startswith("[相关记忆]"):
            dynamic_blocks["recalled_memory"] = text
            continue
        if text.startswith(("[当前设备状态]", "[当前手机状态]", "[设备状态]")):
            dynamic_blocks["device_context"] = text
            continue
        if text.startswith(("[当前共读上下文]", "[剧场·场外求助]")):
            dynamic_blocks["scene_context"] = text
            continue
        static_parts.append(text)

    static_hash = _short_hash("\n\n---\n\n".join(static_parts))
    return static_hash, dynamic_blocks


def _memory_lines_from_block(block: str) -> list[str]:
    lines = []
    for raw in block.splitlines():
        s = raw.strip()
        if s and not s.startswith("[") and not s.startswith("你脑海中"):
            lines.append(s)
    return lines


def _format_dynamic_update(
    dynamic_blocks: dict[str, str],
    existing: ReusableSessionState,
) -> tuple[str, dict[str, str], set[str]]:
    new_hashes = {k: _short_hash(v) for k, v in dynamic_blocks.items()}
    new_seen_mem = set(existing.seen_memory_lines)
    sections: list[str] = []

    if "current_time" in dynamic_blocks:
        sections.append(dynamic_blocks["current_time"])

    for key, val in dynamic_blocks.items():
        if key == "current_time":
            continue
        prev_hash = existing.last_dynamic_hashes.get(key)
        if prev_hash == new_hashes[key]:
            continue
        if key == "recalled_memory":
            # Filter out individual memory lines already shown in this session.
            header_lines: list[str] = []
            fresh_lines: list[str] = []
            for raw in val.splitlines():
                stripped = raw.strip()
                if not stripped:
                    if fresh_lines:
                        fresh_lines.append("")
                    continue
                if stripped.startswith("[") or stripped.startswith("你脑海中") or stripped.startswith("以下是相关记忆"):
                    header_lines.append(raw)
                    continue
                if stripped not in new_seen_mem:
                    fresh_lines.append(raw)
                    new_seen_mem.add(stripped)
            if fresh_lines:
                block_text = "\n".join(header_lines + fresh_lines).strip()
                if block_text:
                    sections.append(block_text)
        else:
            sections.append(val)

    return "\n\n".join(sections).strip(), new_hashes, new_seen_mem


def _record_full_commit(
    real_messages: list[dict],
    dynamic_blocks: dict[str, str],
    static_hash: str,
    pending_ai_msg_id: str,
) -> Callable[[ReusableSessionState], None]:
    synced_ids: set[str] = set()
    synced_hashes: dict[str, str] = {}
    last_id = ""
    for msg in real_messages:
        tid = str(msg.get("_timeline_id") or "")
        if tid:
            synced_ids.add(tid)
            synced_hashes[tid] = _timeline_content_hash(msg)
            last_id = tid
    if pending_ai_msg_id:
        synced_ids.add(pending_ai_msg_id)
        last_id = pending_ai_msg_id
    dyn_hashes = {k: _short_hash(v) for k, v in dynamic_blocks.items()}
    seen_mem: set[str] = set()
    if "recalled_memory" in dynamic_blocks:
        seen_mem.update(_memory_lines_from_block(dynamic_blocks["recalled_memory"]))

    def _commit(state: ReusableSessionState) -> None:
        state.static_hash = static_hash
        state.synced_ids = synced_ids
        state.synced_hashes = synced_hashes
        state.last_synced_id = last_id
        state.last_dynamic_hashes = dyn_hashes
        state.seen_memory_lines = seen_mem

    return _commit


def _full_turn(
    stripped_messages: list[dict],
    real_messages: list[dict],
    dynamic_blocks: dict[str, str],
    static_hash: str,
    pending_ai_msg_id: str,
    build_full_prompt: Callable[[list[dict]], str],
    collect_media: Callable[[list[dict]], tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]],
) -> PreparedTurn:
    images, audios, videos = collect_media(stripped_messages)
    prompt = build_full_prompt(stripped_messages)
    commit = _record_full_commit(real_messages, dynamic_blocks, static_hash, pending_ai_msg_id)
    return PreparedTurn(
        use_existing=False,
        prompt=prompt,
        image_paths=images,
        audio_paths=audios,
        video_paths=videos,
        static_hash=static_hash,
        commit_state=commit,
    )


def _format_delta_messages(
    delta_messages: list[dict],
    collect_media: Callable[[list[dict]], tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]],
    label_messages: Callable[[list[dict], tuple[str, ...], tuple[str, ...], tuple[str, ...]], list[dict]],
) -> tuple[str, tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    images, audios, videos = collect_media(delta_messages)
    labeled = label_messages(delta_messages, images, audios, videos)
    chunks: list[str] = []
    for m in labeled:
        role = m.get("role")
        text = _message_text(m).strip()
        if not text:
            continue
        if role == "assistant":
            chunks.append(f"[Assistant]\n{text}")
        elif role == "system":
            chunks.append(f"[System]\n{text}")
        else:
            chunks.append(text)
    return "\n\n".join(chunks).strip(), images, audios, videos


def prepare_chat_turn(
    stripped_messages: list[dict],
    *,
    existing: ReusableSessionState | None,
    build_full_prompt: Callable[[list[dict]], str],
    collect_media: Callable[[list[dict]], tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]],
    label_messages: Callable[[list[dict], tuple[str, ...], tuple[str, ...], tuple[str, ...]], list[dict]],
    pending_ai_msg_id: str = "",
    max_gap_messages: int = 15,
) -> PreparedTurn:
    """Prepare either a full chat turn or a compact delta turn for an existing session."""
    setup_chunks, real_messages = split_leading_setup(stripped_messages)
    static_hash, dynamic_blocks = classify_setup_chunks(setup_chunks)

    if existing is None or existing.kind != "chat" or existing.static_hash != static_hash:
        return _full_turn(
            stripped_messages, real_messages, dynamic_blocks, static_hash,
            pending_ai_msg_id, build_full_prompt, collect_media,
        )

    # Filter out the static [历史记录说明] banner if present.
    body_messages = [
        m for m in real_messages
        if not (
            isinstance(m, dict)
            and not m.get("_timeline_id")
            and _message_text(m).lstrip().startswith(_HISTORY_BANNER_PREFIX)
        )
    ]

    # Check overlap & self-healing content-hash edit detection.
    last_overlap_idx = -1
    for idx, msg in enumerate(body_messages):
        tid = str(msg.get("_timeline_id") or "")
        if not tid:
            continue
        if tid in existing.synced_hashes:
            if existing.synced_hashes[tid] != _timeline_content_hash(msg):
                return _full_turn(
                    stripped_messages, real_messages, dynamic_blocks, static_hash,
                    pending_ai_msg_id, build_full_prompt, collect_media,
                )
        if tid in existing.synced_ids:
            last_overlap_idx = idx

    if last_overlap_idx < 0:
        return _full_turn(
            stripped_messages, real_messages, dynamic_blocks, static_hash,
            pending_ai_msg_id, build_full_prompt, collect_media,
        )

    raw_delta = body_messages[last_overlap_idx + 1:]
    delta_messages: list[dict] = []
    for pos, msg in enumerate(raw_delta):
        tid = str(msg.get("_timeline_id") or "")
        if tid and tid in existing.synced_ids:
            continue
        # Skip redundant assistant echo immediately before a tool-result user message
        # (e.g. kitchen_stream Round 2 where the session just emitted Round 1's reply).
        if (
            not tid
            and msg.get("role") in ("assistant", "model")
            and pos + 1 < len(raw_delta)
            and raw_delta[pos + 1].get("role") == "user"
        ):
            continue
        delta_messages.append(msg)

    if not delta_messages or len(delta_messages) > max_gap_messages:
        return _full_turn(
            stripped_messages, real_messages, dynamic_blocks, static_hash,
            pending_ai_msg_id, build_full_prompt, collect_media,
        )

    dynamic_text, new_dyn_hashes, new_seen_mem = _format_dynamic_update(dynamic_blocks, existing)
    delta_text, images, audios, videos = _format_delta_messages(
        delta_messages, collect_media, label_messages,
    )
    if not delta_text:
        return _full_turn(
            stripped_messages, real_messages, dynamic_blocks, static_hash,
            pending_ai_msg_id, build_full_prompt, collect_media,
        )

    sections: list[str] = []
    if dynamic_text:
        sections.append(f"[当前状态更新]\n{dynamic_text}")
    sections.append(f"[新增对话]\n{delta_text}")
    prompt = "\n\n".join(sections)

    added_ids: set[str] = set()
    added_hashes: dict[str, str] = {}
    new_last_id = existing.last_synced_id
    for msg in delta_messages:
        tid = str(msg.get("_timeline_id") or "")
        if tid:
            added_ids.add(tid)
            added_hashes[tid] = _timeline_content_hash(msg)
            new_last_id = tid
    if pending_ai_msg_id:
        added_ids.add(pending_ai_msg_id)
        new_last_id = pending_ai_msg_id

    def _commit_delta(state: ReusableSessionState) -> None:
        state.synced_ids.update(added_ids)
        state.synced_hashes.update(added_hashes)
        if new_last_id:
            state.last_synced_id = new_last_id
        state.last_dynamic_hashes = new_dyn_hashes
        state.seen_memory_lines = new_seen_mem

    return PreparedTurn(
        use_existing=True,
        prompt=prompt,
        image_paths=images,
        audio_paths=audios,
        video_paths=videos,
        static_hash=static_hash,
        commit_state=_commit_delta,
    )


def _game_static_hash(setup_chunks: list[str]) -> str:
    """Hash only stable persona/system rules so group timeline churn won't reset a game."""
    stable: list[str] = []
    for chunk in setup_chunks:
        text = chunk.replace("\r\n", "\n").strip()
        if not text:
            continue
        if text.startswith(_PERSONA_PREFIX) or text.startswith(_SYSTEM_PROMPT_PREFIX):
            stable.append(text)
    if not stable and setup_chunks:
        stable.append(setup_chunks[0].replace("\r\n", "\n").strip())
    return _short_hash("\n\n---\n\n".join(stable))


def prepare_game_turn(
    stripped_messages: list[dict],
    *,
    existing: ReusableSessionState | None,
    build_full_prompt: Callable[[list[dict]], str],
    collect_media: Callable[[list[dict]], tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]],
    label_messages: Callable[[list[dict], tuple[str, ...], tuple[str, ...], tuple[str, ...]], list[dict]],
) -> PreparedTurn:
    """Prepare either the opening full context turn or the compact next-turn game prompt."""
    setup_chunks, real_messages = split_leading_setup(stripped_messages)
    static_hash = _game_static_hash(setup_chunks)

    if (
        existing is None
        or existing.kind != "game"
        or existing.static_hash != static_hash
        or not real_messages
        or real_messages[-1].get("role") != "user"
    ):
        images, audios, videos = collect_media(stripped_messages)
        prompt = build_full_prompt(stripped_messages)

        def _commit_open(state: ReusableSessionState) -> None:
            state.static_hash = static_hash

        return PreparedTurn(
            use_existing=False,
            prompt=prompt,
            image_paths=images,
            audio_paths=audios,
            video_paths=videos,
            static_hash=static_hash,
            commit_state=_commit_open,
        )

    last_msg = [real_messages[-1]]
    images, audios, videos = collect_media(last_msg)
    labeled = label_messages(last_msg, images, audios, videos)
    prompt = _message_text(labeled[0]).strip()
    if not prompt:
        images, audios, videos = collect_media(stripped_messages)
        prompt = build_full_prompt(stripped_messages)
        use_existing = False
    else:
        use_existing = True

    def _commit_next(state: ReusableSessionState) -> None:
        state.static_hash = static_hash

    return PreparedTurn(
        use_existing=use_existing,
        prompt=prompt,
        image_paths=images,
        audio_paths=audios,
        video_paths=videos,
        static_hash=static_hash,
        commit_state=_commit_next,
    )
