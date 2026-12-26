"""
设置、世界书、模型列表、TTS 路由
"""

import asyncio
import json
import re

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response, FileResponse
from pydantic import BaseModel, Field, AfterValidator
from typing import Annotated, Any, Dict, Optional, Literal

import httpx

from config import SETTINGS, save_settings, get_key, get_sentinel_config, load_worldbook, save_worldbook, load_chat_status, TTS_CACHE_DIR, TTS_CACHE_MAX_BYTES, THEATER_TTS_CACHE_DIR, normalize_custom_model_routes, normalize_model_transport_modes, normalize_sentinel_route, refresh_custom_models, iter_visible_models, resolve_model_transport_mode, model_supports_safe_live, is_agy_strip_prompt_enabled, is_agy_reuse_session_enabled
from tts import cleanup_tts_cache_dir, _request_tts_audio, EDGE_VOICES, MINIMAX_TTS_MODELS, MINIMAX_VOICE_PREFIX
from config import EXPRESSIVE_VOICE_DIR, validate_flowai_model
from ws import manager
import elevenlabs_tts
import antigravity_cli
from config import ANTIGRAVITY_MODELS, replace_antigravity_models
from asr import ASR_FIELDS, normalize_asr_settings
from image_gen import (
    get_image_gen_presets,
    normalize_image_gen_presets,
    resolve_openai_image_preset,
    validate_image_gen_base_url,
)

router = APIRouter()

RELAY_MODEL_PROVIDERS = {"aipro", "custom_openai"}

# ── 模型列表 ──────────────────────────────────────
_agy_catalog_refresh = None


async def _refresh_agy_catalog():
    try:
        catalog = await antigravity_cli.discover_models()
        replace_antigravity_models({
            f"AGY · {item['name']}": {
                "provider": "antigravity_cli", "model": item["model"],
                # config 根据官方模型系列补齐 vision / audio 能力。
            }
            for item in catalog
        }, persist=True)
    except (antigravity_cli.AntigravityError, OSError, TimeoutError) as error:
        print(f"[AGY models] {error}")


@router.get("/api/models")
async def list_models():
    global _agy_catalog_refresh
    # agy models takes seconds: serve the saved catalog and refresh it in the background.
    if antigravity_cli.catalog_due() and (_agy_catalog_refresh is None or _agy_catalog_refresh.done()):
        _agy_catalog_refresh = asyncio.create_task(_refresh_agy_catalog())
    if not ANTIGRAVITY_MODELS and _agy_catalog_refresh:
        await asyncio.shield(_agy_catalog_refresh)  # First run has no saved catalog yet.
    rows = [
        {
            "key": k,
            "provider": v["provider"],
            "custom": v.get("provider") == "custom_openai",
            "route_name": v.get("route_name", ""),
            "transport_mode": resolve_model_transport_mode(k),
            "supports_safe_live": model_supports_safe_live(k),
        }
        for k, v in iter_visible_models()
    ]
    return sorted(rows, key=lambda item: 1 if item["provider"] in RELAY_MODEL_PROVIDERS else 0)

# ── 设置 ──────────────────────────────────────────
class SettingsUpdate(BaseModel):
    asr_provider: Optional[str] = None
    asr_base_url: Optional[str] = None
    asr_api_key: Optional[str] = None
    asr_model: Optional[str] = None
    elevenlabs_tts_key: Optional[str] = None
    elevenlabs_tts_model: Optional[str] = None
    elevenlabs_aion_voice_id: Optional[str] = None
    elevenlabs_connor_voice_id: Optional[str] = None
    gemini_key: Optional[str] = None
    siliconflow_key: Optional[str] = None
    siliconflow_voice_aliases: Optional[Dict[str, str]] = None
    minimax_tts_key: Optional[str] = None
    minimax_tts_model: Optional[str] = None
    minimax_aion_voice_id: Optional[str] = None
    minimax_connor_voice_id: Optional[str] = None
    minimax_extra_voices: Optional[list[Dict[str, Any]]] = None
    gemini_free_key: Optional[str] = None
    aipro_key: Optional[str] = None
    tavily_api_key: Optional[str] = None
    netease_music_u: Optional[str] = None
    sentinel_route: Optional[str] = None
    sentinel_base_url: Optional[str] = None
    sentinel_api_key: Optional[str] = None
    sentinel_model: Optional[str] = None
    embedding_base_url: Optional[str] = None
    embedding_api_key: Optional[str] = None
    embedding_model: Optional[str] = None
    image_gen_provider: Optional[Literal['existing', 'codex', 'flowai', 'gemini']] = None
    flowai_image_model: Optional[Annotated[str, AfterValidator(validate_flowai_model)]] = None
    image_gen_base_url: Optional[str] = None
    image_gen_api_key: Optional[str] = None
    image_gen_model: Optional[str] = None
    image_gen_api_presets: Optional[list[Dict[str, Any]]] = None
    image_gen_active_preset_id: Optional[str] = None
    luckin_mcp_enabled: Optional[bool] = None
    luckin_mcp_token: Optional[str] = None
    luckin_default_longitude: Optional[str] = None
    luckin_default_latitude: Optional[str] = None
    luckin_default_shop_keyword: Optional[str] = None
    custom_model_routes: Optional[list[Dict[str, Any]]] = None
    model_transport_modes: Optional[Dict[str, str]] = None
    agy_strip_prompt: Optional[bool] = None
    agy_reuse_session: Optional[bool] = None

class HomeLayoutUpdate(BaseModel):
    version: Optional[int] = 3
    positions: Dict[str, Any] = Field(default_factory=dict)
    folders: Dict[str, Any] = Field(default_factory=dict)

