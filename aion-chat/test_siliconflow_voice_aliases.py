"""SiliconFlow TTS custom voice alias persistence and decoration tests."""

import unittest
from unittest.mock import AsyncMock, Mock, patch

from routes import settings


class SiliconFlowVoiceAliasTests(unittest.IsolatedAsyncioTestCase):
    async def test_tts_voice_list_applies_aliases_while_preserving_uri(self):
        raw_voices = [
            {"uri": "speech:voice-code-1", "customName": "speech:voice-code-1", "text": "第一段参考文本"},
            {"uri": "speech:voice-code-2", "name": "raw-api-name-2"},
            {"customized_model_id": "speech:voice-code-3"},
        ]
        configured = {
            "siliconflow_voice_aliases": {
                "speech:voice-code-1": "温柔男声",
                "speech:voice-code-3": "少年音",
            },
            "edge_tts_favorites": [],
        }

        mock_resp = Mock(status_code=200)
        mock_resp.json.return_value = {"result": raw_voices}
        mock_client = AsyncMock()
        mock_client.get.return_value = mock_resp

        with patch.object(settings, "SETTINGS", configured), \
             patch.object(settings, "get_key", side_effect=lambda p: "sf-key" if p == "siliconflow" else ""), \
             patch.object(settings.httpx, "AsyncClient") as client_cls:
            client_cls.return_value.__aenter__.return_value = mock_client
            result = await settings.tts_voice_list()

        voices = result["voices"]
        self.assertEqual([v.get("uri") or v.get("customized_model_id") for v in voices], [
            "speech:voice-code-1",
            "speech:voice-code-2",
            "speech:voice-code-3",
        ])
        self.assertEqual(voices[0]["customName"], "温柔男声")
        self.assertEqual(voices[0]["originalName"], "speech:voice-code-1")
        self.assertEqual(voices[0]["alias"], "温柔男声")

        self.assertEqual(voices[1]["customName"], "raw-api-name-2")
        self.assertEqual(voices[1]["originalName"], "raw-api-name-2")
        self.assertEqual(voices[1]["alias"], "")

        self.assertEqual(voices[2]["customName"], "少年音")
        self.assertEqual(voices[2]["originalName"], "speech:voice-code-3")
        self.assertEqual(voices[2]["alias"], "少年音")

    async def test_siliconflow_voice_catalog_states(self):
        # 1. Missing key
        configured = {"siliconflow_voice_aliases": {"speech:v1": "低音炮"}}
        with patch.object(settings, "SETTINGS", configured), \
             patch.object(settings, "get_key", return_value=""):
            res = await settings.siliconflow_voice_catalog()
        self.assertFalse(res["has_key"])
        self.assertEqual(res["voices"], [])
        self.assertEqual(res["aliases"], {"speech:v1": "低音炮"})
        self.assertTrue(res["error"])

        # 2. Has key & upstream succeeds
        mock_resp = Mock(status_code=200)
        mock_resp.json.return_value = {"result": [{"uri": "speech:v1", "customName": "speech:v1"}]}
        mock_client = AsyncMock()
        mock_client.get.return_value = mock_resp

        with patch.object(settings, "SETTINGS", configured), \
             patch.object(settings, "get_key", side_effect=lambda p: "sf-key" if p == "siliconflow" else ""), \
             patch.object(settings.httpx, "AsyncClient") as client_cls:
            client_cls.return_value.__aenter__.return_value = mock_client
            res = await settings.siliconflow_voice_catalog()
        self.assertTrue(res["has_key"])
        self.assertEqual(res["error"], "")
        self.assertEqual(len(res["voices"]), 1)
        self.assertEqual(res["voices"][0]["customName"], "低音炮")
        self.assertEqual(res["voices"][0]["uri"], "speech:v1")

        # 3. Upstream failure
        fail_client = AsyncMock()
        fail_client.get.side_effect = RuntimeError("network down")
        with patch.object(settings, "SETTINGS", configured), \
             patch.object(settings, "get_key", side_effect=lambda p: "sf-key" if p == "siliconflow" else ""), \
             patch.object(settings.httpx, "AsyncClient") as client_cls:
            client_cls.return_value.__aenter__.return_value = fail_client
            res = await settings.siliconflow_voice_catalog()
        self.assertTrue(res["has_key"])
        self.assertEqual(res["voices"], [])
        self.assertIn("暂", res["error"])

    async def test_update_siliconflow_voice_aliases_merge_delete_truncate_replace(self):
        configured = {"siliconflow_voice_aliases": {"speech:v1": "原本名称", "speech:v2": "第二个"}}
        with patch.object(settings, "SETTINGS", configured), \
             patch.object(settings, "save_settings") as save_mock:
            # Partial merge, delete v1 by blank, truncate long alias, ignore blank URI
            long_name = "A" * 100
            res = await settings.update_siliconflow_voice_aliases(
                settings.SiliconFlowVoiceAliasesUpdate(
                    aliases={
                        "speech:v1": "   ",
                        "speech:v3": f"  {long_name}  ",
                        "   ": "ignored",
                    },
                    replace=False,
                )
            )
            self.assertEqual(res["ok"], True)
            self.assertNotIn("speech:v1", res["aliases"])
            self.assertEqual(res["aliases"]["speech:v2"], "第二个")
            self.assertEqual(res["aliases"]["speech:v3"], "A" * 80)
            self.assertNotIn("", res["aliases"])
            self.assertEqual(save_mock.call_count, 1)

            # Full replace
            res2 = await settings.update_siliconflow_voice_aliases(
                settings.SiliconFlowVoiceAliasesUpdate(
                    aliases={"speech:v9": "全新唯一"},
                    replace=True,
                )
            )
            self.assertEqual(res2["aliases"], {"speech:v9": "全新唯一"})
            self.assertEqual(configured["siliconflow_voice_aliases"], {"speech:v9": "全新唯一"})

    async def test_update_settings_preserves_or_merges_voice_aliases(self):
        configured = {"siliconflow_voice_aliases": {"speech:v1": "老名字"}}
        with patch.object(settings, "SETTINGS", configured), \
             patch.object(settings, "save_settings"):
            # Omitting siliconflow_voice_aliases preserves existing aliases
            await settings.update_settings(settings.SettingsUpdate(siliconflow_key="new-key"))
            self.assertEqual(configured["siliconflow_voice_aliases"], {"speech:v1": "老名字"})

            # Passing siliconflow_voice_aliases merges updates
            await settings.update_settings(
                settings.SettingsUpdate(siliconflow_voice_aliases={"speech:v2": "新名字"})
            )
            self.assertEqual(
                configured["siliconflow_voice_aliases"],
                {"speech:v1": "老名字", "speech:v2": "新名字"},
            )


if __name__ == "__main__":
    unittest.main()
