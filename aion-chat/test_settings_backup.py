import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import config


class SettingsBackupTests(unittest.TestCase):
    def test_first_write_creates_valid_json_without_backup_or_tmp(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_path = Path(tmp) / "settings.json"
            with patch.object(config, "SETTINGS_PATH", settings_path):
                config.save_settings({"gemini_key": "k1", "custom_model_routes": [{"id": "r1"}]})
                self.assertEqual(json.loads(settings_path.read_text(encoding="utf-8"))["gemini_key"], "k1")
                self.assertFalse((Path(tmp) / "settings_backups").exists())
                self.assertEqual(list(Path(tmp).glob("*.tmp")), [])

    def test_overwrite_backs_up_previous_version_and_skips_identical_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_path = Path(tmp) / "settings.json"
            backup_dir = Path(tmp) / "settings_backups"
            with patch.object(config, "SETTINGS_PATH", settings_path):
                first = {"gemini_key": "k1", "custom_model_routes": [{"id": "r1", "name": "deepseek"}]}
                second = {"gemini_key": "k1", "custom_model_routes": []}
                config.save_settings(first)
                config.save_settings(first)
                self.assertFalse(backup_dir.exists())

                config.save_settings(second)
                backups = list(backup_dir.glob("settings.*.json"))
                self.assertEqual(len(backups), 1)
                self.assertEqual(json.loads(backups[0].read_text(encoding="utf-8")), first)
                self.assertEqual(json.loads(settings_path.read_text(encoding="utf-8")), second)

                config.save_settings(second)
                self.assertEqual(len(list(backup_dir.glob("settings.*.json"))), 1)
                self.assertEqual(list(Path(tmp).glob("*.tmp")), [])

    def test_rotation_keeps_only_latest_backups(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_path = Path(tmp) / "settings.json"
            backup_dir = Path(tmp) / "settings_backups"
            with patch.object(config, "SETTINGS_PATH", settings_path), patch.object(config, "SETTINGS_BACKUP_KEEP", 3):
                for step in range(6):
                    config.save_settings({"step": step})
                    time.sleep(0.01)
                backups = sorted(
                    backup_dir.glob("settings.*.json"),
                    key=lambda p: (p.stat().st_mtime, p.name),
                )
                self.assertEqual(len(backups), 3)
                saved_steps = [json.loads(p.read_text(encoding="utf-8"))["step"] for p in backups]
                self.assertEqual(saved_steps, [2, 3, 4])
                self.assertEqual(json.loads(settings_path.read_text(encoding="utf-8"))["step"], 5)
                self.assertEqual(list(Path(tmp).glob("*.tmp")), [])
