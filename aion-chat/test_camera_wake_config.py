import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import config
from routes import cam as cam_routes


class CameraWakeModeConfigTests(unittest.TestCase):
    def test_legacy_camera_config_defaults_desktop_capture_to_off(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "cam_config.json"
            config_path.write_text(
                json.dumps({"camera_index": 3}),
                encoding="utf-8",
            )
            with patch.object(config, "CAM_CONFIG_PATH", config_path):
                loaded = config.load_cam_config()

        self.assertIs(False, loaded["include_pc_screen"])
        self.assertIs(False, loaded["alert_sound_quiet_enabled"])
        self.assertEqual("23:00", loaded["alert_sound_quiet_start"])
        self.assertEqual("08:00", loaded["alert_sound_quiet_end"])

    def test_invalid_alert_sound_quiet_times_fall_back_to_defaults(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "cam_config.json"
            config_path.write_text(
                json.dumps({
                    "alert_sound_quiet_enabled": 1,
                    "alert_sound_quiet_start": "25:99",
                    "alert_sound_quiet_end": "bad",
                }),
                encoding="utf-8",
            )
            with patch.object(config, "CAM_CONFIG_PATH", config_path):
                loaded = config.load_cam_config()

        self.assertIs(True, loaded["alert_sound_quiet_enabled"])
        self.assertEqual("23:00", loaded["alert_sound_quiet_start"])
        self.assertEqual("08:00", loaded["alert_sound_quiet_end"])

    def test_missing_mode_defaults_to_aion(self):
        self.assertEqual("aion", config.normalize_camera_wake_mode(None))

    def test_invalid_mode_defaults_to_aion(self):
        self.assertEqual("aion", config.normalize_camera_wake_mode("roulette"))

    def test_supported_modes_are_preserved(self):
        for mode in ("aion", "connor", "smart"):
            with self.subTest(mode=mode):
                self.assertEqual(mode, config.normalize_camera_wake_mode(mode))


class CameraWakeModeRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_status_exposes_normalized_mode_and_dynamic_actor_names(self):
        original = dict(cam_routes.cam.cfg)
        try:
            cam_routes.cam.cfg["wake_mode"] = "smart"
            with patch(
                "chatroom.get_chatroom_names",
                return_value=("Configured User", "Configured Main", "Configured Second"),
            ):
                status = await cam_routes.cam_status()
        finally:
            cam_routes.cam.cfg.clear()
            cam_routes.cam.cfg.update(original)

        self.assertEqual("smart", status["wake_mode"])
        self.assertEqual("Configured Main", status["ai_name"])
        self.assertEqual("Configured Second", status["connor_name"])

    async def test_update_normalizes_and_saves_wake_mode(self):
        original = dict(cam_routes.cam.cfg)
        try:
            with patch.object(cam_routes, "save_cam_config") as save:
                response = await cam_routes.update_cam_config(
                    cam_routes.CamConfigUpdate(wake_mode="roulette")
                )
                saved = dict(cam_routes.cam.cfg)
        finally:
            cam_routes.cam.cfg.clear()
            cam_routes.cam.cfg.update(original)

        self.assertTrue(response["ok"])
        self.assertEqual("aion", saved["wake_mode"])
        save.assert_called_once()

    async def test_status_exposes_desktop_capture_preference(self):
        original = dict(cam_routes.cam.cfg)
        try:
            cam_routes.cam.cfg["include_pc_screen"] = True
            with patch(
                "chatroom.get_chatroom_names",
                return_value=("Configured User", "Configured Main", "Configured Second"),
            ):
                status = await cam_routes.cam_status()
        finally:
            cam_routes.cam.cfg.clear()
            cam_routes.cam.cfg.update(original)

        self.assertIs(True, status["include_pc_screen"])

    async def test_update_persists_desktop_capture_preference(self):
        original = dict(cam_routes.cam.cfg)
        try:
            with patch.object(cam_routes, "save_cam_config") as save:
                response = await cam_routes.update_cam_config(
                    cam_routes.CamConfigUpdate(include_pc_screen=True)
                )
                saved = dict(cam_routes.cam.cfg)
        finally:
            cam_routes.cam.cfg.clear()
            cam_routes.cam.cfg.update(original)

        self.assertTrue(response["ok"])
        self.assertIs(True, saved["include_pc_screen"])
        save.assert_called_once()

    async def test_status_exposes_alert_sound_quiet_settings(self):
        original = dict(cam_routes.cam.cfg)
        try:
            cam_routes.cam.cfg["alert_sound_quiet_enabled"] = True
            cam_routes.cam.cfg["alert_sound_quiet_start"] = "22:30"
            cam_routes.cam.cfg["alert_sound_quiet_end"] = "07:30"
            with (
                patch("chatroom.get_chatroom_names", return_value=("U", "A", "B")),
                patch.object(cam_routes.cam, "is_alert_sound_muted", return_value=True),
            ):
                status = await cam_routes.cam_status()
        finally:
            cam_routes.cam.cfg.clear()
            cam_routes.cam.cfg.update(original)

        self.assertIs(True, status["alert_sound_quiet_enabled"])
        self.assertEqual("22:30", status["alert_sound_quiet_start"])
        self.assertEqual("07:30", status["alert_sound_quiet_end"])
        self.assertIs(True, status["is_alert_sound_muted"])

    async def test_update_normalizes_and_persists_alert_sound_quiet_settings(self):
        original = dict(cam_routes.cam.cfg)
        try:
            with (
                patch.object(cam_routes, "save_cam_config") as save,
                patch.object(cam_routes.cam, "is_alert_sound_muted", return_value=True),
            ):
                response = await cam_routes.update_cam_config(
                    cam_routes.CamConfigUpdate(
                        alert_sound_quiet_enabled=True,
                        alert_sound_quiet_start="23:5",
                        alert_sound_quiet_end="99:00",
                    )
                )
                saved = dict(cam_routes.cam.cfg)
        finally:
            cam_routes.cam.cfg.clear()
            cam_routes.cam.cfg.update(original)

        self.assertTrue(response["ok"])
        self.assertIs(True, response["is_alert_sound_muted"])
        self.assertIs(True, saved["alert_sound_quiet_enabled"])
        self.assertEqual("23:05", saved["alert_sound_quiet_start"])
        self.assertEqual("08:00", saved["alert_sound_quiet_end"])
        save.assert_called_once()


if __name__ == "__main__":
    unittest.main()
