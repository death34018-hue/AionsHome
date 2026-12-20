"""HTTP API routes for Windows desktop interactive presence."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from desktop_presence import desktop_presence_mgr
from ws import manager


router = APIRouter(prefix="/api/desktop-presence", tags=["desktop-presence"])


class DesktopConfigPatch(BaseModel):
    enabled_actions: Optional[dict[str, bool]] = None
    quiet_until: Optional[float] = Field(default=None, ge=0.0)
    dnd_processes: Optional[list[str]] = None


class QuietRequest(BaseModel):
    minutes: int = Field(default=60, ge=0, le=720)


class BoardReplyRequest(BaseModel):
    text: str = Field(default="", max_length=240)
    strokes: list[dict[str, Any]] = Field(default_factory=list)


class MusicYieldRequest(BaseModel):
    source: str = Field(default="web", max_length=40)


class DesktopTriggerRequest(BaseModel):
    action: str
    actor: str = "aion"
    text: str = ""
    shape: str = ""
    subject: str = ""
    strokes: list[Any] = Field(default_factory=list)
    keyword: str = ""
    mode: str = "tug_of_war"
    rest_mode: bool = False
    rest_message: str = ""
    duo_text: str = ""


@router.get("/status")
async def get_desktop_presence_status():
    return desktop_presence_mgr.status_payload()


@router.put("/config")
async def update_desktop_presence_config(body: DesktopConfigPatch):
    patch = body.model_dump(exclude_none=True)
    cfg = desktop_presence_mgr.save_config(patch)
    await manager.send_to_desktop({"type": "desktop_presence_config_changed", "data": cfg})
    return {"ok": True, "config": cfg}


@router.post("/quiet")
async def set_desktop_quiet(body: QuietRequest):
    cfg = await desktop_presence_mgr.set_quiet_mode(body.minutes)
    return {"ok": True, "config": cfg}


@router.post("/board-reply")
async def post_board_reply(body: BoardReplyRequest):
    result = await desktop_presence_mgr.handle_board_reply(text=body.text, strokes=body.strokes)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error") or "回复内容为空")
    return result


@router.post("/music/yield")
async def yield_desktop_music(body: MusicYieldRequest):
    return await desktop_presence_mgr.handle_web_music_playing(source=body.source)


@router.post("/trigger")
async def trigger_desktop_action(body: DesktopTriggerRequest):
    payload: dict[str, Any] = {
        "text": body.text,
        "shape": body.shape,
        "subject": body.subject,
        "keyword": body.keyword,
        "mode": body.mode,
        "rest_mode": body.rest_mode,
        "rest_message": body.rest_message,
    }
    if body.strokes:
        payload["strokes"] = body.strokes
    if body.action == "board" and body.duo_text:
        payload["entries"] = [
            {"actor": "aion", "text": body.text or "今天状态怎么样？"},
            {"actor": "connor", "text": body.duo_text},
        ]
    res = await desktop_presence_mgr.execute_action(
        body.action,
        actor=body.actor,
        payload=payload,
        source="manual",
        force=True,
    )
    if not res.get("ok") and res.get("error"):
        raise HTTPException(status_code=400, detail=res["error"])
    return res
