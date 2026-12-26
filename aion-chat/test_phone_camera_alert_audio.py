import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import camera
from phone_camera import PhoneCameraCoordinator


def _struct_at(hour: int, minute: int) -> time.struct_time:
    return time.struct_time((2026, 12, 23, hour, minute, 0, 2, 357, 0))


class PhoneCameraAlertPayloadTests(unittest.TestCase):
    def setUp(self):
        self.previous_cfg = dict(camera.cam.cfg)

    def tearDown(self):
        camera.cam.cfg.clear()
        camera.cam.cfg.update(self.previous_cfg)

    def test_phone_source_marks_native_capture(self):
        camera.cam.cfg["active_source"] = "phone"
        camera.cam.cfg["alert_sound_quiet_enabled"] = False

        payload = camera.build_monitor_alert_data(
            "check",
            origin="connor",
        )

        self.assertEqual("check", payload["content"])
        self.assertEqual("connor", payload["origin"])
        self.assertTrue(payload["phone_camera_native_capture"])
        self.assertNotIn("mute_alert_sound", payload)

    def test_local_source_does_not_mark_native_capture(self):
        camera.cam.cfg["active_source"] = "local"
        camera.cam.cfg["alert_sound_quiet_enabled"] = False

        payload = camera.build_monitor_alert_data("check")

        self.assertNotIn("phone_camera_native_capture", payload)
        self.assertNotIn("mute_alert_sound", payload)

    def test_alert_sound_quiet_window_disabled(self):
        camera.cam.cfg["alert_sound_quiet_enabled"] = False
        camera.cam.cfg["alert_sound_quiet_start"] = "23:00"
        camera.cam.cfg["alert_sound_quiet_end"] = "08:00"
        self.assertFalse(camera.cam.is_alert_sound_muted(_struct_at(2, 30)))

    def test_alert_sound_quiet_window_same_day(self):
        camera.cam.cfg["alert_sound_quiet_enabled"] = True
        camera.cam.cfg["alert_sound_quiet_start"] = "12:30"
        camera.cam.cfg["alert_sound_quiet_end"] = "14:00"

        self.assertFalse(camera.cam.is_alert_sound_muted(_struct_at(12, 29)))
        self.assertTrue(camera.cam.is_alert_sound_muted(_struct_at(12, 30)))
        self.assertTrue(camera.cam.is_alert_sound_muted(_struct_at(13, 59)))
        self.assertFalse(camera.cam.is_alert_sound_muted(_struct_at(14, 0)))

    def test_alert_sound_quiet_window_cross_midnight(self):
        camera.cam.cfg["alert_sound_quiet_enabled"] = True
        camera.cam.cfg["alert_sound_quiet_start"] = "23:00"
        camera.cam.cfg["alert_sound_quiet_end"] = "08:00"

        self.assertFalse(camera.cam.is_alert_sound_muted(_struct_at(22, 59)))
        self.assertTrue(camera.cam.is_alert_sound_muted(_struct_at(23, 0)))
        self.assertTrue(camera.cam.is_alert_sound_muted(_struct_at(2, 30)))
        self.assertTrue(camera.cam.is_alert_sound_muted(_struct_at(7, 59)))
        self.assertFalse(camera.cam.is_alert_sound_muted(_struct_at(8, 0)))
        self.assertFalse(camera.cam.is_alert_sound_muted(_struct_at(14, 0)))

    def test_build_monitor_alert_data_marks_muted_when_in_quiet_window(self):
        for source in ("local", "phone"):
            with self.subTest(source=source):
                camera.cam.cfg["active_source"] = source
                with patch.object(camera.cam, "is_alert_sound_muted", return_value=True):
                    payload = camera.build_monitor_alert_data("check")
                self.assertTrue(payload["mute_alert_sound"])
                if source == "phone":
                    self.assertTrue(payload["phone_camera_native_capture"])
                else:
                    self.assertNotIn("phone_camera_native_capture", payload)

                with patch.object(camera.cam, "is_alert_sound_muted", return_value=False):
                    unmuted = camera.build_monitor_alert_data("check")
                self.assertNotIn("mute_alert_sound", unmuted)


class PhoneCameraMuteCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_request_capture_propagates_mute_alert_sound_flag(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            coordinator = PhoneCameraCoordinator(
                capture_dir=root / "captures",
                upload_dir=root / "uploads",
            )
            coordinator.arm(
                client_id="android-push:test-device",
                facing="back",
                zoom=1.0,
                capabilities={"back": {"minZoom": 1.0, "maxZoom": 4.0}},
            )
            sent = []

            async def send_command(client_id, event):
                sent.append((client_id, event))
                return True

            await coordinator.request_capture(
                "sentinel_patrol",
                send_command,
                timeout_seconds=0.05,
                retry_after_seconds=0.05,
                mute_alert_sound=True,
            )
            self.assertTrue(sent[0][1]["data"]["mute_alert_sound"])

            sent.clear()
            await coordinator.request_capture(
                "sentinel_patrol",
                send_command,
                timeout_seconds=0.05,
                retry_after_seconds=0.05,
                mute_alert_sound=False,
            )
            self.assertNotIn("mute_alert_sound", sent[0][1]["data"])


if __name__ == "__main__":
    unittest.main()
