from typing import Any, Optional
import time

from fastapi import APIRouter, Query
from pydantic import BaseModel

import xhs_lite


router = APIRouter(prefix="/api/xhs-lite", tags=["xhs-lite"])


class XhsActorConfig(BaseModel):
    enabled: Optional[bool] = None


class XhsConfigUpdate(BaseModel):
    enabled: Optional[bool] = None
    auto_enabled: Optional[bool] = None
    backend: Optional[str] = None
    phone_serial: Optional[str] = None
    phone_adb_libusb: Optional[bool] = None
    phone_return_home_after: Optional[bool] = None
    phone_browse_scrolls: Optional[int] = None
    free_roam_enabled: Optional[bool] = None
    share_interesting_to_chat: Optional[bool] = None
    parse_user_shared_links: Optional[bool] = None
    min_auto_roam_interval_minutes: Optional[int] = None
    max_auto_roams_per_day: Optional[int] = None
    max_writes_per_day: Optional[int] = None
    risk_cooldown_minutes: Optional[int] = None
    cookie: Optional[str] = None
    clear_cookie: Optional[bool] = None
    target_user_id: Optional[str] = None
    target_resolved_user_id: Optional[str] = None
    target_xsec_token: Optional[str] = None
    target_nickname: Optional[str] = None
    target_profile_url: Optional[str] = None
    task_instruction: Optional[str] = None
    use_following_list: Optional[bool] = None
    max_following_pages: Optional[int] = None
    allow_write_comments: Optional[bool] = None
    read_delay_min_seconds: Optional[float] = None
    read_delay_max_seconds: Optional[float] = None
    write_delay_seconds: Optional[float] = None
    max_comments_for_prompt: Optional[int] = None
    max_images_for_prompt: Optional[int] = None
    comment_signature_template: Optional[str] = None
    mention_include_comment_replies: Optional[bool] = None
    no_proxy: Optional[bool] = None
    browser_no_proxy: Optional[bool] = None
    mention_in_auto_roam: Optional[bool] = None
    actors: Optional[dict[str, XhsActorConfig]] = None


class XhsRunRequest(BaseModel):
    actor: str = "aion"
    mode: str = "profile"


class XhsMentionRunRequest(BaseModel):
    actor: str = "aion"
    message_id: str = ""


class XhsResolveLinkRequest(BaseModel):
    url: str = ""
    text: str = ""


@router.get("/config")
async def get_config():
    return xhs_lite.public_config()


@router.put("/config")
async def update_config(body: XhsConfigUpdate):
    updates: dict[str, Any] = {}
    for key in (
        "enabled",
        "auto_enabled",
        "phone_serial",
        "phone_adb_libusb",
        "phone_return_home_after",
        "free_roam_enabled",
        "share_interesting_to_chat",
        "parse_user_shared_links",
        "target_user_id",
        "target_resolved_user_id",
        "target_xsec_token",
        "target_nickname",
        "target_profile_url",
        "task_instruction",
        "use_following_list",
        "allow_write_comments",
        "comment_signature_template",
        "mention_include_comment_replies",
        "no_proxy",
        "mention_in_auto_roam",
    ):
        value = getattr(body, key)
        if value is not None:
            updates[key] = value
    if body.no_proxy is None and body.browser_no_proxy is not None:
        updates["no_proxy"] = bool(body.browser_no_proxy)
    if body.backend is not None:
        mode_val = str(body.backend).strip().lower()
        if mode_val in ("phone_adb", "api_worker"):
            updates["backend"] = mode_val
    if body.phone_browse_scrolls is not None:
        updates["phone_browse_scrolls"] = max(1, min(4, int(body.phone_browse_scrolls)))
    if body.min_auto_roam_interval_minutes is not None:
        updates["min_auto_roam_interval_minutes"] = max(5, min(1440, int(body.min_auto_roam_interval_minutes)))
    if body.max_auto_roams_per_day is not None:
        updates["max_auto_roams_per_day"] = max(1, min(30, int(body.max_auto_roams_per_day)))
    if body.max_writes_per_day is not None:
        updates["max_writes_per_day"] = max(1, min(30, int(body.max_writes_per_day)))
    if body.risk_cooldown_minutes is not None:
        updates["risk_cooldown_minutes"] = max(10, min(1440, int(body.risk_cooldown_minutes)))
    if body.max_following_pages is not None:
        updates["max_following_pages"] = max(1, min(10, int(body.max_following_pages)))
    if body.read_delay_min_seconds is not None:
        updates["read_delay_min_seconds"] = max(1.5, min(30.0, float(body.read_delay_min_seconds)))
    if body.read_delay_max_seconds is not None:
        min_ref = float(updates.get("read_delay_min_seconds") or xhs_lite.load_config().get("read_delay_min_seconds") or 2.5)
        updates["read_delay_max_seconds"] = max(min_ref + 1.0, min(60.0, float(body.read_delay_max_seconds)))
    if body.write_delay_seconds is not None:
        updates["write_delay_seconds"] = max(8.0, min(120.0, float(body.write_delay_seconds)))
    if body.max_comments_for_prompt is not None:
        updates["max_comments_for_prompt"] = max(5, min(50, int(body.max_comments_for_prompt)))
    if body.max_images_for_prompt is not None:
        updates["max_images_for_prompt"] = max(0, min(6, int(body.max_images_for_prompt)))
    if body.clear_cookie:
        updates["cookie"] = ""
    elif body.cookie is not None and body.cookie.strip():
        updates["cookie"] = body.cookie.strip()
    if body.actors is not None:
        updates["actors"] = {
            actor: actor_cfg.dict(exclude_none=True)
            for actor, actor_cfg in body.actors.items()
            if actor in ("aion", "connor")
        }
    xhs_lite.save_config(updates)
    return {"ok": True, "config": xhs_lite.public_config()}


