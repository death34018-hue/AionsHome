"""
全局配置：路径、常量、settings / worldbook / chat_status 读写
"""

import atexit, json, os, re, shutil, sys, tempfile, time, uuid
from pathlib import Path

# ── 路径 ─────────────────────────────────────────
BASE_DIR = Path(__file__).parent
PUBLIC_DIR = BASE_DIR.parent / "public"
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)


def _is_test_process() -> bool:
    entrypoint = Path(str(sys.argv[0] or "")).name.lower()
    return (
        "unittest" in sys.modules
        or "pytest" in sys.modules
        or entrypoint.startswith("test_")
        or "pytest" in entrypoint
        or "unittest" in entrypoint
    )


if _is_test_process():
    _TEST_DB_DIR = Path(tempfile.mkdtemp(prefix=f"aionshome-tests-{os.getpid()}-"))
    atexit.register(shutil.rmtree, _TEST_DB_DIR, ignore_errors=True)
    DB_PATH = _TEST_DB_DIR / "chat.db"
else:
    DB_PATH = DATA_DIR / "chat.db"
UPLOADS_DIR = DATA_DIR / "uploads"
UPLOADS_DIR.mkdir(exist_ok=True)
IMAGE_ANCHORS_DIR = DATA_DIR / "image_anchors"
IMAGE_ANCHORS_DIR.mkdir(exist_ok=True)
ALBUM_DIR = DATA_DIR / "album"
ALBUM_IMAGES_DIR = ALBUM_DIR / "images"
ALBUM_IMAGES_DIR.mkdir(parents=True, exist_ok=True)
IMAGE_STUDIO_DIR = (_TEST_DB_DIR if _is_test_process() else DATA_DIR) / "image_studio"
IMAGE_STUDIO_DIR.mkdir(parents=True, exist_ok=True)
SONGS_DIR = DATA_DIR / "songs"
SONGS_DIR.mkdir(exist_ok=True)
CODEX_UPLOADS_DIR = BASE_DIR.parent / "Connor-Codex" / "uploads"
CODEX_UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
CHATS_DIR = DATA_DIR / "chats"
CHATS_DIR.mkdir(exist_ok=True)
SCREENSHOTS_DIR = DATA_DIR / "screenshots"
SCREENSHOTS_DIR.mkdir(exist_ok=True)
MONITOR_LOGS_DIR = DATA_DIR / "monitor_logs"
MONITOR_LOGS_DIR.mkdir(exist_ok=True)
TTS_CACHE_DIR = DATA_DIR / "tts_cache"
TTS_CACHE_DIR.mkdir(exist_ok=True)
TTS_CACHE_MAX_BYTES = 500 * 1024 * 1024
# Directed speech is a keepsake, not an evictable playback cache.
EXPRESSIVE_VOICE_DIR = DATA_DIR / "voice_keepsakes"
EXPRESSIVE_VOICE_DIR.mkdir(exist_ok=True)
THEATER_TTS_CACHE_DIR = DATA_DIR / "theater_tts_cache"
THEATER_TTS_CACHE_DIR.mkdir(exist_ok=True)
THEATER_TTS_SEGMENT_DELETE_DELAY_SECONDS = 2 * 60 * 60
DIARY_TTS_CACHE_DIR = DATA_DIR / "diary_tts_cache"
DIARY_TTS_CACHE_DIR.mkdir(exist_ok=True)
ALARM_TTS_DIR = (_TEST_DB_DIR if _is_test_process() else DATA_DIR) / "alarm_tts"
ALARM_TTS_DIR.mkdir(parents=True, exist_ok=True)
DEFAULT_ALARM_AUDIO_URL = "/public/alarm_default.mp3"
DEFAULT_ALARM_VOICE_TEXT = "小鬣狗，闹铃响了，快起来看看，别耽误事儿了。"

SETTINGS_PATH = DATA_DIR / "settings.json"
WORLDBOOK_PATH = DATA_DIR / "worldbook.json"
CHAT_STATUS_PATH = DATA_DIR / "chat_status.json"
CAM_CONFIG_PATH = DATA_DIR / "cam_config.json"
DIGEST_ANCHOR_PATH = DATA_DIR / "digest_anchor.json"
DEFAULT_ROUTINE_PATH = (_TEST_DB_DIR if _is_test_process() else DATA_DIR) / "default_routine.json"
INDEX_PATH = CHATS_DIR / "_index.json"

