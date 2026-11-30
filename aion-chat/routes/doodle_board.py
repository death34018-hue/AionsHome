"""HTTP routes for the shared three-person doodle board and memory wall."""

from __future__ import annotations

import base64
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from chatroom import get_chatroom_names
from doodle_board import BOARD_THEMES, DoodleBoardStore, doodle_board_store
from doodle_board_ai import summon_actors
from ws import manager


router = APIRouter(prefix="/api/doodle-board", tags=["doodle-board"])
store: DoodleBoardStore = doodle_board_store


def _actor_names_map() -> dict[str, str]:
    user_name, ai_name, companion_name = get_chatroom_names()
    return {"user": user_name, "aion": ai_name, "connor": companion_name}


def _decode_data_url(data_url: str | None) -> bytes | None:
    raw = str(data_url or "").strip()
    if not raw:
        return None
    if "," in raw and raw.startswith("data:"):
        raw = raw.split(",", 1)[1]
    try:
        return base64.b64decode(raw, validate=True)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail="画布截图编码无效") from exc


async def _broadcast_board(board_id: str, reason: str, actor: str = "user") -> None:
    try:
        await manager.broadcast(
            {
                "type": "doodle_board_updated",
                "data": {"board_id": board_id, "reason": reason, "actor": actor},
            }
        )
    except Exception:
        pass


def _state_payload(current_store: DoodleBoardStore) -> dict[str, Any]:
    active = current_store.get_or_create_active_board()
    detail = current_store.get_board_detail(active["id"])
    wall = current_store.list_archived_boards(limit=1)
    return {
        "board": detail,
        "themes": BOARD_THEMES,
        "actors": _actor_names_map(),
        "magnets": current_store.list_magnets(),
        "wall_count": wall["total"],
    }


class BoardPatch(BaseModel):
    title: Optional[str] = None
    theme: Optional[str] = None


class ItemCreate(BaseModel):
    kind: str
    author: str = "user"
    payload: dict[str, Any] = Field(default_factory=dict)


class ItemPatch(BaseModel):
    payload: dict[str, Any] = Field(default_factory=dict)
    z_index: Optional[int] = None


class UndoRequest(BaseModel):
    author: Optional[str] = None


class ArchiveAndNewRequest(BaseModel):
    actor: str = "user"
    archive_title: Optional[str] = None
    archive_note: str = ""
    new_title: str = ""
    new_theme: Optional[str] = None
    snapshot_data_url: Optional[str] = None


class MagnetCreate(BaseModel):
    title: str = "我的磁贴"
    author: str = "user"
    size: int = 16
    palette: dict[str, str] = Field(default_factory=dict)
    grid: list[str] = Field(default_factory=list)


class SummonRequest(BaseModel):
    target: str
    prompt: str = ""
    canvas_data_url: Optional[str] = None


@router.get("/state")
async def get_doodle_board_state():
    return _state_payload(store)


@router.patch("/boards/{board_id}")
async def patch_board(board_id: str, body: BoardPatch):
    try:
        board = store.update_board(board_id, title=body.title, theme=body.theme)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await _broadcast_board(board["id"], "board_updated")
    return _state_payload(store)


@router.post("/boards/{board_id}/items")
async def create_board_item(board_id: str, body: ItemCreate):
    try:
        item = store.add_item(board_id, body.kind, body.author, body.payload)
    except ValueError as exc:
        status = 404 if "不存在" in str(exc) else 400
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    await _broadcast_board(board_id, "item_added", item["author"])
    return {"item": item, "board": store.get_board_detail(board_id)}


@router.patch("/boards/{board_id}/items/{item_id}")
async def patch_board_item(board_id: str, item_id: str, body: ItemPatch):
    patch = dict(body.payload)
    if body.z_index is not None:
        patch["z_index"] = body.z_index
    try:
        item = store.update_item(board_id, item_id, patch)
    except ValueError as exc:
        status = 404 if "不存在" in str(exc) else 400
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    await _broadcast_board(board_id, "item_updated", item["author"])
    return {"item": item, "board": store.get_board_detail(board_id)}


@router.delete("/boards/{board_id}/items/{item_id}")
async def delete_board_item(board_id: str, item_id: str):
    if not store.delete_item(board_id, item_id):
        raise HTTPException(status_code=404, detail="画布元素不存在")
    await _broadcast_board(board_id, "item_deleted")
    return {"ok": True, "board": store.get_board_detail(board_id)}


