"""Personal Image Studio API routes."""

import asyncio
import json
import shutil
import tempfile
from pathlib import Path

from fastapi import APIRouter, Body, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from album import MAX_IMAGE_BYTES
from config import SETTINGS, get_key, validate_flowai_model
from flowai_image_gen import REFERENCE_LIMITS as FLOWAI_REFERENCE_LIMITS
from image_anchors import load_anchors, reference_path
from image_gen import (
    STUDIO_PROVIDERS,
    describe_image_routes,
    preset_supports_gif,
    resolve_openai_image_preset,
)
from image_studio import (
    ALLOWED_ASPECTS,
    MAX_REF_FILES,
    compose_dispatch_prompt,
    get_studio_store,
    job_manager,
    validate_reference_upload,
)

router = APIRouter(prefix="/api/image-studio", tags=["image-studio"])


def _parse_id_list(raw: str, label: str) -> list[str]:
    try:
        parsed = json.loads(raw or "[]")
    except ValueError as exc:
        raise HTTPException(400, f"{label}格式不正确") from exc
    if not isinstance(parsed, list):
        raise HTTPException(400, f"{label}格式不正确")
    return list(dict.fromkeys(str(item).strip() for item in parsed if str(item).strip()))


def _anchor_summary(anchor: dict) -> dict:
    image_url = str(anchor.get("image") or "")
    has_image = False
    if image_url:
        try:
            reference_path(image_url)
            has_image = True
        except ValueError:
            has_image = False
    return {
        "id": anchor.get("id", ""),
        "name": anchor.get("name", ""),
        "aliases": anchor.get("aliases", ""),
        "image": image_url if has_image else "",
        "has_image": has_image,
    }


def _provider_ref_limit(provider: str, flow_model: str) -> int:
    if provider == "flowai":
        return FLOWAI_REFERENCE_LIMITS.get(flow_model) or MAX_REF_FILES
    return MAX_REF_FILES


@router.get("/config")
async def studio_config():
    info = describe_image_routes()
    anchors = await load_anchors()
    return {
        **info,
        "anchors": [_anchor_summary(anchor) for anchor in anchors if anchor.get("name")],
        "jobs": job_manager.list_jobs(),
    }


@router.get("/items")
async def list_items(offset: int = Query(0, ge=0), limit: int = Query(40, ge=1, le=100)):
    return await asyncio.to_thread(get_studio_store().list_creations, offset=offset, limit=limit)