def _normalize_home_layout(payload: Any) -> Dict[str, Any]:
    positions = payload.get("positions", {}) if isinstance(payload, dict) else {}
    raw_folders = payload.get("folders", {}) if isinstance(payload, dict) else {}
    normalized: Dict[str, int] = {}
    if isinstance(positions, dict):
        for app_id, cell in positions.items():
            if not isinstance(app_id, str) or not app_id.strip():
                continue
            try:
                cell_index = int(cell)
            except (TypeError, ValueError):
                continue
            if 0 <= cell_index <= 4095:
                normalized[app_id] = cell_index

    normalized_folders: Dict[str, Dict[str, Any]] = {}
    if isinstance(raw_folders, dict):
        for raw_id, folder in raw_folders.items():
            if not isinstance(raw_id, str) or not raw_id.strip() or len(raw_id) > 64:
                continue
            if not isinstance(folder, dict):
                continue
            folder_id = raw_id.strip()
            raw_name = folder.get("name")
            name = raw_name.strip()[:24] if isinstance(raw_name, str) and raw_name.strip() else "文件夹"

            def _parse_span(val: Any) -> Optional[int]:
                if isinstance(val, bool) or val is None:
                    return None
                try:
                    return int(val)
                except (TypeError, ValueError):
                    return None

            raw_w = _parse_span(folder.get("spanW"))
            raw_h = _parse_span(folder.get("spanH"))
            if folder.get("size") == "large" or (raw_w is not None and raw_w >= 2) or (raw_h is not None and raw_h >= 2):
                size = "large"
                span_w = max(2, min(4, raw_w)) if raw_w is not None else 2
                span_h = max(2, min(3, raw_h)) if raw_h is not None else 2
            else:
                size = "small"
                span_w = 1
                span_h = 1

            raw_apps = folder.get("apps", [])
            apps: list[str] = []
            seen_apps: set[str] = set()
            if isinstance(raw_apps, list):
                for item in raw_apps:
                    if not isinstance(item, str):
                        continue
                    app_id = item.strip()
                    if not app_id or app_id in seen_apps:
                        continue
                    seen_apps.add(app_id)
                    apps.append(app_id)
                    if len(apps) >= 64:
                        break
            normalized_folders[folder_id] = {
                "id": folder_id,
                "name": name,
                "size": size,
                "spanW": span_w,
                "spanH": span_h,
                "apps": apps,
            }

    return {"version": 3, "positions": normalized, "folders": normalized_folders}

@router.get("/api/home/layout")
async def get_home_layout():
    return _normalize_home_layout(SETTINGS.get("home_layout", {}))

@router.put("/api/home/layout")
async def update_home_layout(body: HomeLayoutUpdate):
    payload = body.model_dump() if hasattr(body, "model_dump") else body.dict()
    layout = _normalize_home_layout(payload)
    SETTINGS["home_layout"] = layout
    save_settings(SETTINGS)
    if agy_reuse_disabled:
        try:
            import antigravity_acp
            await antigravity_acp.invalidate_all_sessions()
        except Exception:
            pass
    return {"ok": True, "layout": layout}

@router.get("/api/settings")
async def get_settings():
    def mask(k):
        if not k or len(k) < 8:
            return k
        return k[:4] + "*" * (len(k) - 8) + k[-4:]
    try:
        from chatroom import get_chatroom_names
        _user_name, minimax_aion_name, minimax_connor_name = get_chatroom_names()
    except Exception:
        minimax_aion_name, minimax_connor_name = "AI", "第二AI"
    image_presets = get_image_gen_presets()
    active_image_preset = resolve_openai_image_preset()
    return {
        "gemini_key": SETTINGS.get("gemini_key", ""),
        **{field: SETTINGS.get(field, "openai" if field == "asr_provider" else "") for field in ASR_FIELDS},
        "siliconflow_key": SETTINGS.get("siliconflow_key", ""),
        "siliconflow_voice_aliases": _normalize_siliconflow_voice_aliases(SETTINGS.get("siliconflow_voice_aliases")),
        "minimax_tts_key": SETTINGS.get("minimax_tts_key", ""),
        "elevenlabs_tts_key": SETTINGS.get("elevenlabs_tts_key", ""),
        "elevenlabs_tts_model": SETTINGS.get("elevenlabs_tts_model", "eleven_v4"),
        "elevenlabs_aion_voice_id": SETTINGS.get("elevenlabs_aion_voice_id", ""),
        "elevenlabs_connor_voice_id": SETTINGS.get("elevenlabs_connor_voice_id", ""),
        "minimax_tts_model": SETTINGS.get("minimax_tts_model", "speech-2.8-hd"),
        "minimax_aion_voice_id": SETTINGS.get("minimax_aion_voice_id", ""),
        "minimax_connor_voice_id": SETTINGS.get("minimax_connor_voice_id", ""),
        "minimax_extra_voices": _normalize_minimax_extra_voices(SETTINGS.get("minimax_extra_voices"), strict=False),
        "minimax_aion_name": minimax_aion_name,
        "minimax_connor_name": minimax_connor_name,
        "gemini_free_key": SETTINGS.get("gemini_free_key", ""),
        "aipro_key": SETTINGS.get("aipro_key", ""),
        "tavily_api_key": SETTINGS.get("tavily_api_key", ""),
        "netease_music_u": SETTINGS.get("netease_music_u", ""),
        "sentinel_route": normalize_sentinel_route(SETTINGS.get("sentinel_route")),
        "sentinel_base_url": SETTINGS.get("sentinel_base_url", ""),
        "sentinel_api_key": SETTINGS.get("sentinel_api_key", ""),
        "sentinel_model": SETTINGS.get("sentinel_model", ""),
        "embedding_base_url": SETTINGS.get("embedding_base_url", ""),
        "embedding_api_key": SETTINGS.get("embedding_api_key", ""),
        "embedding_model": SETTINGS.get("embedding_model", ""),
        "image_gen_provider": SETTINGS.get("image_gen_provider", "existing"),
        "flowai_image_model": SETTINGS.get("flowai_image_model", "gpt_image2_5_flare"),
        "image_gen_base_url": active_image_preset["base_url"] if active_image_preset else SETTINGS.get("image_gen_base_url", ""),
        "image_gen_api_key": active_image_preset["api_key"] if active_image_preset else SETTINGS.get("image_gen_api_key", ""),
        "image_gen_model": active_image_preset["model"] if active_image_preset else SETTINGS.get("image_gen_model", ""),
        "image_gen_api_presets": image_presets,
        "image_gen_active_preset_id": active_image_preset["id"] if active_image_preset else "",
        "luckin_mcp_enabled": SETTINGS.get("luckin_mcp_enabled", False),
        "luckin_mcp_token": SETTINGS.get("luckin_mcp_token", ""),
        "luckin_default_longitude": SETTINGS.get("luckin_default_longitude", ""),
        "luckin_default_latitude": SETTINGS.get("luckin_default_latitude", ""),
        "luckin_default_shop_keyword": SETTINGS.get("luckin_default_shop_keyword", ""),
        "custom_model_routes": normalize_custom_model_routes(SETTINGS.get("custom_model_routes")),
        "model_transport_modes": normalize_model_transport_modes(SETTINGS.get("model_transport_modes")),
        "agy_strip_prompt": is_agy_strip_prompt_enabled(),
        "agy_reuse_session": is_agy_reuse_session_enabled(),
        "gemini_key_masked": mask(SETTINGS.get("gemini_key", "")),
        "siliconflow_key_masked": mask(SETTINGS.get("siliconflow_key", "")),
        "minimax_tts_key_masked": mask(SETTINGS.get("minimax_tts_key", "")),
        "gemini_free_key_masked": mask(SETTINGS.get("gemini_free_key", "")),
        "aipro_key_masked": mask(SETTINGS.get("aipro_key", "")),
        "tavily_api_key_masked": mask(SETTINGS.get("tavily_api_key", "")),
        "netease_music_u_masked": mask(SETTINGS.get("netease_music_u", "")),
        "sentinel_api_key_masked": mask(SETTINGS.get("sentinel_api_key", "")),
        "embedding_api_key_masked": mask(SETTINGS.get("embedding_api_key", "")),
    }

