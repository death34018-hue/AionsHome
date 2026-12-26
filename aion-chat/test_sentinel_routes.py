import asyncio
import json
import sys
import tomllib
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx


ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import ai_providers
import config
import memory
from routes import settings as settings_routes


def _config_overrides(command):
    return [
        command[index + 1]
        for index, value in enumerate(command[:-1])
        if value == "-c"
    ]


class SentinelRouteConfigTests(unittest.TestCase):
    def setUp(self):
        self.saved_settings = dict(config.SETTINGS)

    def tearDown(self):
        config.SETTINGS.clear()
        config.SETTINGS.update(self.saved_settings)

    def test_existing_settings_keep_using_original_route(self):
        config.SETTINGS.pop("sentinel_route", None)
        config.SETTINGS.update({
            "sentinel_base_url": "https://api.siliconflow.cn",
            "sentinel_api_key": "test-key",
            "sentinel_model": "Qwen/Qwen3.6-35B-A3B",
        })

        sentinel = config.get_sentinel_config()

        self.assertEqual(sentinel["route"], "original")
        self.assertEqual(sentinel["provider"], "openai_compatible")
        self.assertEqual(sentinel["model"], "Qwen/Qwen3.6-35B-A3B")
        self.assertEqual(sentinel["api_key"], "test-key")

    def test_luna_route_uses_codex_login_without_api_key(self):
        config.SETTINGS["sentinel_route"] = "codex_luna"

        sentinel = config.get_sentinel_config()

        self.assertEqual(sentinel["route"], "codex_luna")
        self.assertEqual(sentinel["provider"], "codex")
        self.assertEqual(sentinel["model"], "gpt-6-luna")
        self.assertEqual(sentinel["reasoning_effort"], "none")
        self.assertTrue(sentinel["ready"])

    def test_settings_endpoint_persists_selected_route(self):
        with patch.object(settings_routes, "save_settings") as save:
            result = asyncio.run(settings_routes.update_settings(
                settings_routes.SettingsUpdate(sentinel_route="codex_luna")
            ))

        self.assertEqual(result, {"ok": True})
        self.assertEqual(config.SETTINGS["sentinel_route"], "codex_luna")
        save.assert_called_once()


class SentinelLunaDispatchTests(unittest.TestCase):
    def test_image_status_is_replaced_before_waiting_for_chat_model(self):
        prepared = [{"role": "user", "content": "[图片内容：午饭]"}]

        async def provider(*args, request_timeout=120):
            yield "回复正文"

        async def collect():
            return [chunk async for chunk in ai_providers.stream_ai(
                [{"role": "user", "content": "吃完了"}],
                "unit-non-vision", include_device_context=False,
            )]

        with (
            patch.dict(ai_providers.MODELS, {"unit-non-vision": {
                "provider": "custom_openai", "model": "unit-model", "vision": False,
            }}),
            patch.object(ai_providers, "_messages_have_images", return_value=True),
            patch.object(ai_providers, "_sentinel_describe_images", AsyncMock(return_value=prepared)),
            patch.object(ai_providers, "call_custom_openai", provider),
        ):
            chunks = asyncio.run(collect())

        self.assertIn("识别图片", chunks[0])
        self.assertTrue(chunks[1].startswith(ai_providers.CLI_STATUS_PREFIX))
        self.assertIn("等待模型回复", chunks[1])
        self.assertEqual(chunks[-1], "回复正文")

    def test_vision_call_dispatches_to_codex_luna(self):
        call = AsyncMock(return_value='{"call_core": false}')
        sentinel = {
            "provider": "codex",
            "model": "gpt-6-luna",
            "reasoning_effort": "none",
        }

        with patch.object(ai_providers, "call_codex_sentinel", call, create=True):
            result = asyncio.run(
                memory._call_sentinel_vision(
                    sentinel,
                    "巡逻提示词",
                    "ZmFrZS1qcGVn",
                    "image/jpeg",
                    timeout=37,
                )
            )

        self.assertEqual(result, '{"call_core": false}')
        call.assert_awaited_once_with(
            "巡逻提示词",
            model="gpt-6-luna",
            image_b64="ZmFrZS1qcGVn",
            mime_type="image/jpeg",
            timeout=37,
        )

    def test_codex_sentinel_command_disables_reasoning_and_extra_context(self):
        command = ai_providers._build_codex_sentinel_command(
            "node",
            "codex.js",
        )

        parsed = tomllib.loads("\n".join(_config_overrides(command)))
        self.assertEqual(parsed["model_reasoning_effort"], "none")
        self.assertEqual(parsed["model_verbosity"], "low")
        self.assertFalse(parsed["features"]["shell_tool"])
        self.assertFalse(parsed["features"]["multi_agent"])
        self.assertFalse(parsed["include_apps_instructions"])
        self.assertNotIn("model_instructions_file", parsed)