@router.post("/boards/{board_id}/undo")
async def undo_board_item(board_id: str, body: Optional[UndoRequest] = None):
    if store.get_board_detail(board_id) is None:
        raise HTTPException(status_code=404, detail="画布不存在")
    author = body.author if body else None
    removed = store.undo_last_item(board_id, author=author)
    if removed:
        await _broadcast_board(board_id, "item_undone")
    return {"removed": removed, "board": store.get_board_detail(board_id)}


@router.post("/boards/{board_id}/redo")
async def redo_board_item(board_id: str):
    if store.get_board_detail(board_id) is None:
        raise HTTPException(status_code=404, detail="画布不存在")
    restored = store.redo_last_item(board_id)
    if restored:
        await _broadcast_board(board_id, "item_redone", restored.get("author", "user"))
    return {"restored": restored, "board": store.get_board_detail(board_id)}


@router.post("/boards/{board_id}/clear")
async def clear_board_items(board_id: str):
    try:
        removed_count = store.clear_board(board_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await _broadcast_board(board_id, "board_cleared")
    return {"removed_count": removed_count, "board": store.get_board_detail(board_id)}


@router.post("/boards/{board_id}/archive-and-new")
async def archive_and_open_new(board_id: str, body: ArchiveAndNewRequest):
    snapshot_bytes = _decode_data_url(body.snapshot_data_url)
    try:
        result = store.archive_and_create_board(
            board_id,
            actor=body.actor,
            archive_title=body.archive_title,
            archive_note=body.archive_note,
            new_title=body.new_title,
            new_theme=body.new_theme,
            snapshot_bytes=snapshot_bytes,
        )
    except ValueError as exc:
        status = 404 if "不存在" in str(exc) else 400
        raise HTTPException(status_code=status, detail=str(exc)) from exc

    active = result["active_board"]
    actors = _actor_names_map()
    actor_name = actors.get(active["created_by"], actors["user"])
    store.add_activity(active["id"], active["created_by"], f"{actor_name}开启了新画布《{active['title']}》")
    await _broadcast_board(active["id"], "board_archived_and_new", active["created_by"])
    wall = store.list_archived_boards(limit=1)
    return {
        "archived_board": result["archived_board"],
        "board": store.get_board_detail(active["id"]),
        "wall_count": wall["total"],
    }


@router.get("/wall")
async def list_memory_wall(limit: int = Query(60, ge=1, le=100), offset: int = Query(0, ge=0)):
    return store.list_archived_boards(limit=limit, offset=offset)


@router.get("/wall/{board_id}")
async def get_wall_board(board_id: str):
    detail = store.get_board_detail(board_id)
    if detail is None or detail.get("status") != "archived":
        raise HTTPException(status_code=404, detail="纪念墙记录不存在")
    return detail


@router.post("/wall/{board_id}/restore")
async def restore_wall_board(board_id: str):
    try:
        restored = store.restore_archived_board(board_id, actor="user")
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    store.add_activity(restored["id"], "user", f"从纪念墙挂回了《{restored['title']}》")
    await _broadcast_board(restored["id"], "board_restored")
    return _state_payload(store)


@router.delete("/wall/{board_id}")
async def remove_wall_board(board_id: str):
    if not store.delete_archived_board(board_id):
        raise HTTPException(status_code=404, detail="纪念墙记录不存在")
    wall = store.list_archived_boards(limit=1)
    return {"ok": True, "wall_count": wall["total"]}


@router.get("/snapshots/{filename}")
async def read_board_snapshot(filename: str):
    path = store.snapshot_path(filename)
    if path is None:
        raise HTTPException(status_code=404, detail="画布快照不存在")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})


@router.get("/magnets")
async def list_pixel_magnets():
    return {"magnets": store.list_magnets()}


@router.post("/magnets")
async def create_pixel_magnet(body: MagnetCreate):
    try:
        magnet = store.save_magnet(
            title=body.title,
            author=body.author,
            size=body.size,
            palette=body.palette,
            grid=body.grid,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"magnet": magnet, "magnets": store.list_magnets()}


@router.delete("/magnets/{magnet_id}")
async def remove_pixel_magnet(magnet_id: str):
    if not store.delete_magnet(magnet_id):
        raise HTTPException(status_code=404, detail="像素磁贴不存在")
    return {"ok": True, "magnets": store.list_magnets()}


@router.post("/summon")
async def summon_board_actors(body: SummonRequest):
    png_bytes = _decode_data_url(body.canvas_data_url)
    try:
        result = await summon_actors(
            body.target,
            prompt=body.prompt,
            canvas_png_bytes=png_bytes,
            store=store,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"召唤画手失败：{exc}") from exc
    return result
