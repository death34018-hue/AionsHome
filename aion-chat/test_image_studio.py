import asyncio
import base64
import io
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
import httpx
from PIL import Image

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import album
import image_anchors
import image_gen
import image_studio
import main
from album import AlbumStore
from image_studio import ImageStudioStore, StudioJobManager
from routes import image_studio as studio_routes


def make_png_bytes(color="coral", size=(24, 18)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


def make_gif_bytes() -> bytes:
    frames = [Image.new("RGB", (16, 16), c) for c in ("red", "blue")]
    buf = io.BytesIO()
    frames[0].save(buf, "GIF", save_all=True, append_images=frames[1:], duration=150, loop=0)
    return buf.getvalue()


class ImageStudioTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.studio_store = ImageStudioStore(self.root / "studio")
        self.album_store = AlbumStore(self.root / "album")
        self.jobs = StudioJobManager()
        self.anchors_dir = self.root / "anchors"
        self.anchors_dir.mkdir(parents=True, exist_ok=True)
        self.anchor_file = self.anchors_dir / "aion.png"
        self.anchor_file.write_bytes(make_png_bytes("navy"))

        self.enterContext(patch.dict(image_gen.SETTINGS, {}, clear=True))
        self.enterContext(patch.object(image_studio, "get_studio_store", return_value=self.studio_store))
        self.enterContext(patch.object(studio_routes, "get_studio_store", return_value=self.studio_store))
        self.enterContext(patch.object(studio_routes, "job_manager", self.jobs))
        self.enterContext(patch.object(album, "get_album_store", return_value=self.album_store))
        self.enterContext(patch.object(image_studio, "get_album_store", return_value=self.album_store))
        self.enterContext(patch.object(image_anchors, "IMAGE_ANCHORS_DIR", self.anchors_dir))

    async def _wait_job_async(self, client: httpx.AsyncClient, job_id: str, timeout: float = 3.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            res = await client.get(f"/api/image-studio/jobs/{job_id}")
            self.assertEqual(res.status_code, 200)
            job = res.json()["job"]
            if job["status"] != "running":
                return job
            await asyncio.sleep(0.02)
        self.fail(f"Job {job_id} did not finish within {timeout}s")

    def test_page_and_config_mask_keys_and_expose_routes(self):
        with (
            patch.dict(
                image_gen.SETTINGS,
                image_gen_provider="existing",
                image_gen_base_url="https://relay.example.com/v1",
                image_gen_api_key="super-secret-api-key",
                image_gen_model="gpt-image-2.6-flare",
                gemini_key="gemini-secret-key",
            ),
            patch("routes.image_studio.load_anchors", AsyncMock(return_value=[
                {"id": "anchor_1", "name": "Aion", "aliases": "阿恩", "image": "/image-anchors/aion.png"},
                {"id": "anchor_2", "name": "Missing", "aliases": "", "image": ""},
            ])),
            patch("ai_providers._CODEX_SCRIPT", "/fake/codex.js"),
        ):
            client = TestClient(main.app)
            page = client.get("/image-studio")
            self.assertEqual(page.status_code, 200)
            self.assertIn("画图室", page.text)

            res = client.get("/api/image-studio/config")
            self.assertEqual(res.status_code, 200)
            data = res.json()
            self.assertNotIn("super-secret-api-key", res.text)
            self.assertNotIn("gemini-secret-key", res.text)
            self.assertEqual(data["default_provider"], "openai_api")

            routes = {r["id"]: r for r in data["routes"]}
            self.assertEqual(set(routes), {"codex", "flowai", "openai_api", "gemini"})
            self.assertTrue(routes["openai_api"]["ready"])
            self.assertTrue(routes["openai_api"]["supports_gif"])
            self.assertTrue(routes["gemini"]["ready"])
            self.assertTrue(routes["codex"]["ready"])
            self.assertEqual(len(data["anchors"]), 2)
            self.assertTrue(data["anchors"][0]["has_image"])
            self.assertFalse(data["anchors"][1]["has_image"])

    async def test_per_request_provider_dispatch_without_mutating_settings(self):
        png = make_png_bytes("purple")
        gif = make_gif_bytes()

        async def fake_codex(p, s, i, references=None):
            return await album.save_generated_image(png, prompt=p, model="codex/image-generation")

        async def fake_flow(p, s, i, references=None, model=None, **kw):
            return await album.save_generated_image(png, prompt=p, model=f"flowai/{model}")

        async def fake_openai(p, s, i, b, k, m, references=None, output_format=None, **kw):
            return await album.save_generated_image(
                gif if output_format == "gif" else png, prompt=p, model=m
            )

        with (
            patch.dict(
                image_gen.SETTINGS,
                image_gen_provider="codex",
                image_gen_base_url="https://relay.example.com/v1",
                image_gen_api_key="test-key",
                image_gen_model="gpt-image-2.6-sunburst",
                gemini_key="gem-key",
            ),
            patch("codex_image_gen.generate_codex_image", AsyncMock(side_effect=fake_codex)) as codex_mock,
            patch("flowai_image_gen.generate_flowai_image", AsyncMock(side_effect=fake_flow)) as flow_mock,
            patch("image_gen._generate_openai_image", AsyncMock(side_effect=fake_openai)) as openai_mock,
        ):
            # Gemini mocked HTTP response even though SETTINGS has codex + custom OpenAI API
            class FakeResp:
                status_code = 200
                def raise_for_status(self): return None
                def json(self):
                    return {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": base64.b64encode(png).decode("ascii")}}]}}]}

            class FakeClient:
                async def __aenter__(self): return self
                async def __aexit__(self, *a): return False
                async def post(self, *a, **kw): return FakeResp()

            with patch("image_gen.httpx.AsyncClient", return_value=FakeClient()):
                res_codex = await image_gen.generate_image("cat", provider="codex", raise_errors=True)
                res_flow = await image_gen.generate_image("fox", provider="flowai", flow_model="custom_model_v1", raise_errors=True)
                res_api = await image_gen.generate_image("bird", provider="openai_api", output_format="gif", raise_errors=True)
                res_gem = await image_gen.generate_image("moon", provider="gemini", raise_errors=True)

            self.assertEqual(image_gen.SETTINGS.get("image_gen_provider"), "codex")
            codex_mock.assert_awaited_once()
            flow_mock.assert_awaited_once()
            self.assertEqual(flow_mock.call_args.kwargs["model"], "custom_model_v1")
            openai_mock.assert_awaited_once()
            self.assertEqual(openai_mock.call_args.kwargs["output_format"], "gif")
            self.assertTrue(all(r and r.startswith("album/") for r in (res_codex, res_flow, res_api, res_gem)))

    async def test_generate_with_anchors_uploads_reuse_and_album_isolation(self):
        seed_item = self.studio_store.save_creation(
            make_png_bytes("olive"), prompt="seed", provider="gemini", model="gemini-3.1-flash-lite-image"
        )
        captured_calls = []
        observed_temp_paths = []

        async def fake_generate(prompt, is_selfie=False, source_identity="", *, references=None, **kwargs):
            captured_calls.append({"prompt": prompt, "references": references, "kwargs": kwargs})
            for ref in references or []:
                if ref.get("kind") == "user_ref":
                    p = Path(ref["path"])
                    self.assertTrue(p.is_file())
                    if "aionshome-studio-ref-" in str(p):
                        observed_temp_paths.append(p.parent)
            return await album.save_generated_image(make_png_bytes("gold"), prompt=prompt, model="gemini-3.1-flash-lite-image")

        with (
            patch.dict(image_gen.SETTINGS, gemini_key="gem-key"),
            patch("routes.image_studio.load_anchors", AsyncMock(return_value=[
                {"id": "anchor_1", "name": "Aion", "aliases": "", "image": "/image-anchors/aion.png"},
            ])),
            patch("image_gen.generate_image", side_effect=fake_generate),
        ):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://testserver") as client:
                res = await client.post(
                    "/api/image-studio/generate",
                    data={
                        "prompt": "Sunny balcony coffee",
                        "provider": "gemini",
                        "aspect": "3:4",
                        "anchor_ids": json.dumps(["anchor_1"]),
                        "studio_ref_ids": json.dumps([seed_item["id"]]),
                        "ref_purpose": "pose only",
                    },
                    files=[("files", ("ref.png", make_png_bytes("teal"), "image/png"))],
                )
                self.assertEqual(res.status_code, 200)
                job_id = res.json()["job"]["id"]
                job = await self._wait_job_async(client, job_id)
                self.assertEqual(job["status"], "done")
                created = job["item"]
                self.assertEqual(created["prompt"], "Sunny balcony coffee")
                self.assertEqual(created["aspect"], "3:4")
                self.assertEqual(created["anchor_names"], ["Aion"])
                self.assertEqual(created["ref_count"], 3)

                # Verify provider got dispatched prompt + all 3 refs (anchor, studio ref, uploaded file)
                self.assertEqual(len(captured_calls), 1)
                self.assertIn("Aspect ratio: 3:4", captured_calls[0]["prompt"])
                refs = captured_calls[0]["references"]
                self.assertEqual(len(refs), 3)
                self.assertEqual(refs[0]["name"], "Aion")
                self.assertEqual(refs[1]["kind"], "user_ref")
                self.assertEqual(refs[1]["purpose"], "pose only")
                self.assertEqual(refs[2]["kind"], "user_ref")
                self.assertEqual(refs[2]["purpose"], "pose only")

                # Temp upload directory cleaned up after job finishes
                self.assertTrue(observed_temp_paths)
                for temp_dir in observed_temp_paths:
                    self.assertFalse(temp_dir.exists())

                # Studio storage isolation: AlbumStore remains empty until explicit save-to-album
                self.assertEqual(self.album_store.list_photos()["total"], 0)

                # Serve image & thumbnail
                img_res = await client.get(created["url"])
                self.assertEqual(img_res.status_code, 200)
                thumb_res = await client.get(created["thumbnail_url"])
                self.assertEqual(thumb_res.status_code, 200)
                self.assertEqual(thumb_res.headers["content-type"], "image/webp")

                # Save to family album explicitly
                save_res = await client.post(f"/api/image-studio/items/{created['id']}/save-to-album", json={"album_id": "family"})
                self.assertEqual(save_res.status_code, 200)
                self.assertEqual(self.album_store.list_photos(album_id="family")["total"], 1)

                # Delete studio item removes DB row and files
                del_res = await client.delete(f"/api/image-studio/items/{created['id']}")
                self.assertEqual(del_res.status_code, 200)
                self.assertIsNone(self.studio_store.get_creation(created["id"]))
                self.assertEqual((await client.get(created["url"])).status_code, 404)

    async def test_job_cancellation(self):
        started = asyncio.Event()

        async def slow_generate(*args, **kwargs):
            started.set()
            await asyncio.sleep(10)
            return None

        with (
            patch.dict(image_gen.SETTINGS, gemini_key="gem-key"),
            patch("image_gen.generate_image", side_effect=slow_generate),
        ):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://testserver") as client:
                res = await client.post(
                    "/api/image-studio/generate",
                    data={"prompt": "slow scene", "provider": "gemini"},
                )
                self.assertEqual(res.status_code, 200)
                job_id = res.json()["job"]["id"]
                await asyncio.wait_for(started.wait(), timeout=1.0)
                cancel_res = await client.post(f"/api/image-studio/jobs/{job_id}/cancel")
                self.assertEqual(cancel_res.status_code, 200)
                self.assertEqual(cancel_res.json()["job"]["status"], "cancelled")
                job = await self._wait_job_async(client, job_id)
                self.assertEqual(job["status"], "cancelled")

    def test_config_exposes_openai_presets_without_leaking_keys(self):
        with (
            patch.dict(
                image_gen.SETTINGS,
                image_gen_provider="existing",
                image_gen_api_presets=[
                    {
                        "id": "mm",
                        "name": "MiniMax H3",
                        "base_url": "https://api.minimax.cn/v1",
                        "api_key": "minimax-super-secret-key",
                        "model": "MiniMax-H3-Image",
                    },
                    {
                        "id": "gif_p",
                        "name": "动图线路",
                        "base_url": "https://relay.example.com/v1",
                        "api_key": "relay-super-secret-key",
                        "model": "gpt-image-2.6-sunburst",
                    },
                ],
                image_gen_active_preset_id="mm",
            ),
            patch("routes.image_studio.load_anchors", AsyncMock(return_value=[])),
        ):
            client = TestClient(main.app)
            res = client.get("/api/image-studio/config")
            self.assertEqual(res.status_code, 200)
            self.assertNotIn("minimax-super-secret-key", res.text)
            self.assertNotIn("relay-super-secret-key", res.text)
            data = res.json()
            self.assertEqual(data["default_openai_preset_id"], "mm")
            self.assertEqual(
                data["openai_presets"],
                [
                    {"id": "mm", "name": "MiniMax H3", "model": "MiniMax-H3-Image", "supports_gif": False},
                    {"id": "gif_p", "name": "动图线路", "model": "gpt-image-2.6-sunburst", "supports_gif": True},
                ],
            )

    async def test_generate_dispatches_specific_openai_preset_without_mutating_settings(self):
        captured = []

        async def fake_generate(prompt, *args, **kwargs):
            captured.append(kwargs)
            return await album.save_generated_image(make_gif_bytes(), prompt=prompt, model="gpt-image-2.6-sunburst")

        with (
            patch.dict(
                image_gen.SETTINGS,
                image_gen_provider="existing",
                image_gen_api_presets=[
                    {
                        "id": "mm",
                        "name": "MiniMax H3",
                        "base_url": "https://api.minimax.cn/v1",
                        "api_key": "mm-key",
                        "model": "MiniMax-H3-Image",
                    },
                    {
                        "id": "gif_p",
                        "name": "动图线路",
                        "base_url": "https://relay.example.com/v1",
                        "api_key": "gif-key",
                        "model": "gpt-image-2.6-sunburst",
                    },
                ],
                image_gen_active_preset_id="mm",
            ),
            patch("routes.image_studio.load_anchors", AsyncMock(return_value=[])),
            patch("image_gen.generate_image", side_effect=fake_generate),
        ):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://testserver") as client:
                bad_res = await client.post(
                    "/api/image-studio/generate",
                    data={
                        "prompt": "animated lantern",
                        "provider": "openai_api",
                        "openai_preset_id": "mm",
                        "output_format": "gif",
                    },
                )
                self.assertEqual(bad_res.status_code, 400)

                ok_res = await client.post(
                    "/api/image-studio/generate",
                    data={
                        "prompt": "animated lantern",
                        "provider": "openai_api",
                        "openai_preset_id": "gif_p",
                        "output_format": "gif",
                    },
                )
                self.assertEqual(ok_res.status_code, 200)
                job = await self._wait_job_async(client, ok_res.json()["job"]["id"])
                self.assertEqual(job["status"], "done")
                self.assertEqual(job["openai_preset_id"], "gif_p")
                self.assertEqual(job["preset_name"], "动图线路")
                self.assertEqual(captured[0]["openai_preset_id"], "gif_p")
                self.assertEqual(captured[0]["output_format"], "gif")
                self.assertEqual(image_gen.SETTINGS.get("image_gen_active_preset_id"), "mm")