def _sync_legacy_image_fields(preset: Optional[Dict[str, Any]]):
    if preset:
        SETTINGS["image_gen_base_url"] = preset["base_url"]
        SETTINGS["image_gen_api_key"] = preset["api_key"]
        SETTINGS["image_gen_model"] = preset["model"]
    else:
        SETTINGS["image_gen_base_url"] = ""
        SETTINGS["image_gen_api_key"] = ""
        SETTINGS["image_gen_model"] = ""


@router.put("/api/settings")
async def update_settings(body: SettingsUpdate):
    asr_config = {}
    if any(getattr(body, field) is not None for field in ASR_FIELDS):
        proposed = {field: getattr(body, field) if getattr(body, field) is not None else SETTINGS.get(field) for field in ASR_FIELDS}
        try:
            asr_config = normalize_asr_settings(proposed)
        except (ValueError, httpx.InvalidURL) as error:
            raise HTTPException(status_code=400, detail=str(error))
    image_fields = ("image_gen_base_url", "image_gen_api_key", "image_gen_model")
    image_config = {}
    pending_presets: Optional[list[Dict[str, Any]]] = None
    pending_active_preset: Optional[Dict[str, Any]] = None
    pending_active_id: Optional[str] = None
    has_preset_update = False

    if body.image_gen_api_presets is not None:
        try:
            pending_presets = normalize_image_gen_presets(body.image_gen_api_presets, strict=True)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not pending_presets:
            pending_active_id = ""
            pending_active_preset = None
        else:
            requested_id = (body.image_gen_active_preset_id or "").strip() if body.image_gen_active_preset_id is not None else ""
            if requested_id:
                pending_active_preset = next((p for p in pending_presets if p["id"] == requested_id), None)
                if pending_active_preset is None:
                    raise HTTPException(status_code=400, detail="所选自定义生图线路不存在")
            else:
                current_id = str(SETTINGS.get("image_gen_active_preset_id") or "").strip()
                pending_active_preset = next((p for p in pending_presets if p["id"] == current_id), pending_presets[0])
            pending_active_id = pending_active_preset["id"]
        has_preset_update = True
    elif body.image_gen_active_preset_id is not None:
        current_presets = get_image_gen_presets()
        target_id = body.image_gen_active_preset_id.strip()
        if target_id:
            matched = next((p for p in current_presets if p["id"] == target_id), None)
            if matched is None:
                raise HTTPException(status_code=400, detail="所选自定义生图线路不存在")
            pending_presets = current_presets
            pending_active_preset = matched
            pending_active_id = matched["id"]
        elif not current_presets:
            pending_presets = []
            pending_active_preset = None
            pending_active_id = ""
        else:
            raise HTTPException(status_code=400, detail="所选自定义生图线路不存在")
        has_preset_update = True
    elif any(getattr(body, key) is not None for key in image_fields):
        image_config = {
            key: (getattr(body, key) if getattr(body, key) is not None else SETTINGS.get(key) or "").strip()
            for key in image_fields
        }
        if any(image_config.values()) and not all(image_config.values()):
            raise HTTPException(status_code=400, detail="请完整填写生图 API 地址、Key 和模型名，或全部清空以使用 Gemini")
        base_url = image_config["image_gen_base_url"]
        if base_url:
            try:
                validate_image_gen_base_url(base_url)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
    if body.elevenlabs_tts_model is not None and body.elevenlabs_tts_model not in elevenlabs_tts.MODELS:
        raise HTTPException(400, "ElevenLabs 模型无效")
    for field in ("elevenlabs_aion_voice_id", "elevenlabs_connor_voice_id"):
        value = getattr(body, field)
        if value is not None and value.strip() and not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", value.strip()):
            raise HTTPException(400, "ElevenLabs 音色 ID 格式不正确")
    for field in ("elevenlabs_tts_key", "elevenlabs_tts_model", "elevenlabs_aion_voice_id", "elevenlabs_connor_voice_id"):
        value = getattr(body, field)
        if value is not None:
            SETTINGS[field] = value.strip()
    if has_preset_update:
        SETTINGS["image_gen_api_presets"] = pending_presets or []
        SETTINGS["image_gen_active_preset_id"] = pending_active_id or ""
        _sync_legacy_image_fields(pending_active_preset)
    elif image_config:
        SETTINGS.update(image_config)
        if "image_gen_api_presets" in SETTINGS:
            existing_presets = get_image_gen_presets()
            if all(image_config.values()):
                active = resolve_openai_image_preset()
                if active:
                    for item in existing_presets:
                        if item["id"] == active["id"]:
                            item.update({
                                "base_url": image_config["image_gen_base_url"],
                                "api_key": image_config["image_gen_api_key"],
                                "model": image_config["image_gen_model"],
                            })
                            break
                    SETTINGS["image_gen_active_preset_id"] = active["id"]
                else:
                    existing_presets.append({
                        "id": "default",
                        "name": image_config["image_gen_model"],
                        "base_url": image_config["image_gen_base_url"],
                        "api_key": image_config["image_gen_api_key"],
                        "model": image_config["image_gen_model"],
                    })
                    SETTINGS["image_gen_active_preset_id"] = "default"
                SETTINGS["image_gen_api_presets"] = existing_presets
            else:
                active = resolve_openai_image_preset()
                if active:
                    remaining = [p for p in existing_presets if p["id"] != active["id"]]
                    SETTINGS["image_gen_api_presets"] = remaining
                    SETTINGS["image_gen_active_preset_id"] = remaining[0]["id"] if remaining else ""
                else:
                    SETTINGS["image_gen_api_presets"] = []
                    SETTINGS["image_gen_active_preset_id"] = ""
    if body.image_gen_provider is not None:
        SETTINGS['image_gen_provider'] = body.image_gen_provider
    if body.flowai_image_model is not None:
        SETTINGS['flowai_image_model'] = body.flowai_image_model
    if body.minimax_tts_model is not None and body.minimax_tts_model not in MINIMAX_TTS_MODELS:
        raise HTTPException(status_code=400, detail="MiniMax 语音模型无效")
    for field, label in (
        ("minimax_aion_voice_id", "第一个 MiniMax 音色 ID"),
        ("minimax_connor_voice_id", "第二个 MiniMax 音色 ID"),
    ):
        value = getattr(body, field)
        if value is not None and value.strip() and not MINIMAX_VOICE_ID_PATTERN.fullmatch(value.strip()):
            raise HTTPException(status_code=400, detail=f"{label}格式不正确")
    pending_minimax_extra_voices: Optional[list[Dict[str, str]]] = None
    if body.minimax_extra_voices is not None:
        try:
            pending_minimax_extra_voices = _normalize_minimax_extra_voices(body.minimax_extra_voices, strict=True)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    luckin_changed = False
    if body.gemini_key is not None:
        SETTINGS["gemini_key"] = body.gemini_key
    if body.siliconflow_key is not None:
        SETTINGS["siliconflow_key"] = body.siliconflow_key
    if body.siliconflow_voice_aliases is not None:
        SETTINGS["siliconflow_voice_aliases"] = _merge_siliconflow_voice_aliases(
            SETTINGS.get("siliconflow_voice_aliases"),
            body.siliconflow_voice_aliases,
        )
    if body.minimax_tts_key is not None:
        SETTINGS["minimax_tts_key"] = body.minimax_tts_key.strip()
    if body.minimax_tts_model is not None:
        SETTINGS["minimax_tts_model"] = body.minimax_tts_model
    if body.minimax_aion_voice_id is not None:
        SETTINGS["minimax_aion_voice_id"] = body.minimax_aion_voice_id.strip()
    if body.minimax_connor_voice_id is not None:
        SETTINGS["minimax_connor_voice_id"] = body.minimax_connor_voice_id.strip()
    if pending_minimax_extra_voices is not None:
        SETTINGS["minimax_extra_voices"] = pending_minimax_extra_voices
    if body.gemini_free_key is not None:
        SETTINGS["gemini_free_key"] = body.gemini_free_key
    if body.aipro_key is not None:
        SETTINGS["aipro_key"] = body.aipro_key
    if body.tavily_api_key is not None:
        SETTINGS["tavily_api_key"] = body.tavily_api_key
    if body.sentinel_route is not None:
        SETTINGS["sentinel_route"] = normalize_sentinel_route(body.sentinel_route)
    if body.sentinel_base_url is not None:
        SETTINGS["sentinel_base_url"] = body.sentinel_base_url
    if body.sentinel_api_key is not None:
        SETTINGS["sentinel_api_key"] = body.sentinel_api_key
    if body.sentinel_model is not None:
        SETTINGS["sentinel_model"] = body.sentinel_model
    if body.embedding_base_url is not None:
        SETTINGS["embedding_base_url"] = body.embedding_base_url
    if body.embedding_api_key is not None:
        SETTINGS["embedding_api_key"] = body.embedding_api_key
    if body.embedding_model is not None:
        SETTINGS["embedding_model"] = body.embedding_model
    if body.luckin_mcp_enabled is not None:
        luckin_changed = luckin_changed or SETTINGS.get("luckin_mcp_enabled") != body.luckin_mcp_enabled
        SETTINGS["luckin_mcp_enabled"] = body.luckin_mcp_enabled
    if body.luckin_mcp_token is not None:
        luckin_changed = luckin_changed or SETTINGS.get("luckin_mcp_token", "") != body.luckin_mcp_token
        SETTINGS["luckin_mcp_token"] = body.luckin_mcp_token
    if body.luckin_default_longitude is not None:
        SETTINGS["luckin_default_longitude"] = body.luckin_default_longitude
    if body.luckin_default_latitude is not None:
        SETTINGS["luckin_default_latitude"] = body.luckin_default_latitude
    if body.luckin_default_shop_keyword is not None:
        SETTINGS["luckin_default_shop_keyword"] = body.luckin_default_shop_keyword
    if body.custom_model_routes is not None:
        SETTINGS["custom_model_routes"] = normalize_custom_model_routes(body.custom_model_routes)
        refresh_custom_models()
    if body.model_transport_modes is not None:
        SETTINGS["model_transport_modes"] = normalize_model_transport_modes(body.model_transport_modes)
    agy_reuse_disabled = False
    if body.agy_strip_prompt is not None:
        SETTINGS["agy_strip_prompt"] = bool(body.agy_strip_prompt)
    if body.agy_reuse_session is not None:
        prev_reuse = is_agy_reuse_session_enabled()
        SETTINGS["agy_reuse_session"] = bool(body.agy_reuse_session)
        if prev_reuse and not is_agy_reuse_session_enabled():
            agy_reuse_disabled = True
    if body.netease_music_u is not None:
        old_mu = SETTINGS.get("netease_music_u", "")
        SETTINGS["netease_music_u"] = body.netease_music_u
        if body.netease_music_u != old_mu:
            # MUSIC_U 变更，重新登录 pyncm
            try:
                from music import reload_login
                reload_login()
            except Exception:
                pass
    SETTINGS.update(asr_config)
    save_settings(SETTINGS)
    if agy_reuse_disabled:
        try:
            import antigravity_acp
            await antigravity_acp.invalidate_all_sessions()
        except Exception:
            pass
    if luckin_changed:
        try:
            from luckin import LUCKIN_SERVER_NAME
            from mcp_client import mcp_manager
            await mcp_manager.disconnect(LUCKIN_SERVER_NAME)
        except Exception:
            pass
    active_image_preset = resolve_openai_image_preset()
    return {
        "ok": True,
        "image_gen_api_presets": get_image_gen_presets(),
        "image_gen_active_preset_id": active_image_preset["id"] if active_image_preset else "",
    }