# ── Settings ─────────────────────────────────────
RETIRED_FLOWAI_MODELS = ('jimeng_imgref_v4.5', 'seedream_5_0_flash', 'grok_imagine_image_2_0')


def validate_flowai_model(model: str) -> str:
    model = model.strip()
    if not model:
        raise ValueError('请填写 Flow AI 生图模型 ID')
    if model in RETIRED_FLOWAI_MODELS:
        raise ValueError('该 Flow AI 模型已移除，请选择其他生图模型')
    return model


def load_settings():
    if SETTINGS_PATH.exists():
        with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
            settings = json.load(f)
        if settings.get('flowai_image_model') in RETIRED_FLOWAI_MODELS:
            settings['flowai_image_model'] = 'seedream_5_5'
        if settings.get('image_gen_provider') == 'grok':
            settings['image_gen_provider'] = 'existing'
        return settings
    keys = {"gemini_key": "", "siliconflow_key": "", "gemini_free_key": "", "aipro_key": ""}
    txt = BASE_DIR.parent / "所需要的API.txt"
    if txt.exists():
        with open(txt, "r", encoding="utf-8") as f:
            for line in f:
                if "gemini-api" in line.lower():
                    keys["gemini_key"] = line.split("：")[-1].strip()
                elif "硅基流动" in line.lower() and "api" in line.lower():
                    keys["siliconflow_key"] = line.split("：")[-1].strip()
    save_settings(keys)
    return keys

SETTINGS_BACKUP_KEEP = 20


def _backup_settings_file(settings_path: Path, new_payload: str) -> None:
    if not settings_path.exists():
        return
    try:
        old_payload = settings_path.read_text(encoding="utf-8")
        if not old_payload or old_payload == new_payload:
            return
        backup_dir = settings_path.parent / "settings_backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup_name = f"settings.{time.strftime('%Y%m%d-%H%M%S')}_{uuid.uuid4().hex[:8]}.json"
        (backup_dir / backup_name).write_text(old_payload, encoding="utf-8")
        backups = sorted(
            backup_dir.glob("settings.*.json"),
            key=lambda p: (p.stat().st_mtime, p.name),
        )
        for stale in backups[:-SETTINGS_BACKUP_KEEP] if SETTINGS_BACKUP_KEEP > 0 else backups:
            stale.unlink(missing_ok=True)
    except OSError as exc:
        print(f"[settings] backup failed: {exc}")


