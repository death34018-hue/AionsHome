import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import config
from routes import settings as settings_route


def test_settings_sub_routes_do_not_raise_name_error(monkeypatch):
    temp_settings = {"siliconflow_voice_aliases": {}}
    save_mock = MagicMock()
    broadcast_mock = AsyncMock()
    monkeypatch.setattr(settings_route, "SETTINGS", temp_settings)
    monkeypatch.setattr(config, "SETTINGS", temp_settings)
    monkeypatch.setattr(settings_route, "save_settings", save_mock)
    monkeypatch.setattr(settings_route.manager, "broadcast", broadcast_mock)

    async def run():
        res_layout = await settings_route.update_home_layout(
            settings_route.HomeLayoutUpdate(version=3, positions={"chat": 0}, folders={})
        )
        assert res_layout["ok"] is True

        res_temp = await settings_route.update_temperature(
            settings_route.TempUpdate(temperature=0.7)
        )
        assert res_temp["ok"] is True
        assert temp_settings["temperature"] == 0.7

        res_video = await settings_route.update_video_call_setting(
            settings_route.VideoCallToggle(enabled=True)
        )
        assert res_video == {"ok": True, "video_call_enabled": True}

        res_img = await settings_route.update_image_gen_setting(
            settings_route.ImageGenToggle(enabled=True)
        )
        assert res_img == {"ok": True, "image_gen_enabled": True}

        res_song = await settings_route.update_song_gen_setting(
            settings_route.SongGenToggle(enabled=False)
        )
        assert res_song == {"ok": True, "song_gen_enabled": False}

        res_wx = await settings_route.update_wechat_bridge_setting(
            settings_route.WeChatBridgeSettingsUpdate(enabled=False, transport="webhook")
        )
        assert res_wx["ok"] is True
        assert res_wx["wechat_bridge_transport"] == "webhook"

        res_bind = await settings_route.create_wechat_bridge_binding(
            settings_route.WeChatBridgeBindingCreate(source_type="user", source_id="wx_1")
        )
        assert res_bind["ok"] is True
        assert res_bind["source_type"] == "user"
        assert res_bind["source_id"] == "wx_1"

        res_cli = await settings_route.update_gemini_cli_tools_setting(
            settings_route.GeminiCliToolsToggle(enabled=True)
        )
        assert res_cli == {"ok": True, "gemini_cli_tools_enabled": True}

        res_pet = await settings_route.update_pet_setting(
            settings_route.PetToggle(enabled=True)
        )
        assert res_pet == {"ok": True, "pet_enabled": True}

        res_health = await settings_route.update_health_share_setting(
            settings_route.HealthShareToggle(enabled=True)
        )
        assert res_health == {"ok": True, "health_share_enabled": True}
        assert broadcast_mock.await_count == 2

        res_alias = await settings_route.update_siliconflow_voice_aliases(
            settings_route.SiliconFlowVoiceAliasesUpdate(aliases={"voice-1": "温声"})
        )
        assert res_alias["ok"] is True
        assert res_alias["aliases"] == {"voice-1": "温声"}

        assert save_mock.call_count == 11

    asyncio.run(run())


def test_update_settings_invalidates_agy_sessions_when_reuse_disabled(monkeypatch):
    temp_settings = {"agy_reuse_session": True}
    save_mock = MagicMock()
    invalidate_mock = AsyncMock()
    monkeypatch.setattr(settings_route, "SETTINGS", temp_settings)
    monkeypatch.setattr(config, "SETTINGS", temp_settings)
    monkeypatch.setattr(settings_route, "save_settings", save_mock)

    async def run():
        with patch("antigravity_acp.invalidate_all_sessions", invalidate_mock):
            res = await settings_route.update_settings(
                settings_route.SettingsUpdate(agy_reuse_session=False)
            )
        assert res["ok"] is True
        assert temp_settings["agy_reuse_session"] is False
        save_mock.assert_called_once_with(temp_settings)
        invalidate_mock.assert_awaited_once()

    asyncio.run(run())