# ── 温度设置 ──────────────────────────────────────
class TempUpdate(BaseModel):
    temperature: float

@router.put("/api/settings/temperature")
async def update_temperature(body: TempUpdate):
    SETTINGS["temperature"] = body.temperature
    save_settings(SETTINGS)
    if agy_reuse_disabled:
        try:
            import antigravity_acp
            await antigravity_acp.invalidate_all_sessions()
        except Exception:
            pass
    active_image_preset = resolve_openai_image_preset()
    return {
        "ok": True,
        "image_gen_api_presets": get_image_gen_presets(),
        "image_gen_active_preset_id": active_image_preset["id"] if active_image_preset else "",
    }

# ── 视频通话开关 ──────────────────────────────────
@router.get("/api/settings/video-call")
async def get_video_call_setting():
    return {"video_call_enabled": SETTINGS.get("video_call_enabled", True)}

class VideoCallToggle(BaseModel):
    enabled: bool

@router.put("/api/settings/video-call")
async def update_video_call_setting(body: VideoCallToggle):
    SETTINGS["video_call_enabled"] = body.enabled
    save_settings(SETTINGS)
    if agy_reuse_disabled:
        try:
            import antigravity_acp
            await antigravity_acp.invalidate_all_sessions()
        except Exception:
            pass
    return {"ok": True, "video_call_enabled": body.enabled}