def save_settings(data: dict):
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    _backup_settings_file(SETTINGS_PATH, payload)
    tmp_path = SETTINGS_PATH.with_name(f".{SETTINGS_PATH.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, SETTINGS_PATH)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

SETTINGS = load_settings()

SENTINEL_ROUTES = {"original", "codex_luna"}


def normalize_sentinel_route(value) -> str:
    route = str(value or "original").strip().lower()
    return route if route in SENTINEL_ROUTES else "original"

def get_key(provider: str) -> str:
    if provider == "elevenlabs":
        return SETTINGS.get("elevenlabs_tts_key", "")
    if provider == "gemini":
        return SETTINGS.get("gemini_key", "")
    if provider == "gemini_free":
        return SETTINGS.get("gemini_free_key", "") or SETTINGS.get("gemini_key", "")
    if provider == "aipro":
        return SETTINGS.get("aipro_key", "")
    if provider == "minimax":
        return SETTINGS.get("minimax_tts_key", "")
    return SETTINGS.get("siliconflow_key", "")

def get_sentinel_config() -> dict:
    """
    返回哨兵模型配置。Luna 使用本机 Codex 登录态；原线路保持兼容。
    """
    route = normalize_sentinel_route(SETTINGS.get("sentinel_route"))
    if route == "codex_luna":
        return {
            "route": "codex_luna",
            "provider": "codex",
            "base_url": "",
            "api_key": "",
            "model": "gpt-6-luna",
            "reasoning_effort": "none",
            "use_openai": False,
            "ready": True,
        }

    base_url = SETTINGS.get("sentinel_base_url", "").strip()
    api_key = SETTINGS.get("sentinel_api_key", "").strip()
    model = SETTINGS.get("sentinel_model", "").strip()
    if base_url and api_key:
        # 自定义中转站 / 硅基流动等 OpenAI 兼容
        return {
            "route": "original",
            "provider": "openai_compatible",
            "base_url": base_url.rstrip("/"),
            "api_key": api_key,
            "model": model or "Qwen/Qwen3.6-35B-A3B",
            "use_openai": True,
            "ready": True,
        }
    # 默认走 Gemini 原生
    gemini_key = get_key("gemini_free")
    return {
        "route": "original",
        "provider": "gemini",
        "base_url": "",
        "api_key": gemini_key,
        "model": model or "gemini-3.1-flash-lite",
        "use_openai": False,
        "ready": bool(gemini_key),
    }

def get_embedding_config() -> dict:
    """
    返回向量模型配置。
    若用户配置了自定义 URL，走 OpenAI 兼容格式；否则走 Gemini 原生 API。
    返回: {"base_url": str, "api_key": str, "model": str, "use_openai": bool}
    """
    base_url = SETTINGS.get("embedding_base_url", "").strip()
    api_key = SETTINGS.get("embedding_api_key", "").strip()
    model = SETTINGS.get("embedding_model", "").strip()
    if base_url and api_key:
        return {
            "base_url": base_url.rstrip("/"),
            "api_key": api_key,
            "model": model or "Qwen/Qwen3-Embedding-8B",
            "use_openai": True,
        }
    # 默认走 Gemini 原生
    return {
        "base_url": "",
        "api_key": get_key("gemini_free"),
        "model": model or "gemini-embedding-001",
        "use_openai": False,
    }

# ── Worldbook ────────────────────────────────────
def _default_worldbook() -> dict:
    return {
        "ai_persona": "",
        "user_persona": "",
        "system_prompt": "",
        "system_prompt_enabled": True,
        "ai_name": "AI",
        "user_name": "你",
        "persona_schema_version": 1,
        "ai_persona_sections": {},
        "user_persona_sections": {},
        "creative_rules": "",
        "persona_section_locks": {},
        "persona_evolution_enabled": False,
    }

def load_worldbook():
    defaults = _default_worldbook()
    if WORLDBOOK_PATH.exists():
        try:
            data = json.loads(WORLDBOOK_PATH.read_text(encoding='utf-8'))
            if isinstance(data, dict):
                defaults.update(data)
                return defaults
        except:
            pass
    return defaults

def save_worldbook(data: dict):
    WORLDBOOK_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')

# ── Chat Status ──────────────────────────────────
def load_chat_status() -> dict:
    if CHAT_STATUS_PATH.exists():
        try:
            return json.loads(CHAT_STATUS_PATH.read_text(encoding='utf-8'))
        except:
            pass
    return {"status": "", "updated_at": 0}

def save_chat_status(status: str):
    data = {"status": status, "updated_at": time.time()}
    CHAT_STATUS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')

# ── Digest Anchor ────────────────────────────────
def load_digest_anchor() -> float:
    """返回上次总结的时间戳锚点，0.0 表示从未总结过"""
    if DIGEST_ANCHOR_PATH.exists():
        try:
            data = json.loads(DIGEST_ANCHOR_PATH.read_text(encoding='utf-8'))
            return float(data.get("last_digest_ts", 0.0))
        except:
            pass
    return 0.0

def save_digest_anchor(ts: float):
    data = {"last_digest_ts": ts, "updated_at": time.time()}
    DIGEST_ANCHOR_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')

# ── 文件索引 ─────────────────────────────────────
def load_file_index():
    if INDEX_PATH.exists():
        try:
            return json.loads(INDEX_PATH.read_text(encoding='utf-8'))
        except:
            return {}
    return {}

def save_file_index(idx):
    INDEX_PATH.write_text(json.dumps(idx, ensure_ascii=False, indent=2), encoding='utf-8')

def sanitize_filename(name):
    return re.sub(r'[\\/:*?"<>|\n\r]', '_', name).strip().rstrip('.')

# ── 模型配置 ─────────────────────────────────────
CUSTOM_OPENAI_PROVIDER = "custom_openai"
CUSTOM_REASONING_EFFORTS = {"low", "high", "max"}
MODEL_TRANSPORT_MODES = {"legacy", "safe_live"}
DEPRECATED_MODEL_PROVIDERS = {"gemini_cli"}
DEPRECATED_MODEL_KEYS = {"CLI-3.1pro", "AGY-3.1pro"}
ANTIGRAVITY_MODELS_PATH = DATA_DIR / "antigravity_models.json"

# AGY 只走 ACP 线路。开关：只展示列出的官方 slug，修改后重启服务器、刷新页面。
# antigravity_models.json 是自动生成的缓存，不要在那里修改开关。
ANTIGRAVITY_ACP_ENABLED_MODELS = (
    "gemini-4-neon-low", "gemini-4-neon-high","gemini-4-carbon-low",
    "gemini-helium-high",
    "gemini-4-hydrogen-low", "gemini-4-hydrogen-high",
    "claude-opus-5-5-medium","claude-sonnet-5-5-medium",
)
ANTIGRAVITY_CATALOG_MODELS = set(ANTIGRAVITY_ACP_ENABLED_MODELS)


def antigravity_model_supports_vision(model: str) -> bool:
    return model.startswith(("gemini-", "claude-"))


def antigravity_model_supports_audio(model: str) -> bool:
    return model.startswith("gemini-")


def antigravity_model_supports_video(model: str) -> bool:
    return model.startswith("gemini-")


def is_agy_strip_prompt_enabled() -> bool:
    """Whether AGY ACP strips official default system prompts/tools (default: False = standard official mode)."""
    return bool(SETTINGS.get("agy_strip_prompt", False))


def is_agy_reuse_session_enabled() -> bool:
    """Whether AGY ACP reuses logical sessions across turns for main chat and games (default: True)."""
    return bool(SETTINGS.get("agy_reuse_session", True))


def _read_antigravity_models() -> dict:
    try:
        rows = json.loads(ANTIGRAVITY_MODELS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(rows, dict):
        return {}
    return {
        key: {**value, "vision": antigravity_model_supports_vision(value.get("model", "")),
              "audio": antigravity_model_supports_audio(value.get("model", "")),
              "video": antigravity_model_supports_video(value.get("model", ""))}
        for key, value in rows.items()
        if isinstance(key, str) and key.startswith("AGY · ")
        and isinstance(value, dict) and value.get("provider") == "antigravity_cli"
        and value.get("model") in ANTIGRAVITY_CATALOG_MODELS
    }


ANTIGRAVITY_MODELS = _read_antigravity_models()

VERTEX_CREDENTIALS_PATH = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share") / "AionsHome" / "credentials" / "vertex.json"

BUILTIN_MODELS = {
    # "硅基GLM-5.2":      {"provider": "siliconflow", "model": "zai-org/GLM-5.2", "vision": False},
    # Gemini 和 Vertex 的 thinking_level 可填 low、medium 或 high，省略或留空时使用模型默认档位。
    "官3.8h":  {"provider": "gemini", "model": "gemini-3.8-flash", "vision": True, "audio": True, "video": True, "thinking_level": "high"},
    "官hydrogen":  {"provider": "gemini", "model": "gemini-4-hydrogen", "vision": True, "audio": True, "video": True, "thinking_level": "medium"},
    "官neon":  {"provider": "gemini", "model": "gemini-4-neon", "vision": True, "audio": True, "video": True, "thinking_level": "low"},
    "官Carbon":  {"provider": "gemini", "model": "gemini-4-carbon", "vision": True, "audio": True, "video": True, "thinking_level": "low"},
    # Vertex 在这里添加模型；vision 表示看图，audio 表示接收音频，video 表示接收视频。
    "Ver·3.8h": {"provider": "vertex", "model": "gemini-3.8-flash", "vision": True, "audio": True, "video": True, "thinking_level": "high"},
    "Ver·Hydrogen(M)": {"provider": "vertex", "model": "gemini-4-hydrogen", "vision": True, "audio": True, "video": True, "thinking_level": "medium"},
    "Ver·Argon": {"provider": "vertex", "model": "gemini-4-argon", "vision": True, "audio": True, "video": True, "thinking_level": "low"},
    "Ver·Carbon": {"provider": "vertex", "model": "gemini-4-carbon", "vision": True, "audio": True, "video": True, "thinking_level": "low"},
    "Ver·Neon(H)": {"provider": "vertex", "model": "gemini-4-neon", "vision": True, "audio": True, "video": True, "thinking_level": "high"},
    "Ver·Neon(L)": {"provider": "vertex", "model": "gemini-4-neon", "vision": True, "audio": True, "video": True, "thinking_level": "low"},
    "Codex-5.6-Sol":      {"provider": "codex_cli",  "model": "gpt-5.6-sol", "vision": True, "transport_mode": "safe_live"},
    "Codex-6.1-Sol":   {"provider": "codex_cli",  "model": "gpt-6.1-sol", "vision": True, "transport_mode": "safe_live"},
    "Codex-6.3-Astra": {"provider": "codex_cli",  "model": "gpt-6.3-astra", "vision": True, "audio": True, "transport_mode": "safe_live"},
    "Codex-6.2-Sol":   {"provider": "codex_cli",  "model": "gpt-6.2-sol", "vision": True, "transport_mode": "safe_live"}, 
}

# 本机配置好凭证后启用 Vertex 线路。
if not VERTEX_CREDENTIALS_PATH.is_file():
    BUILTIN_MODELS = {
        key: cfg for key, cfg in BUILTIN_MODELS.items()
        if cfg["provider"] != "vertex"
    }


def _clean_text(value) -> str:
    return str(value or "").strip()


def normalize_model_transport_modes(value) -> dict[str, str]:
    """Keep only explicit, supported per-model transport overrides."""
    if not isinstance(value, dict):
        return {}
    normalized: dict[str, str] = {}
    for raw_key, raw_mode in value.items():
        key = _clean_text(raw_key)
        mode = _clean_text(raw_mode).lower()
        if key and mode in MODEL_TRANSPORT_MODES:
            normalized[key] = mode
    return normalized


def normalize_custom_model_routes(value) -> list[dict]:
    """把设置页保存的自定义 OpenAI 兼容线路清洗成稳定结构。"""
    if not isinstance(value, list):
        return []
    routes: list[dict] = []
    seen_route_ids: set[str] = set()
    seen_model_keys: set[str] = set()
    for idx, item in enumerate(value, start=1):
        if not isinstance(item, dict):
            continue
        base_url = _clean_text(item.get("base_url")).rstrip("/")
        api_key = _clean_text(item.get("api_key"))
        raw_models = item.get("models")
        if not base_url or not isinstance(raw_models, list):
            continue
        route_id = _clean_text(item.get("id")) or f"custom_route_{idx}"
        route_id = sanitize_filename(route_id).replace(" ", "_") or f"custom_route_{idx}"
        while route_id in seen_route_ids:
            route_id = f"{route_id}_{idx}"
        seen_route_ids.add(route_id)
        route_name = _clean_text(item.get("name")) or f"自定义线路 {idx}"
        models: list[dict] = []
        for raw_model in raw_models:
            if isinstance(raw_model, str):
                model_id = _clean_text(raw_model)
                model_key = model_id
                vision = True
                audio = False
                video = False
                use_default_reasoning_effort = True
                reasoning_effort = "high"
            elif isinstance(raw_model, dict):
                model_id = _clean_text(raw_model.get("model") or raw_model.get("model_id"))
                model_key = _clean_text(raw_model.get("key") or raw_model.get("name") or model_id)
                vision = bool(raw_model.get("vision", True))
                audio = raw_model.get("audio") is True
                video = raw_model.get("video") is True
                use_default_reasoning_effort = raw_model.get("use_default_reasoning_effort") is not False
                reasoning_effort = _clean_text(raw_model.get("reasoning_effort")).lower()
                if reasoning_effort == "medium":
                    reasoning_effort = "high"
                if reasoning_effort not in CUSTOM_REASONING_EFFORTS:
                    reasoning_effort = "high"
            else:
                continue
            if not model_id or not model_key:
                continue
            if model_key in BUILTIN_MODELS or model_key in seen_model_keys:
                continue
            seen_model_keys.add(model_key)
            models.append({
                "key": model_key,
                "model": model_id,
                "vision": vision,
                "audio": audio,
                "video": video,
                "use_default_reasoning_effort": use_default_reasoning_effort,
                "reasoning_effort": reasoning_effort,
            })
        if models:
            routes.append({
                "id": route_id,
                "name": route_name,
                "base_url": base_url,
                "api_key": api_key,
                "models": models,
            })
    return routes


_ANTIGRAVITY_KEY_PREFIXES = ("AGY ACP · ", "AGY · ", "ACP · ")


def format_antigravity_acp_key(key: str) -> str:
    cleaned = _clean_text(key)
    for prefix in _ANTIGRAVITY_KEY_PREFIXES:
        if cleaned.startswith(prefix):
            body = cleaned[len(prefix):].strip()
            if re.match(r"^Gemini\s+", body, flags=re.IGNORECASE):
                body = re.sub(r"^Gemini\s+", "", body, count=1, flags=re.IGNORECASE)
                body = re.sub(r"^(\d+(?:\.\d+)?)\s+([A-Za-z])", r"\1\2", body)
                body = re.sub(r"\s+\(", "(", body)
            return f"ACP · {body}"
    return cleaned


def _antigravity_routes() -> dict:
    return {
        format_antigravity_acp_key(key): {**cfg, "provider": "antigravity_acp"}
        for key, cfg in ANTIGRAVITY_MODELS.items()
        if cfg["model"] in ANTIGRAVITY_ACP_ENABLED_MODELS
    }


def refresh_custom_models() -> None:
    """根据 settings.json 里的自定义线路刷新运行时模型列表。"""
    MODELS.clear()
    MODELS.update(BUILTIN_MODELS)
    MODELS.update(_antigravity_routes())
    for route in normalize_custom_model_routes(SETTINGS.get("custom_model_routes")):
        for item in route.get("models", []):
            key = item["key"]
            MODELS[key] = {
                "provider": CUSTOM_OPENAI_PROVIDER,
                "model": item["model"],
                "vision": bool(item.get("vision", True)),
                "audio": item.get("audio") is True,
                "video": item.get("video") is True,
                "use_default_reasoning_effort": item.get("use_default_reasoning_effort") is not False,
                "reasoning_effort": item.get("reasoning_effort", "high"),
                "base_url": route["base_url"],
                "api_key": route.get("api_key", ""),
                "route_id": route["id"],
                "route_name": route["name"],
            }


def replace_antigravity_models(models: dict, *, persist: bool = False) -> None:
    """Apply the AGY switches; save the whole catalog so newly enabled switches work after restart."""
    if persist:
        temporary = ANTIGRAVITY_MODELS_PATH.with_suffix(".tmp")
        temporary.write_text(json.dumps(models, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(ANTIGRAVITY_MODELS_PATH)
    models = {key: {**value, "vision": antigravity_model_supports_vision(value.get("model", "")),
                   "audio": antigravity_model_supports_audio(value.get("model", "")),
                   "video": antigravity_model_supports_video(value.get("model", ""))}
              for key, value in models.items()
              if value.get("model") in ANTIGRAVITY_CATALOG_MODELS}
    for key in _antigravity_routes():
        MODELS.pop(key, None)
    ANTIGRAVITY_MODELS.clear()
    ANTIGRAVITY_MODELS.update(models)
    MODELS.update(_antigravity_routes())


MODELS = {}
refresh_custom_models()

DEFAULT_MODEL = "Gemini-3.5-flash"


def model_supports_safe_live(model_key: str | None) -> bool:
    """Every registered route uses the same checked text stream."""
    return _clean_text(model_key) in MODELS


def resolve_model_transport_mode(model_key: str | None) -> str:
    """Ignore historical overrides, including those saved by older clients."""
    return "safe_live"


def is_model_deprecated(model_key: str | dict | None) -> bool:
    if isinstance(model_key, dict):
        return (model_key.get("provider") or "") in DEPRECATED_MODEL_PROVIDERS
    key = _clean_text(model_key)
    if key in DEPRECATED_MODEL_KEYS:
        return True
    return (MODELS.get(key) or {}).get("provider", "") in DEPRECATED_MODEL_PROVIDERS


def iter_visible_models():
    for key, cfg in MODELS.items():
        if not is_model_deprecated(key):
            yield key, cfg


def resolve_model_key(model_key: str | None) -> str:
    key = _clean_text(model_key)
    if key and key not in MODELS and key.startswith(_ANTIGRAVITY_KEY_PREFIXES):
        key = format_antigravity_acp_key(key)
    candidates = [key, _clean_text(DEFAULT_MODEL)]
    for key in candidates:
        if key in MODELS and not is_model_deprecated(key):
            return key
    for key, _cfg in iter_visible_models():
        return key
    return candidates[0] or candidates[1]

# ── 摄像头默认配置 ───────────────────────────────
DEFAULT_CAM_CFG = {
    "camera_index": 0,
    "active_source": "local",
    "esp32_cam_url": "",
    "auto_interval_min": 10,
    "auto_interval_max": 20,
    "max_screenshots": 200,
    "include_pc_screen": False,
    "monitor_enabled": False,
    "quiet_hours_enabled": False,
    "quiet_hours_start": "00:00",
    "quiet_hours_end": "09:00",
    "alert_sound_quiet_enabled": False,
    "alert_sound_quiet_start": "23:00",
    "alert_sound_quiet_end": "08:00",
    "wake_mode": "aion",
}

CAM_WAKE_MODES = {"aion", "connor", "smart"}


def normalize_hhmm(value: object, default: str) -> str:
    text = str(value or "").strip()
    parts = text.split(":")
    if len(parts) != 2:
        return default
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except (TypeError, ValueError):
        return default
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return default
    return f"{hour:02d}:{minute:02d}"


def normalize_camera_wake_mode(value: object) -> str:
    mode = str(value or "").strip().lower()
    return mode if mode in CAM_WAKE_MODES else "aion"

def load_cam_config() -> dict:
    if CAM_CONFIG_PATH.exists():
        with open(CAM_CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        # 兼容旧配置：将 auto_interval（秒）迁移为 min/max（分钟）
        if "auto_interval" in cfg and "auto_interval_min" not in cfg:
            old_minutes = max(1, cfg.pop("auto_interval", 600) // 60)
            cfg["auto_interval_min"] = old_minutes
            cfg["auto_interval_max"] = old_minutes
        elif "auto_interval" in cfg:
            cfg.pop("auto_interval", None)
        for k, v in DEFAULT_CAM_CFG.items():
            cfg.setdefault(k, v)
        cfg["wake_mode"] = normalize_camera_wake_mode(cfg.get("wake_mode"))
        cfg["alert_sound_quiet_enabled"] = bool(cfg.get("alert_sound_quiet_enabled", False))
        cfg["alert_sound_quiet_start"] = normalize_hhmm(
            cfg.get("alert_sound_quiet_start"),
            DEFAULT_CAM_CFG["alert_sound_quiet_start"],
        )
        cfg["alert_sound_quiet_end"] = normalize_hhmm(
            cfg.get("alert_sound_quiet_end"),
            DEFAULT_CAM_CFG["alert_sound_quiet_end"],
        )
        return cfg
    return dict(DEFAULT_CAM_CFG)

def save_cam_config(cfg: dict):
    with open(CAM_CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)

# ── 允许上传的文件类型 ────────────────────────────
ALLOWED_TYPES = {'image/jpeg', 'image/png', 'image/gif', 'image/webp',
                 'video/mp4', 'video/webm', 'video/quicktime',
                 'audio/webm', 'audio/ogg', 'audio/wav', 'audio/mp4',
                 'audio/mpeg', 'audio/x-wav'}