@router.post("/generate")
async def generate_studio_image(
    prompt: str = Form(...),
    provider: str = Form(...),
    flow_model: str = Form(""),
    openai_preset_id: str = Form(""),
    aspect: str = Form(""),
    output_format: str = Form(""),
    anchor_ids: str = Form("[]"),
    studio_ref_ids: str = Form("[]"),
    ref_purpose: str = Form(""),
    files: list[UploadFile] = File(default=[]),
):
    temp_dir: Path | None = None
    try:
        clean_prompt = prompt.strip()
        if not clean_prompt:
            raise HTTPException(400, "请输入画图提示词")
        clean_provider = provider.strip()
        if clean_provider not in STUDIO_PROVIDERS:
            raise HTTPException(400, "不支持的生图线路")
        clean_aspect = aspect.strip()
        if clean_aspect not in ALLOWED_ASPECTS:
            raise HTTPException(400, "不支持的画面比例")
        clean_format = output_format.strip().lower()
        if clean_format not in ("", "gif"):
            raise HTTPException(400, "不支持的输出格式")

        clean_flow_model = ""
        selected_preset: dict | None = None
        if clean_provider == "flowai":
            try:
                clean_flow_model = validate_flowai_model(
                    flow_model or SETTINGS.get("flowai_image_model") or "gpt_image2_5_flare"
                )
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
        elif clean_provider == "openai_api":
            try:
                selected_preset = resolve_openai_image_preset(openai_preset_id.strip() or None)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            if selected_preset is None:
                raise HTTPException(400, "请先在设置里添加自定义生图 API 线路")
            if clean_format == "gif" and not preset_supports_gif(selected_preset):
                raise HTTPException(400, "当前生图线路不支持 GIF，请使用支持动图的自定义图片 API。")
        elif clean_provider == "gemini":
            if not (get_key("gemini") or "").strip():
                raise HTTPException(400, "尚未配置 Gemini 生图 API Key")

        if clean_format == "gif" and clean_provider != "openai_api":
            raise HTTPException(400, "当前生图线路不支持 GIF，请使用支持动图的自定义图片 API。")

        selected_anchor_ids = _parse_id_list(anchor_ids, "人物锚点")
        selected_studio_refs = _parse_id_list(studio_ref_ids, "复用参考图")

        total_refs = len(selected_anchor_ids) + len(selected_studio_refs) + len(files)
        if total_refs > MAX_REF_FILES:
            raise HTTPException(400, f"参考图总数不能超过 {MAX_REF_FILES} 张")
        provider_limit = _provider_ref_limit(clean_provider, clean_flow_model)
        if total_refs > provider_limit:
            raise HTTPException(400, f"当前线路最多支持 {provider_limit} 张参考图")

        references: list[dict] = []
        anchor_names: list[str] = []
        if selected_anchor_ids:
            anchors_by_id = {str(a.get("id") or ""): a for a in await load_anchors()}
            for aid in selected_anchor_ids:
                anchor = anchors_by_id.get(aid)
                if not anchor:
                    raise HTTPException(400, "所选人物锚点不存在，请刷新后重试")
                try:
                    path = reference_path(anchor.get("image", ""))
                except ValueError as exc:
                    raise HTTPException(400, f"人物锚点「{anchor.get('name') or aid}」缺少有效照片：{exc}") from exc
                anchor_names.append(anchor["name"])
                references.append({"name": anchor["name"], "path": str(path)})

        clean_purpose = ref_purpose.strip()
        store = get_studio_store()
        for item_id in selected_studio_refs:
            path = await asyncio.to_thread(store.image_path, item_id)
            if path is None:
                raise HTTPException(400, "引用的画图室作品不存在或已被删除")
            references.append({
                "kind": "user_ref",
                "name": "",
                "purpose": clean_purpose,
                "path": str(path),
            })

        if files:
            temp_dir = Path(tempfile.mkdtemp(prefix="aionshome-studio-ref-"))
            for index, upload in enumerate(files, 1):
                data = await upload.read(MAX_IMAGE_BYTES + 1)
                try:
                    suffix = validate_reference_upload(data)
                except ValueError as exc:
                    raise HTTPException(400, str(exc)) from exc
                target = temp_dir / f"upload-{index}{suffix}"
                target.write_bytes(data)
                references.append({
                    "kind": "user_ref",
                    "name": "",
                    "purpose": clean_purpose,
                    "path": str(target),
                })

        dispatch_prompt = compose_dispatch_prompt(clean_prompt, clean_aspect)
        job = job_manager.start_job(
            prompt=clean_prompt,
            dispatch_prompt=dispatch_prompt,
            provider=clean_provider,
            flow_model=clean_flow_model,
            openai_preset_id=selected_preset["id"] if selected_preset else "",
            preset_name=selected_preset["name"] if selected_preset else "",
            aspect=clean_aspect,
            output_format=clean_format,
            references=references,
            anchor_names=anchor_names,
            temp_dir=temp_dir,
        )
        temp_dir = None  # Ownership transferred to job runner cleanup.
        return {"job": job}
    finally:
        for upload in files:
            await upload.close()
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)


@router.get("/jobs")
async def list_jobs():
    return {"jobs": job_manager.list_jobs()}


@router.get("/jobs/{job_id}")
async def get_job(job_id: str):
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(404, "生图任务不存在")
    return {"job": job}


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(job_id: str):
    job = job_manager.cancel_job(job_id)
    if not job:
        raise HTTPException(404, "生图任务不存在")
    return {"job": job}


@router.get("/images/{item_id}")
async def get_image(item_id: str):
    path = await asyncio.to_thread(get_studio_store().image_path, item_id)
    if path is None:
        raise HTTPException(404, "图片不存在")
    return FileResponse(path, headers={"Cache-Control": "public, max-age=31536000, immutable"})


@router.get("/images/{item_id}/thumbnail")
async def get_thumbnail(item_id: str):
    path = await asyncio.to_thread(get_studio_store().thumbnail_path, item_id)
    if path is None:
        raise HTTPException(404, "缩略图不存在")
    return FileResponse(path, media_type="image/webp", headers={"Cache-Control": "public, max-age=31536000, immutable"})


class SaveToAlbumBody(BaseModel):
    album_id: str = Field("family", pattern="^(family|aion|connor)$")


@router.post("/items/{item_id}/save-to-album")
async def save_item_to_album(item_id: str, body: SaveToAlbumBody | None = Body(default=None)):
    album_id = body.album_id if body else "family"
    try:
        photo = await asyncio.to_thread(get_studio_store().save_to_album, item_id, album_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not photo:
        raise HTTPException(404, "作品不存在或原图已丢失")
    return {"ok": True, "photo": photo}


@router.delete("/items/{item_id}")
async def delete_item(item_id: str):
    deleted = await asyncio.to_thread(get_studio_store().delete_creation, item_id)
    if not deleted:
        raise HTTPException(404, "作品不存在")
    return {"ok": True}