class SentinelOpenAICompatTests(unittest.TestCase):
    def test_chat_completions_url_normalizes_common_base_urls(self):
        cases = [
            ("https://api.minimax.cn", "https://api.minimax.cn/v1/chat/completions"),
            ("https://api.minimax.cn/", "https://api.minimax.cn/v1/chat/completions"),
            ("https://api.minimax.cn/v1", "https://api.minimax.cn/v1/chat/completions"),
            ("https://api.minimax.cn/v1/", "https://api.minimax.cn/v1/chat/completions"),
            (
                "https://api.minimax.cn/v1/chat/completions",
                "https://api.minimax.cn/v1/chat/completions",
            ),
            (
                "https://api.z.ai/api/paas/v4/chat/completions",
                "https://api.z.ai/api/paas/v4/chat/completions",
            ),
        ]
        for base_url, expected in cases:
            with self.subTest(base_url=base_url):
                self.assertEqual(memory._sentinel_chat_completions_url(base_url), expected)

    def test_minimax_text_dedups_v1_and_uses_low_reasoning_effort(self):
        captured = {}

        async def respond(request):
            captured["url"] = str(request.url)
            captured["body"] = json.loads(request.content.decode("utf-8"))
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}]})

        client = httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False)
        with patch("memory.httpx.AsyncClient", return_value=client):
            result = asyncio.run(
                memory._call_sentinel_text(
                    {
                        "use_openai": True,
                        "base_url": "https://api.minimax.cn/v1",
                        "api_key": "test-key",
                        "model": "MiniMax-M4",
                    },
                    "ping",
                )
            )

        self.assertEqual(result, '{"ok": true}')
        self.assertEqual(captured["url"], "https://api.minimax.cn/v1/chat/completions")
        self.assertEqual(captured["body"]["reasoning_effort"], "low")
        self.assertNotIn("enable_thinking", captured["body"])

    def test_minimax_vision_appends_v1_and_uses_low_reasoning_effort(self):
        captured = {}

        async def respond(request):
            captured["url"] = str(request.url)
            captured["body"] = json.loads(request.content.decode("utf-8"))
            return httpx.Response(200, json={"choices": [{"message": {"content": "描述结果"}}]})

        client = httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False)
        with patch("memory.httpx.AsyncClient", return_value=client):
            result = asyncio.run(
                memory._call_sentinel_vision(
                    {
                        "use_openai": True,
                        "base_url": "https://api.minimax.cn",
                        "api_key": "test-key",
                        "model": "MiniMax-M4",
                    },
                    "看图",
                    "ZmFrZS1wbmc=",
                    "image/png",
                )
            )

        self.assertEqual(result, "描述结果")
        self.assertEqual(captured["url"], "https://api.minimax.cn/v1/chat/completions")
        self.assertEqual(captured["body"]["reasoning_effort"], "low")
        self.assertNotIn("enable_thinking", captured["body"])
        content_parts = captured["body"]["messages"][0]["content"]
        self.assertEqual(content_parts[1]["image_url"]["url"], "data:image/png;base64,ZmFrZS1wbmc=")

    def test_non_minimax_text_keeps_enable_thinking_false(self):
        captured = {}

        async def respond(request):
            captured["url"] = str(request.url)
            captured["body"] = json.loads(request.content.decode("utf-8"))
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

        client = httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False)
        with patch("memory.httpx.AsyncClient", return_value=client):
            result = asyncio.run(
                memory._call_sentinel_text(
                    {
                        "use_openai": True,
                        "base_url": "https://api.siliconflow.cn",
                        "api_key": "test-key",
                        "model": "Qwen/Qwen3.6-35B-A3B",
                    },
                    "ping",
                )
            )

        self.assertEqual(result, "ok")
        self.assertEqual(captured["url"], "https://api.siliconflow.cn/v1/chat/completions")
        self.assertIs(captured["body"]["enable_thinking"], False)
        self.assertNotIn("reasoning_effort", captured["body"])


if __name__ == "__main__":
    unittest.main()
