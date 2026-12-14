import asyncio
import pathlib
import sys
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

BASE_DIR = pathlib.Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from routes import settings as settings_routes


class HomeLayoutApiTest(unittest.TestCase):
    def test_normalize_migrates_v2_positions_without_losing_icons(self):
        v2 = {
            "version": 2,
            "positions": {
                "qq-social": 0,
                "music-box": "3",
                "invalid-neg": -1,
                "invalid-huge": 5000,
                "bad-val": "abc",
                "": 2,
            },
        }
        normalized = settings_routes._normalize_home_layout(v2)
        self.assertEqual(
            normalized,
            {
                "version": 3,
                "positions": {"qq-social": 0, "music-box": 3},
                "folders": {},
            },
        )

    def test_normalize_v3_folders_sanitizes_fields_sizes_and_duplicates(self):
        v3 = {
            "version": 3,
            "positions": {
                "folder:f1": 1,
                "folder:f2": 4,
                "album": 0,
            },
            "folders": {
                "f1": {
                    "id": "f1",
                    "name": "   ",
                    "size": "unknown",
                    "apps": ["qq-social", "qq-social", "music-box", "", 123],
                },
                "f2": {
                    "id": "f2",
                    "name": "常用工具超级长名字超过二十四个字符的截断测试哈哈哈哈",
                    "size": "large",
                    "apps": ["taobao", "xhs-lite", "wishes"],
                },
                "f3": {
                    "id": "f3",
                    "name": "拉大夹",
                    "size": "large",
                    "spanW": 9,
                    "spanH": 9,
                    "apps": ["album", "settings"],
                },
                "f4": {
                    "id": "f4",
                    "name": "横条夹",
                    "size": "small",
                    "spanW": 3,
                    "spanH": 2,
                    "apps": ["wishes", "usage"],
                },
                "": {"name": "skip", "apps": ["album"]},
                "bad": "not-a-dict",
            },
        }
        normalized = settings_routes._normalize_home_layout(v3)
        self.assertEqual(normalized["version"], 3)
        self.assertEqual(normalized["positions"], {"folder:f1": 1, "folder:f2": 4, "album": 0})
        self.assertEqual(
            normalized["folders"]["f1"],
            {
                "id": "f1",
                "name": "文件夹",
                "size": "small",
                "spanW": 1,
                "spanH": 1,
                "apps": ["qq-social", "music-box"],
            },
        )
        self.assertEqual(normalized["folders"]["f2"]["size"], "large")
        self.assertEqual(normalized["folders"]["f2"]["spanW"], 2)
        self.assertEqual(normalized["folders"]["f2"]["spanH"], 2)
        self.assertEqual(len(normalized["folders"]["f2"]["name"]), 24)
        self.assertEqual(normalized["folders"]["f2"]["apps"], ["taobao", "xhs-lite", "wishes"])
        self.assertEqual(normalized["folders"]["f3"]["spanW"], 4)
        self.assertEqual(normalized["folders"]["f3"]["spanH"], 3)
        self.assertEqual(normalized["folders"]["f4"]["size"], "large")
        self.assertEqual(normalized["folders"]["f4"]["spanW"], 3)
        self.assertEqual(normalized["folders"]["f4"]["spanH"], 2)
        self.assertNotIn("", normalized["folders"])
        self.assertNotIn("bad", normalized["folders"])

    def test_get_and_put_home_layout_roundtrip_persists_folders(self):
        fake_settings = {
            "home_layout": {
                "version": 2,
                "positions": {"qq-social": 0, "album": 2},
            }
        }
        app = FastAPI()
        app.include_router(settings_routes.router)
        client = TestClient(app)

        with patch.object(settings_routes, "SETTINGS", fake_settings), patch.object(
            settings_routes, "save_settings"
        ) as mock_save:
            res_get = client.get("/api/home/layout")
            self.assertEqual(res_get.status_code, 200)
            self.assertEqual(
                res_get.json(),
                {
                    "version": 3,
                    "positions": {"qq-social": 0, "album": 2},
                    "folders": {},
                },
            )

            put_payload = {
                "version": 3,
                "positions": {"folder:main": 0, "settings": 8},
                "folders": {
                    "main": {
                        "id": "main",
                        "name": "娱乐",
                        "size": "large",
                        "spanW": 3,
                        "spanH": 3,
                        "apps": ["music-box", "music-station", "album"],
                    }
                },
            }
            res_put = client.put("/api/home/layout", json=put_payload)
            self.assertEqual(res_put.status_code, 200)
            body = res_put.json()
            self.assertTrue(body["ok"])
            self.assertEqual(body["layout"]["version"], 3)
            self.assertEqual(body["layout"]["folders"]["main"]["size"], "large")
            self.assertEqual(body["layout"]["folders"]["main"]["spanW"], 3)
            self.assertEqual(body["layout"]["folders"]["main"]["spanH"], 3)
            self.assertEqual(fake_settings["home_layout"], body["layout"])
            mock_save.assert_called_once_with(fake_settings)

            res_get2 = client.get("/api/home/layout")
            self.assertEqual(res_get2.status_code, 200)
            self.assertEqual(res_get2.json(), body["layout"])


if __name__ == "__main__":
    unittest.main()
