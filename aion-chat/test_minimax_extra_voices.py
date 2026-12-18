"""MiniMax extra custom voice list persistence, validation, and catalog output tests."""

import unittest
from unittest.mock import patch

from routes import settings


class MiniMaxExtraVoiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_tts_voice_list_includes_extra_minimax_voices_and_dedupes(self):
        configured = {
            "minimax_aion_voice_id": "AionClone001",
            "minimax_connor_voice_id": "ConnorClone001",
            "minimax_extra_voices": [
                {"name": "温柔旁白", "voice_id": "NarratorVoice01"},
                {"name": "", "voice_id": "UnnamedExtra02"},
                {"name": "重复Aion", "voice_id": "AionClone001"},
                {"name": "重复扩展", "voice_id": "NarratorVoice01"},
            ],
            "edge_tts_favorites": [],
        }
        keys = {"minimax": "plan-key", "siliconflow": ""}
        with patch.object(settings, "SETTINGS", configured), \
             patch.object(settings, "get_key", side_effect=lambda provider: keys[provider]), \
             patch("chatroom.get_chatroom_names", return_value=("用户", "Aion", "Connor")):
            result = await settings.tts_voice_list()

        voices = result["voices"]
        self.assertEqual(
            [v["uri"] for v in voices],
            [
                "minimax:AionClone001",
                "minimax:ConnorClone001",
                "minimax:NarratorVoice01",
                "minimax:UnnamedExtra02",
            ],
        )
        self.assertEqual(voices[0]["customName"], "Aion · 克隆音色")
        self.assertEqual(voices[1]["customName"], "Connor · 克隆音色")
        self.assertEqual(voices[2]["customName"], "温柔旁白")
        self.assertEqual(voices[3]["customName"], "UnnamedExtra02")

        # Without minimax key, none of the minimax voices appear
        with patch.object(settings, "SETTINGS", configured), \
             patch.object(settings, "get_key", return_value=""):
            no_key_res = await settings.tts_voice_list()
        self.assertEqual(no_key_res["voices"], [])

    async def test_update_settings_validates_dedupes_and_preserves_extra_voices(self):
        configured = {}
        with patch.object(settings, "SETTINGS", configured), \
             patch.object(settings, "save_settings"):
            # Valid save with blank row and duplicate voice_id
            await settings.update_settings(
                settings.SettingsUpdate(
                    minimax_extra_voices=[
                        {"name": "  ", "voice_id": ""},
                        {"name": " 旁白音 ", "voice_id": "ExtraVoice001"},
                        {"name": "重复项", "voice_id": "ExtraVoice001"},
                        {"name": "", "voice_id": "ExtraVoice002"},
                    ]
                )
            )
            self.assertEqual(
                configured["minimax_extra_voices"],
                [
                    {"name": "旁白音", "voice_id": "ExtraVoice001"},
                    {"name": "", "voice_id": "ExtraVoice002"},
                ],
            )

            # Omitting minimax_extra_voices preserves saved list
            await settings.update_settings(settings.SettingsUpdate(minimax_tts_model="speech-2.8-hd"))
            self.assertEqual(len(configured["minimax_extra_voices"]), 2)

            # Name without voice_id -> 400 and preserves previous value
            with self.assertRaises(settings.HTTPException) as ctx_empty:
                await settings.update_settings(
                    settings.SettingsUpdate(minimax_extra_voices=[{"name": "缺ID", "voice_id": ""}])
                )
            self.assertEqual(ctx_empty.exception.status_code, 400)
            self.assertEqual(len(configured["minimax_extra_voices"]), 2)

            # Invalid voice_id format -> 400 and preserves previous value
            with self.assertRaises(settings.HTTPException) as ctx_bad:
                await settings.update_settings(
                    settings.SettingsUpdate(minimax_extra_voices=[{"name": "非法", "voice_id": "123"}])
                )
            self.assertEqual(ctx_bad.exception.status_code, 400)
            self.assertEqual(len(configured["minimax_extra_voices"]), 2)

    async def test_get_settings_returns_normalized_minimax_extra_voices(self):
        configured = {
            "minimax_extra_voices": [
                {"name": "角色三", "voice_id": "ThirdRole001"},
                {"name": "坏数据", "voice_id": "bad"},
            ]
        }
        with patch.object(settings, "SETTINGS", configured), \
             patch.object(settings, "get_image_gen_presets", return_value=[]), \
             patch.object(settings, "resolve_openai_image_preset", return_value=None):
            res = await settings.get_settings()

        self.assertEqual(
            res["minimax_extra_voices"],
            [{"name": "角色三", "voice_id": "ThirdRole001"}],
        )


if __name__ == "__main__":
    unittest.main()
