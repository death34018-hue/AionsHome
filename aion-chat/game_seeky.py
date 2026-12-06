"""Stateless (persona-only, no memory bank) adapter for Seeky in multi-player games."""

from ai_providers import CLI_STATUS_PREFIX, stream_ai
from config import DEFAULT_MODEL, MODELS
from routes.seeky import DEFAULT_SEEKY_MODEL, DEFAULT_SEEKY_PERSONA, _get_config

_cached_name = "Seeky"


def get_cached_seeky_name() -> str:
    """Return the most recently loaded display name for Seeky."""
    return _cached_name


def _fallback_profile() -> dict:
    model = DEFAULT_SEEKY_MODEL if DEFAULT_SEEKY_MODEL in MODELS else DEFAULT_MODEL
    return {
        "name": "Seeky",
        "persona": DEFAULT_SEEKY_PERSONA,
        "model": model,
    }


async def load_seeky_profile() -> dict:
    """Load Seeky's name, persona, and model without touching memory or chat history."""
    global _cached_name
    fallback = _fallback_profile()
    try:
        cfg = await _get_config()
    except Exception:
        _cached_name = fallback["name"]
        return fallback

    name = (cfg.get("name") or "").strip() or fallback["name"]
    persona = (cfg.get("persona") or "").strip() or fallback["persona"]
    model = cfg.get("model") if cfg.get("model") in MODELS else fallback["model"]
    _cached_name = name
    return {
        "name": name,
        "persona": persona,
        "model": model,
    }


def build_seeky_game_messages(profile: dict, scene_prompt: str) -> list[dict]:
    """Build a purely stateless prompt for Seeky from persona + current game view."""
    name = (profile.get("name") or "Seeky").strip() or "Seeky"
    persona = (profile.get("persona") or DEFAULT_SEEKY_PERSONA).strip()
    system_content = (
        f"[系统设定 - {name} 的独立人设]\n"
        f"{persona}\n\n"
        "你现在作为游戏搭子参与桌面游戏。你没有独立记忆库，也不会读取 Aion 或 Connor 的日常聊天记录。\n"
        "请只根据你的人设、当前牌桌可见状态与本桌最近对话来做决策和发言。"
    )
    return [
        {"role": "system", "content": system_content},
        {"role": "user", "content": scene_prompt},
    ]


async def collect_seeky_text(messages: list[dict], model_key: str, *, max_tokens: int = 700) -> str:
    """Stream Seeky's response without injecting device context."""
    resolved = model_key if model_key in MODELS else (
        DEFAULT_SEEKY_MODEL if DEFAULT_SEEKY_MODEL in MODELS else DEFAULT_MODEL
    )
    text = ""
    async for chunk in stream_ai(
        messages,
        resolved,
        {},
        max_tokens=max_tokens,
        include_device_context=False,
    ):
        if chunk.startswith(CLI_STATUS_PREFIX):
            continue
        text += chunk
    return text