# ── AI 生图开关 ───────────────────────────────────
@router.get("/api/settings/image-gen")
async def get_image_gen_setting():
    return {"image_gen_enabled": SETTINGS.get("image_gen_enabled", False)}

class ImageGenToggle(BaseModel):
    enabled: bool

@router.put("/api/settings/image-gen")
async def update_image_gen_setting(body: ImageGenToggle):
    SETTINGS["image_gen_enabled"] = body.enabled
    save_settings(SETTINGS)
    if agy_reuse_disabled:
        try:
            import antigravity_acp
            await antigravity_acp.invalidate_all_sessions()
        except Exception:
            pass
    return {"ok": True, "image_gen_enabled": body.enabled}

# ── CLI 工具调用开关（Gemini CLI / Antigravity CLI） ─────────────────
# ── AI song generation toggle ─────────────────────────────────
@router.get("/api/settings/song-gen")
async def get_song_gen_setting():
    return {"song_gen_enabled": SETTINGS.get("song_gen_enabled", False)}

class SongGenToggle(BaseModel):
    enabled: bool

@router.put("/api/settings/song-gen")
async def update_song_gen_setting(body: SongGenToggle):
    SETTINGS["song_gen_enabled"] = body.enabled
    save_settings(SETTINGS)
    if agy_reuse_disabled:
        try:
            import antigravity_acp
            await antigravity_acp.invalidate_all_sessions()
        except Exception:
            pass
    return {"ok": True, "song_gen_enabled": body.enabled}

# ── 微信桥接设置 ─────────────────────────────────
class WeChatBridgeSettingsUpdate(BaseModel):
    enabled: Optional[bool] = None
    transport: Optional[str] = None
    webhook_url: Optional[str] = None
    webhook_token: Optional[str] = None
    inbound_token: Optional[str] = None
    openclaw_home: Optional[str] = None
    context_stale_seconds: Optional[int] = None


class WeChatBridgeBindingCreate(BaseModel):
    source_type: Optional[str] = None
    source_id: Optional[str] = None
    ttl_seconds: Optional[int] = None


@router.get("/api/settings/wechat-bridge")
async def get_wechat_bridge_setting():
    from wechat_bridge import public_wechat_bindings
    from wechat_mode import public_wechat_modes

    openclaw_accounts = []
    openclaw_status_error = ""
    try:
        from openclaw_weixin import summarize_accounts

        openclaw_accounts = summarize_accounts(SETTINGS.get("wechat_bridge_openclaw_home") or None)
    except Exception as exc:
        openclaw_status_error = str(exc)

    pending = SETTINGS.get("wechat_bridge_pending_bindings")
    if not isinstance(pending, dict):
        pending = {}
    return {
        "wechat_bridge_enabled": SETTINGS.get("wechat_bridge_enabled", False),
        "wechat_bridge_transport": SETTINGS.get("wechat_bridge_transport", "webhook"),
        "wechat_bridge_webhook_url": SETTINGS.get("wechat_bridge_webhook_url", ""),
        "wechat_bridge_webhook_token": SETTINGS.get("wechat_bridge_webhook_token", ""),
        "wechat_bridge_inbound_token": SETTINGS.get("wechat_bridge_inbound_token", ""),
        "wechat_bridge_openclaw_home": SETTINGS.get("wechat_bridge_openclaw_home", ""),
        "wechat_bridge_context_stale_seconds": SETTINGS.get("wechat_bridge_context_stale_seconds", 15 * 60),
        "wechat_bridge_last_send": SETTINGS.get("wechat_bridge_last_send"),
        "openclaw_accounts": openclaw_accounts,
        "openclaw_status_error": openclaw_status_error,
        "bindings": public_wechat_bindings(settings=SETTINGS),
        "modes": public_wechat_modes(SETTINGS),
        "pending_bindings": list(pending.values()),
    }


