"""Personal Image Studio store, reference validation, and async job manager."""

import asyncio
import io
import json
import re
import shutil
import sqlite3
import time
import uuid
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from album import IMAGE_EXTENSIONS, MAX_IMAGE_BYTES, get_album_store, use_generated_image_sink
from config import IMAGE_STUDIO_DIR
import image_gen

ALLOWED_ASPECTS = ("", "1:1", "3:4", "4:3", "9:16", "16:9", "2:3", "3:2", "21:9")
ALLOWED_UPLOAD_FORMATS = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}
MAX_REF_FILES = 16
MAX_JOBS_KEPT = 24
_ASPECT_TOKEN_RE = re.compile(r"(?<!\d)(21:9|16:9|3:2|4:3|1:1|3:4|2:3|9:16|2:1|1:2)(?!\d)")


class ImageStudioStore:
    """Dedicated SQLite + filesystem store for personal studio generations."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.images_dir = self.root / "images"
        self.thumbnails_dir = self.root / "thumbnails"
        for directory in (self.images_dir, self.thumbnails_dir):
            directory.mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / "studio.sqlite3"
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                """CREATE TABLE IF NOT EXISTS creations (
                    id TEXT PRIMARY KEY,
                    filename TEXT NOT NULL UNIQUE,
                    prompt TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    model TEXT NOT NULL,
                    aspect TEXT NOT NULL DEFAULT '',
                    output_format TEXT NOT NULL DEFAULT '',
                    anchor_names TEXT NOT NULL DEFAULT '[]',
                    ref_count INTEGER NOT NULL DEFAULT 0,
                    width INTEGER NOT NULL,
                    height INTEGER NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    created_at REAL NOT NULL
                )"""
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS creations_recent ON creations(created_at DESC, id DESC)"
            )

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.db_path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _creation(row) -> dict:
        item = dict(row)
        try:
            anchors = json.loads(item.get("anchor_names") or "[]")
            item["anchor_names"] = anchors if isinstance(anchors, list) else []
        except ValueError:
            item["anchor_names"] = []
        item["url"] = f"/api/image-studio/images/{item['id']}"
        item["thumbnail_url"] = f"/api/image-studio/images/{item['id']}/thumbnail"
        return item

    def _safe_file(self, directory: Path, name: str) -> Path | None:
        safe_name = Path(name).name if name else ""
        if not safe_name or safe_name != name or safe_name in (".", ".."):
            return None
        root = directory.resolve()
        target = (root / safe_name).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            return None
        return target

    def save_creation(
        self,
        data: bytes,
        *,
        prompt: str,
        provider: str,
        model: str,
        aspect: str = "",
        output_format: str = "",
        anchor_names: list[str] | None = None,
        ref_count: int = 0,
    ) -> dict:
        if not data or len(data) > MAX_IMAGE_BYTES:
            raise ValueError("生成图片大小异常，无法保存")
        try:
            with Image.open(io.BytesIO(data)) as image:
                ext = IMAGE_EXTENSIONS.get(image.format)
                if not ext:
                    raise ValueError("不支持的图片格式")
                if image.width * image.height > 40_000_000:
                    raise ValueError("图片像素过大")
                image.load()
                thumbnail = ImageOps.exif_transpose(image)
                width, height = thumbnail.size
                thumbnail.thumbnail((480, 480), Image.Resampling.LANCZOS)
                if thumbnail.mode not in ("RGB", "RGBA"):
                    thumbnail = thumbnail.convert("RGB")
                thumb_bytes = io.BytesIO()
                thumbnail.save(thumb_bytes, "WEBP", quality=78)
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
            raise ValueError("生成结果不是有效图片") from exc

        item_id = uuid.uuid4().hex
        filename = f"{item_id}.{ext}"
        (self.images_dir / filename).write_bytes(data)
        (self.thumbnails_dir / f"{item_id}.webp").write_bytes(thumb_bytes.getvalue())

        now = time.time()
        clean_anchors = [str(name).strip() for name in (anchor_names or []) if str(name).strip()]
        with self._connect() as db:
            db.execute(
                """INSERT INTO creations
                   (id, filename, prompt, provider, model, aspect, output_format,
                    anchor_names, ref_count, width, height, size_bytes, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    item_id,
                    filename,
                    prompt,
                    provider,
                    model,
                    aspect,
                    output_format,
                    json.dumps(clean_anchors, ensure_ascii=False),
                    int(ref_count),
                    width,
                    height,
                    len(data),
                    now,
                ),
            )
        return self.get_creation(item_id)

    def get_creation(self, item_id: str) -> dict | None:
        if not item_id or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", item_id):
            return None
        with self._connect() as db:
            row = db.execute("SELECT * FROM creations WHERE id=?", (item_id,)).fetchone()
        return self._creation(row) if row else None

    def list_creations(self, *, offset: int = 0, limit: int = 40) -> dict:
        safe_limit = min(max(int(limit), 1), 100)
        safe_offset = max(int(offset), 0)
        with self._connect() as db:
            total = db.execute("SELECT COUNT(*) FROM creations").fetchone()[0]
            rows = db.execute(
                "SELECT * FROM creations ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                (safe_limit, safe_offset),
            ).fetchall()
        return {"items": [self._creation(row) for row in rows], "total": total}

    def image_path(self, item_id: str) -> Path | None:
        item = self.get_creation(item_id)
        if not item:
            return None
        return self._safe_file(self.images_dir, item["filename"])

    def thumbnail_path(self, item_id: str) -> Path | None:
        if not self.get_creation(item_id):
            return None
        return self._safe_file(self.thumbnails_dir, f"{item_id}.webp")

    def delete_creation(self, item_id: str) -> bool:
        item = self.get_creation(item_id)
        if not item:
            return False
        with self._connect() as db:
            db.execute("DELETE FROM creations WHERE id=?", (item_id,))
        for target in (
            self._safe_file(self.images_dir, item["filename"]),
            self._safe_file(self.thumbnails_dir, f"{item_id}.webp"),
        ):
            if target is not None:
                try:
                    target.unlink()
                except OSError:
                    pass
        return True

    def save_to_album(self, item_id: str, album_id: str = "family") -> dict | None:
        item = self.get_creation(item_id)
        if not item:
            return None
        path = self._safe_file(self.images_dir, item["filename"])
        if path is None:
            return None
        data = path.read_bytes()
        return get_album_store().save_photo(
            data,
            source="generated",
            actor="user",
            kind="draw",
            prompt=item["prompt"],
            model=item["model"],
            album_id=album_id,
        )


