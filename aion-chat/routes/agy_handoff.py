"""Localhost-only bridge endpoints for AionsHome -> Desktop Antigravity handoffs."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from agy_handoff import CAPABILITY_KEY, agy_handoff_mgr, resolve_surprise_file
from capabilities import is_capability_enabled


router = APIRouter()

_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}


def _require_loopback(request: Request) -> None:
    client = request.client
    host = (client.host if client else "").strip().lower()
    if host not in _LOOPBACK_HOSTS:
        raise HTTPException(status_code=403, detail="loopback only")


class DispatchedBody(BaseModel):
    task_id: str = Field(min_length=1, max_length=120)
    ok: bool = True
    agy_conversation_id: str = Field(default="", max_length=200)
    error: str = Field(default="", max_length=1000)


class ReportBody(BaseModel):
    status: str = Field(default="done", max_length=32)
    summary: str = Field(min_length=1, max_length=4000)
    image_path: str = Field(default="", max_length=1000)
    artifact_dir: str = Field(default="", max_length=1000)
    url: str = Field(default="", max_length=1000)


@router.post("/api/agy-handoff/bridge/poll")
async def bridge_poll(request: Request):
    _require_loopback(request)
    agy_handoff_mgr.record_bridge_heartbeat()
    job = agy_handoff_mgr.poll_next_dispatch()
    return {
        "ok": True,
        "enabled": is_capability_enabled(CAPABILITY_KEY),
        "job": job,
    }


@router.post("/api/agy-handoff/bridge/dispatched")
async def bridge_dispatched(request: Request, body: DispatchedBody):
    _require_loopback(request)
    agy_handoff_mgr.record_bridge_heartbeat()
    try:
        task = agy_handoff_mgr.mark_dispatched(
            body.task_id,
            ok=body.ok,
            agy_conversation_id=body.agy_conversation_id,
            error=body.error,
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="task not found")
    return {"ok": True, "task": task}


@router.post("/api/agy-handoff/tasks/{task_id}/report")
async def report_task(request: Request, task_id: str, body: ReportBody):
    _require_loopback(request)
    try:
        result = agy_handoff_mgr.receive_report(
            task_id,
            status=body.status,
            summary=body.summary,
            image_path=body.image_path,
            artifact_dir=body.artifact_dir,
            url=body.url,
            trigger_review=True,
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="task not found")
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return result


@router.get("/api/agy-handoff/status")
async def handoff_status(request: Request):
    _require_loopback(request)
    return {
        "ok": True,
        "enabled": is_capability_enabled(CAPABILITY_KEY),
        "bridge_online": agy_handoff_mgr.is_bridge_online(),
        "recent_tasks": agy_handoff_mgr.list_tasks(limit=20),
    }


@router.get("/surprises/{rel_path:path}")
async def serve_surprise_file(rel_path: str):
    target = resolve_surprise_file(rel_path)
    if target is None:
        raise HTTPException(status_code=404, detail="surprise file not found")
    return FileResponse(
        target,
        headers={
            "Cache-Control": "private, max-age=3600",
            "X-Content-Type-Options": "nosniff",
        },
    )