@router.put("/api/settings/wechat-bridge")
async def update_wechat_bridge_setting(body: WeChatBridgeSettingsUpdate):
    if body.enabled is not None:
        SETTINGS["wechat_bridge_enabled"] = bool(body.enabled)
    if body.transport is not None:
        transport = body.transport.strip().lower()
        if transport not in ("webhook", "openclaw"):
            raise HTTPException(status_code=400, detail="transport must be webhook or openclaw")
        SETTINGS["wechat_bridge_transport"] = transport
    if body.webhook_url is not None:
        SETTINGS["wechat_bridge_webhook_url"] = body.webhook_url.strip()
    if body.webhook_token is not None:
        SETTINGS["wechat_bridge_webhook_token"] = body.webhook_token.strip()
    if body.inbound_token is not None:
        SETTINGS["wechat_bridge_inbound_token"] = body.inbound_token.strip()
    if body.openclaw_home is not None:
        SETTINGS["wechat_bridge_openclaw_home"] = body.openclaw_home.strip()
    if body.context_stale_seconds is not None:
        SETTINGS["wechat_bridge_context_stale_seconds"] = max(60, int(body.context_stale_seconds))
    save_settings(SETTINGS)
    if agy_reuse_disabled:
        try:
            import antigravity_acp
            await antigravity_acp.invalidate_all_sessions()
        except Exception:
            pass
    return {
        "ok": True,
        "wechat_bridge_enabled": SETTINGS.get("wechat_bridge_enabled", False),
        "wechat_bridge_transport": SETTINGS.get("wechat_bridge_transport", "webhook"),
        "wechat_bridge_webhook_url": SETTINGS.get("wechat_bridge_webhook_url", ""),
    }


@router.post("/api/settings/wechat-bridge/bindings")
async def create_wechat_bridge_binding(body: WeChatBridgeBindingCreate):
    from wechat_bridge import create_wechat_pending_binding, get_recorded_wechat_route

    route = get_recorded_wechat_route()
    source_type = (body.source_type or route.get("source_type") or "").strip()
    source_id = (body.source_id or route.get("source_id") or "").strip()
    if not source_type or not source_id:
        raise HTTPException(status_code=400, detail="source_type and source_id are required when no recent WeChat route exists")

    SETTINGS["wechat_bridge_enabled"] = True
    SETTINGS["wechat_bridge_transport"] = "openclaw"
    pending = create_wechat_pending_binding(
        source_type=source_type,
        source_id=source_id,
        ttl_seconds=body.ttl_seconds or 10 * 60,
        settings=SETTINGS,
    )
    save_settings(SETTINGS)
    if agy_reuse_disabled:
        try:
            import antigravity_acp
            await antigravity_acp.invalidate_all_sessions()
        except Exception:
            pass
    return {
        "ok": True,
        "code": pending["code"],
        "source_type": pending["source_type"],
        "source_id": pending["source_id"],
        "expires_at": pending["expires_at"],
        "instruction": f"Send this in WeChat: bind {pending['code']}",
    }

@router.get("/api/settings/gemini-cli-tools")
async def get_gemini_cli_tools_setting():
    return {"gemini_cli_tools_enabled": SETTINGS.get("gemini_cli_tools_enabled", False)}

class GeminiCliToolsToggle(BaseModel):
    enabled: bool

@router.put("/api/settings/gemini-cli-tools")
async def update_gemini_cli_tools_setting(body: GeminiCliToolsToggle):
    SETTINGS["gemini_cli_tools_enabled"] = body.enabled
    save_settings(SETTINGS)
    if agy_reuse_disabled:
        try:
            import antigravity_acp
            await antigravity_acp.invalidate_all_sessions()
        except Exception:
            pass
    return {"ok": True, "gemini_cli_tools_enabled": body.enabled}

# ── 桌宠开关 ──────────────────────────────────────
@router.get("/api/settings/pet")
async def get_pet_setting():
    return {"pet_enabled": SETTINGS.get("pet_enabled", False)}

class PetToggle(BaseModel):
    enabled: bool

@router.put("/api/settings/pet")
async def update_pet_setting(body: PetToggle):
    SETTINGS["pet_enabled"] = body.enabled
    save_settings(SETTINGS)
    if agy_reuse_disabled:
        try:
            import antigravity_acp
            await antigravity_acp.invalidate_all_sessions()
        except Exception:
            pass
    return {"ok": True, "pet_enabled": body.enabled}

# ── 健康数据分享开关 ──────────────────────────────
@router.get("/api/settings/health-share")
async def get_health_share_setting():
    return {"health_share_enabled": SETTINGS.get("health_share_enabled", False)}

class HealthShareToggle(BaseModel):
    enabled: bool

@router.put("/api/settings/health-share")
async def update_health_share_setting(body: HealthShareToggle):
    SETTINGS["health_share_enabled"] = body.enabled
    save_settings(SETTINGS)
    if agy_reuse_disabled:
        try:
            import antigravity_acp
            await antigravity_acp.invalidate_all_sessions()
        except Exception:
            pass
    await manager.broadcast({
        "type": "health_share_changed",
        "data": {"health_share_enabled": body.enabled},
    })
    await manager.broadcast({
        "type": "capability_config_changed",
        "data": {"key": "health_context", "enabled": body.enabled},
    })
    return {"ok": True, "health_share_enabled": body.enabled}

# ── 世界书 ────────────────────────────────────────
class WorldBookUpdate(BaseModel):
    ai_persona: str = ""
    user_persona: str = ""
    system_prompt: str = ""
    system_prompt_enabled: bool = True
    ai_name: str = "AI"
    user_name: str = "你"
    persona_schema_version: int = 1
    ai_persona_sections: Dict[str, str] = Field(default_factory=dict)
    user_persona_sections: Dict[str, str] = Field(default_factory=dict)
    creative_rules: str = ""
    persona_section_locks: Dict[str, Any] = Field(default_factory=dict)
    persona_evolution_enabled: bool = False

@router.get("/api/worldbook")
async def get_worldbook():
    return load_worldbook()

@router.put("/api/worldbook")
async def update_worldbook(body: WorldBookUpdate):
    current = load_worldbook()
    payload = body.model_dump() if hasattr(body, "model_dump") else body.dict()
    current.update(payload)
    save_worldbook(current)
    active_image_preset = resolve_openai_image_preset()
    return {
        "ok": True,
        "image_gen_api_presets": get_image_gen_presets(),
        "image_gen_active_preset_id": active_image_preset["id"] if active_image_preset else "",
    }

# ── 聊天状态 ──────────────────────────────────────
@router.get("/api/chat_status")
async def get_chat_status_api():
    return load_chat_status()

# ── TTS 语音合成 ──────────────────────────────────
class TTSRequest(BaseModel):
    text: str
    voice: str = ""
    msg_id: Optional[str] = None