@lru_cache(maxsize=1)
def get_studio_store() -> ImageStudioStore:
    return ImageStudioStore(IMAGE_STUDIO_DIR)


def validate_reference_upload(data: bytes) -> str:
    """Validate uploaded reference image bytes and return a safe file suffix."""
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise ValueError("参考图大小需在 40 MB 以内且不能为空")
    try:
        with Image.open(io.BytesIO(data)) as photo:
            suffix = ALLOWED_UPLOAD_FORMATS.get(photo.format)
            if not suffix:
                raise ValueError("参考图仅支持 JPG、PNG 或 WebP")
            photo.verify()
        return suffix
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("无法读取参考图，请重新选择 JPG、PNG 或 WebP 图片") from exc


def compose_dispatch_prompt(prompt: str, aspect: str) -> str:
    """Append aspect guidance cleanly when not already specified in prompt."""
    text = str(prompt or "").strip()
    ratio = str(aspect or "").strip()
    if not ratio or _ASPECT_TOKEN_RE.search(text.replace("：", ":")):
        return text
    return f"{text}\nAspect ratio: {ratio}"


class StudioJobManager:
    """In-memory async job registry so mobile requests never time out mid-generation."""

    def __init__(self):
        self._jobs: dict[str, dict] = {}
        self._tasks: dict[str, asyncio.Task] = {}

    def _prune(self):
        finished = [
            (job_id, job["created_at"])
            for job_id, job in self._jobs.items()
            if job["status"] != "running"
        ]
        if len(finished) <= MAX_JOBS_KEPT:
            return
        finished.sort(key=lambda pair: pair[1])
        for job_id, _ in finished[: len(finished) - MAX_JOBS_KEPT]:
            self._jobs.pop(job_id, None)
            self._tasks.pop(job_id, None)

    @staticmethod
    def _public_job(job: dict) -> dict:
        return {
            "id": job["id"],
            "status": job["status"],
            "prompt": job["prompt"],
            "provider": job["provider"],
            "flow_model": job["flow_model"],
            "openai_preset_id": job.get("openai_preset_id", ""),
            "preset_name": job.get("preset_name", ""),
            "model": job["model"],
            "aspect": job["aspect"],
            "output_format": job["output_format"],
            "anchor_names": list(job["anchor_names"]),
            "ref_count": job["ref_count"],
            "created_at": job["created_at"],
            "finished_at": job["finished_at"],
            "error": job["error"],
            "item": dict(job["item"]) if job["item"] else None,
        }

    def list_jobs(self) -> list[dict]:
        jobs = sorted(self._jobs.values(), key=lambda j: j["created_at"], reverse=True)
        return [self._public_job(job) for job in jobs]

    def get_job(self, job_id: str) -> dict | None:
        job = self._jobs.get(job_id)
        return self._public_job(job) if job else None

    def start_job(
        self,
        *,
        prompt: str,
        dispatch_prompt: str,
        provider: str,
        flow_model: str = "",
        openai_preset_id: str = "",
        preset_name: str = "",
        aspect: str = "",
        output_format: str = "",
        references: list[dict] | None = None,
        anchor_names: list[str] | None = None,
        temp_dir: Path | None = None,
    ) -> dict:
        job_id = uuid.uuid4().hex
        model_label = image_gen.route_model_label(
            provider,
            flow_model or None,
            openai_preset_id or None,
        )
        refs = list(references or [])
        names = list(anchor_names or [])
        job = {
            "id": job_id,
            "status": "running",
            "prompt": prompt,
            "provider": provider,
            "flow_model": flow_model,
            "openai_preset_id": openai_preset_id,
            "preset_name": preset_name,
            "model": model_label,
            "aspect": aspect,
            "output_format": output_format,
            "anchor_names": names,
            "ref_count": len(refs),
            "created_at": time.time(),
            "finished_at": None,
            "error": "",
            "item": None,
        }
        self._jobs[job_id] = job
        self._prune()

        async def runner():
            captured = {}
            store = get_studio_store()
            token = image_gen._model_label_override.set(model_label)

            async def sink(data, *, prompt: str, model: str, actor: str = "", kind: str = "draw", reference_bytes=None):
                item = await asyncio.to_thread(
                    store.save_creation,
                    data,
                    prompt=job["prompt"],
                    provider=provider,
                    model=model or model_label,
                    aspect=aspect,
                    output_format=output_format,
                    anchor_names=names,
                    ref_count=len(refs),
                )
                captured["item"] = item
                return "studio/" + item["filename"]

            try:
                with use_generated_image_sink(sink):
                    result = await image_gen.generate_image(
                        dispatch_prompt,
                        is_selfie=False,
                        source_identity="user",
                        references=refs or None,
                        raise_errors=True,
                        flow_model=flow_model if provider == "flowai" else None,
                        output_format=output_format or None,
                        provider=provider,
                        openai_preset_id=openai_preset_id or None,
                    )
                if not result or not captured.get("item"):
                    raise RuntimeError("生图服务未返回图片，请稍后重试")
                job["status"] = "done"
                job["item"] = captured["item"]
                job["finished_at"] = time.time()
            except asyncio.CancelledError:
                job["status"] = "cancelled"
                job["error"] = "已取消生图"
                job["finished_at"] = time.time()
            except Exception as exc:
                job["status"] = "error"
                job["error"] = str(exc) or f"生图失败（{type(exc).__name__}）"
                job["finished_at"] = time.time()
            finally:
                image_gen._model_label_override.reset(token)
                if temp_dir is not None:
                    shutil.rmtree(temp_dir, ignore_errors=True)
                self._tasks.pop(job_id, None)
                self._prune()

        self._tasks[job_id] = asyncio.create_task(runner())
        return self._public_job(job)

    def cancel_job(self, job_id: str) -> dict | None:
        job = self._jobs.get(job_id)
        if not job:
            return None
        task = self._tasks.get(job_id)
        if task is not None and not task.done():
            task.cancel()
        if job["status"] == "running":
            job["status"] = "cancelled"
            job["error"] = "已取消生图"
            job["finished_at"] = time.time()
        return self._public_job(job)


job_manager = StudioJobManager()