@router.get("/phone-status")
async def phone_status():
    import phone_adb

    cfg = xhs_lite.load_config()
    serial = str(cfg.get("phone_serial") or "").strip()
    use_libusb = bool(cfg.get("phone_adb_libusb", True))
    status = await phone_adb.get_device_status(serial, use_libusb=use_libusb)
    try:
        devices = await phone_adb.list_devices(use_libusb=use_libusb, retry_on_empty=False)
    except Exception:
        devices = []
    return {"ok": True, "backend": cfg.get("backend") or "api_worker", "status": status, "devices": devices}


@router.post("/check-login")
async def check_login():
    try:
        result = await xhs_lite.check_login()
        account = {
            "logged_in": bool(result.get("logged_in")),
            "nickname": result.get("nickname") or "",
            "user_id": result.get("user_id") or "",
            "red_id": result.get("red_id") or "",
        }
        xhs_lite.save_config({
            "logged_in_nickname": account["nickname"],
            "logged_in_user_id": account["user_id"],
            "logged_in_red_id": account["red_id"],
            "last_login_check_at": time.time(),
        })
        return {"ok": True, "account": account}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@router.post("/clear-risk-cooldown")
async def clear_risk_cooldown():
    risk_status = xhs_lite.clear_circuit_breaker()
    return {"ok": True, "risk_status": risk_status}


@router.post("/resolve-link")
async def resolve_link(body: XhsResolveLinkRequest):
    url = str(body.url or "").strip()
    if not url and body.text:
        urls = xhs_lite.extract_xhs_urls(body.text, limit=1)
        url = urls[0] if urls else ""
    if not url or not xhs_lite.is_xhs_url(url):
        return {"ok": False, "error": "未提供有效的小红书链接"}
    card = await xhs_lite.resolve_xhs_share_card(url, raw_text=body.text or url, shared_by="user")
    return {"ok": True, "card": card}


@router.get("/followings")
async def followings():
    try:
        users = await xhs_lite.list_followings()
        return {"ok": True, "users": users}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "users": []}


@router.post("/run-once")
async def run_once(body: XhsRunRequest):
    try:
        mode = str(body.mode or "profile").strip().lower()
        if mode not in {"profile", "free", "auto"}:
            mode = "profile"
        result = await xhs_lite.run_actor_roam(
            body.actor,
            manual=True,
            mode=mode,
            deliver_outputs=True,
        )
        return {"ok": True, "result": result}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@router.post("/check-mentions")
async def check_mentions():
    try:
        data = await xhs_lite.check_mentions()
        return {"ok": True, **data}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@router.post("/run-mention")
async def run_mention(body: XhsMentionRunRequest):
    try:
        result = await xhs_lite.run_actor_mention_reply(
            body.actor,
            message_id=body.message_id,
            manual=True,
        )
        return {"ok": True, "result": result}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@router.get("/logs")
async def logs(limit: int = Query(default=50, ge=1, le=300)):
    return {"items": xhs_lite.read_logs(limit)}