@router.post("/api/tts")
async def tts_synthesize(body: TTSRequest):
    if body.voice.startswith("elevenlabs:") and not get_key("elevenlabs"):
        raise HTTPException(400, "未配置 ElevenLabs API Key")
    if body.voice.startswith(MINIMAX_VOICE_PREFIX) and not get_key("minimax"):
        return Response(content=json.dumps({"error": "未配置 MiniMax 订阅 Key"}), status_code=400, media_type="application/json")
    if not body.voice.startswith(("edge:", MINIMAX_VOICE_PREFIX, "elevenlabs:")) and not get_key("siliconflow"):
        return Response(content=json.dumps({"error": "未配置硅基流动 API Key"}), status_code=400, media_type="application/json")
    if not body.text.strip():
        return Response(content=json.dumps({"error": "文本不能为空"}), status_code=400, media_type="application/json")
    if not body.voice:
        return Response(content=json.dumps({"error": "未选择语音"}), status_code=400, media_type="application/json")
    try:
        audio_data = await _request_tts_audio(body.text.strip(), body.voice)
        if not audio_data:
            return Response(content=json.dumps({"error": "语音合成失败，请稍后重试"}), status_code=502, media_type="application/json")
        # 如果提供了 msg_id，将音频缓存到服务器
        if body.msg_id:
            import re
            safe_id = re.sub(r'[^a-zA-Z0-9_\-]', '', body.msg_id)
            if safe_id:
                cache_path = TTS_CACHE_DIR / f"{safe_id}.mp3"
                cache_path.write_bytes(audio_data)
                cleanup_tts_cache_dir(TTS_CACHE_DIR, TTS_CACHE_MAX_BYTES, skip={cache_path})
        return Response(content=audio_data, media_type="audio/mpeg")
    except Exception as e:
        return Response(content=json.dumps({"error": str(e)}), status_code=500, media_type="application/json")

@router.get("/api/tts/segments/{msg_id}")
async def tts_segments(msg_id: str):
    from theater_tts_cache import list_message_audio_segments
    if not re.fullmatch(r"[A-Za-z0-9_-]+", msg_id):
        raise HTTPException(400, "Invalid message id")
    return {"urls": [f"/api/tts/audio/{path.stem}"
                     for _, path in list_message_audio_segments(msg_id, TTS_CACHE_DIR)]}


@router.head("/api/tts/audio/{msg_id}")
@router.get("/api/tts/audio/{msg_id}")
async def tts_audio(msg_id: str):
    import re
    safe_id = re.sub(r'[^a-zA-Z0-9_\-]', '', msg_id)
    if not safe_id:
        return Response(status_code=404)
    cache_path = TTS_CACHE_DIR / f"{safe_id}.mp3"
    if safe_id.endswith('_expressive'):
        saved_path = EXPRESSIVE_VOICE_DIR / f"{safe_id}.mp3"
        if saved_path.exists():
            cache_path = saved_path
    if not cache_path.exists():
        return Response(status_code=404)
    return FileResponse(cache_path, media_type="audio/mpeg", filename=f"{safe_id}.mp3")

@router.head("/api/theater/tts/audio/{msg_id}")
@router.get("/api/theater/tts/audio/{msg_id}")
async def theater_tts_audio(msg_id: str):
    import re
    safe_id = re.sub(r'[^a-zA-Z0-9_\-]', '', msg_id)
    if not safe_id:
        return Response(status_code=404)
    cache_path = THEATER_TTS_CACHE_DIR / f"{safe_id}.mp3"
    if not cache_path.exists():
        return Response(status_code=404)
    return FileResponse(cache_path, media_type="audio/mpeg", filename=f"{safe_id}.mp3")

MINIMAX_VOICE_ID_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{7,255}$")


def _normalize_minimax_extra_voices(raw: Any, *, strict: bool = False) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        if strict:
            raise ValueError("MiniMax 扩展音色列表格式不正确")
        return []
    normalized: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            if strict:
                raise ValueError("MiniMax 扩展音色项格式不正确")
            continue
        name = str(item.get("name") or "").strip()[:80]
        voice_id = str(item.get("voice_id") or "").strip()
        if not name and not voice_id:
            continue
        if not voice_id:
            if strict:
                raise ValueError("请填写新增 MiniMax 音色的 voice_id，或删除空白行")
            continue
        if not MINIMAX_VOICE_ID_PATTERN.fullmatch(voice_id):
            if strict:
                raise ValueError(f"新增 MiniMax 音色「{name or voice_id}」的 voice_id 格式不正确")
            continue
        if voice_id in seen_ids:
            continue
        seen_ids.add(voice_id)
        normalized.append({"name": name, "voice_id": voice_id})
        if len(normalized) >= 50:
            break
    return normalized


def _normalize_siliconflow_voice_aliases(raw: Any) -> Dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    normalized: Dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, str):
            continue
        uri = key.strip()
        alias = value.strip()[:80]
        if not uri or len(uri) > 512 or not alias:
            continue
        normalized[uri] = alias
        if len(normalized) >= 200:
            break
    return normalized


def _merge_siliconflow_voice_aliases(existing: Any, updates: Any) -> Dict[str, str]:
    merged = _normalize_siliconflow_voice_aliases(existing)
    if not isinstance(updates, dict):
        return merged
    for key, value in updates.items():
        if not isinstance(key, str):
            continue
        uri = key.strip()
        if not uri or len(uri) > 512:
            continue
        alias = str(value or "").strip()[:80] if value is not None else ""
        if alias:
            if uri in merged or len(merged) < 200:
                merged[uri] = alias
        else:
            merged.pop(uri, None)
    return merged


def _siliconflow_voice_id(voice: Any) -> str:
    if not isinstance(voice, dict):
        return ""
    return str(voice.get("uri") or voice.get("customized_model_id") or voice.get("name") or "").strip()


def _decorate_siliconflow_voices(voices: list, aliases: Dict[str, str]) -> list[dict]:
    decorated: list[dict] = []
    for item in voices:
        if not isinstance(item, dict):
            continue
        vid = _siliconflow_voice_id(item)
        original_name = str(item.get("customName") or item.get("name") or vid).strip()
        alias = aliases.get(vid, "") if vid else ""
        decorated.append({
            **item,
            "id": vid,
            "provider": "siliconflow",
            "originalName": original_name,
            "alias": alias,
            "customName": alias or original_name,
        })
    return decorated


async def _fetch_siliconflow_voices() -> tuple[list[dict], str]:
    key = get_key("siliconflow")
    if not key:
        return [], ""
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(
                "https://api.siliconflow.cn/v1/audio/voice/list",
                headers={"Authorization": f"Bearer {key}"},
            )
        if resp.status_code != 200:
            return [], "硅基流动音色暂时不可用。"
        data = resp.json()
        raw_voices = data.get("result") or data.get("voices") or data.get("data") or []
        if not isinstance(raw_voices, list):
            raw_voices = []
        aliases = _normalize_siliconflow_voice_aliases(SETTINGS.get("siliconflow_voice_aliases"))
        return _decorate_siliconflow_voices(raw_voices, aliases), ""
    except Exception:
        return [], "硅基流动音色暂时不可用。"


class SiliconFlowVoiceAliasesUpdate(BaseModel):
    aliases: Dict[str, str] = Field(default_factory=dict)
    replace: bool = False


@router.get("/api/tts/voices")
async def tts_voice_list():
    eleven_voices = []
    eleven_error = ""
    selected_eleven_ids = list(dict.fromkeys(
        voice_id for sender in ("aion", "connor")
        if (voice_id := str(SETTINGS.get(f"elevenlabs_{sender}_voice_id") or "").strip())
    ))
    if SETTINGS.get("elevenlabs_tts_key") and selected_eleven_ids:
        catalog = {}
        try:
            catalog = {v["uri"]: v for v in await elevenlabs_tts.list_voices()}
        except RuntimeError as exc:
            eleven_error = str(exc)
        for voice_id in selected_eleven_ids:
            uri = elevenlabs_tts.VOICE_PREFIX + voice_id
            eleven_voices.append(catalog.get(uri) or {"uri": uri, "customName": voice_id, "provider": "elevenlabs"})
    edge_voices = [v for v in EDGE_VOICES if v["uri"] in SETTINGS.get("edge_tts_favorites", [])]
    minimax_voices = []
    if get_key("minimax"):
        try:
            from chatroom import get_chatroom_names
            _user_name, aion_name, connor_name = get_chatroom_names()
        except Exception:
            aion_name, connor_name = "AI", "第二AI"
        seen_minimax_ids: set[str] = set()
        for voice_id, name in (
            (str(SETTINGS.get("minimax_aion_voice_id") or "").strip(), aion_name),
            (str(SETTINGS.get("minimax_connor_voice_id") or "").strip(), connor_name),
        ):
            if voice_id and voice_id not in seen_minimax_ids:
                seen_minimax_ids.add(voice_id)
                minimax_voices.append({
                    "uri": f"{MINIMAX_VOICE_PREFIX}{voice_id}",
                    "customName": f"{name} · 克隆音色",
                    "provider": "minimax",
                })
        for item in _normalize_minimax_extra_voices(SETTINGS.get("minimax_extra_voices"), strict=False):
            voice_id = item["voice_id"]
            if voice_id in seen_minimax_ids:
                continue
            seen_minimax_ids.add(voice_id)
            minimax_voices.append({
                "uri": f"{MINIMAX_VOICE_PREFIX}{voice_id}",
                "customName": item["name"] or voice_id,
                "provider": "minimax",
            })
    sf_voices, sf_error = await _fetch_siliconflow_voices()
    combined_error = f"{sf_error}{eleven_error}"
    return {
        "voices": sf_voices + minimax_voices + eleven_voices + edge_voices,
        "error": combined_error,
    }


@router.get("/api/tts/siliconflow-voices")
async def siliconflow_voice_catalog():
    aliases = _normalize_siliconflow_voice_aliases(SETTINGS.get("siliconflow_voice_aliases"))
    if not get_key("siliconflow"):
        return {
            "voices": [],
            "aliases": aliases,
            "has_key": False,
            "error": "请先在下方「API 与基础账号」中配置硅基流动 API Key 并保存",
        }
    voices, error = await _fetch_siliconflow_voices()
    return {
        "voices": voices,
        "aliases": aliases,
        "has_key": True,
        "error": error,
    }


@router.put("/api/tts/siliconflow-voices/aliases")
async def update_siliconflow_voice_aliases(body: SiliconFlowVoiceAliasesUpdate):
    if body.replace:
        updated_aliases = _normalize_siliconflow_voice_aliases(body.aliases)
    else:
        updated_aliases = _merge_siliconflow_voice_aliases(
            SETTINGS.get("siliconflow_voice_aliases"),
            body.aliases,
        )
    SETTINGS["siliconflow_voice_aliases"] = updated_aliases
    save_settings(SETTINGS)
    if agy_reuse_disabled:
        try:
            import antigravity_acp
            await antigravity_acp.invalidate_all_sessions()
        except Exception:
            pass
    return {"ok": True, "aliases": updated_aliases}


@router.get("/api/tts/elevenlabs-voices")
async def elevenlabs_voice_catalog():
    try:
        return {"voices": await elevenlabs_tts.list_voices()}
    except RuntimeError as exc:
        raise HTTPException(502, str(exc)) from None


@router.get("/api/tts/edge-voices")
async def edge_voice_catalog():
    favorites = SETTINGS.get("edge_tts_favorites", [])
    return {"voices": [{**v, "favorite": v["uri"] in favorites} for v in EDGE_VOICES]}


class EdgeVoiceFavorite(BaseModel):
    voice: str
    favorite: bool


@router.put("/api/tts/edge-voices")
async def set_edge_voice_favorite(body: EdgeVoiceFavorite):
    if body.voice not in {v["uri"] for v in EDGE_VOICES}:
        raise HTTPException(400, "请选择列表中的 Edge 音色")
    favorites = set(SETTINGS.get("edge_tts_favorites", []))
    if body.favorite:
        favorites.add(body.voice)
    else:
        favorites.discard(body.voice)
    updated = {**SETTINGS, "edge_tts_favorites": [v["uri"] for v in EDGE_VOICES if v["uri"] in favorites]}
    save_settings(updated)
    SETTINGS["edge_tts_favorites"] = updated["edge_tts_favorites"]
    return await edge_voice_catalog()
