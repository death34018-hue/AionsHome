import base64
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

import desktop_companion


class DesktopCompanionTests(unittest.TestCase):
    def test_parse_command_executable_and_orpheus_uri(self):
        exe = desktop_companion.parse_command_executable('"G:\\音乐\\CloudMusic\\cloudmusic.exe"--webcmd="%1"')
        self.assertEqual(exe, r"G:\音乐\CloudMusic\cloudmusic.exe")
        self.assertIsNone(desktop_companion.parse_command_executable(""))

        uri = desktop_companion.build_orpheus_play_uri(186016)
        self.assertTrue(uri.startswith("orpheus://"))
        decoded = json.loads(base64.b64decode(uri[len("orpheus://"):]).decode("utf-8"))
        self.assertEqual(decoded, {"type": "song", "id": 186016, "cmd": "play", "channel": "webset"})

    def test_board_geometry_centering_and_size(self):
        w, h, x, y = desktop_companion.compute_board_geometry(3440, 1440, 1.25)
        self.assertEqual((w, h), (925, 806))
        self.assertEqual((x, y), ((3440 - 925) // 2, (1440 - 806) // 2))

        w2, h2, x2, y2 = desktop_companion.compute_board_geometry(1920, 1080, 1.0)
        self.assertEqual((w2, h2), (740, 640))
        self.assertEqual((x2, y2), ((1920 - 740) // 2, (1080 - 640) // 2))

    def test_opposite_pull_and_graffiti_font_size(self):
        self.assertAlmostEqual(desktop_companion.compute_opposite_pull(2.0, 0.0, 500.0, 0.0), 0.0)
        self.assertAlmostEqual(desktop_companion.compute_opposite_pull(-50.0, 0.0, 500.0, 0.0), 50.0)
        self.assertGreaterEqual(desktop_companion.pick_graffiti_font_size("去喝水！", 1440), 48)
        self.assertGreaterEqual(desktop_companion.pick_graffiti_font_size("这是一句中等长度的提醒文案哦", 1440), 38)

    def test_interpolation_helpers(self):
        nx, ny = desktop_companion.interpolate_tug_step(100, 100, 1000, 100, gain=0.5, max_step_px=25.0)
        self.assertEqual((nx, ny), (125, 100))

        dense = desktop_companion.interpolate_polyline_points(
            desktop_companion.PRESET_SHAPES["heart"],
            left=10.0,
            top=20.0,
            width=100.0,
            height=100.0,
            step_px=10.0,
        )
        self.assertEqual(len(dense), 1)
        self.assertGreater(len(dense[0]), 15)
        self.assertGreaterEqual(len(desktop_companion.PRESET_SHAPES["heart"][0]), 12)
        self.assertGreaterEqual(len(desktop_companion.PRESET_SHAPES["wave"][0]), 12)

    def test_mouse_tug_resists_user_pull_and_aborts_on_escape(self):
        events: list[str] = []
        moved: list[tuple[int, int]] = []
        bubbles: list[tuple] = []

        ctrl = desktop_companion.MouseTugController(
            on_bubble=lambda *args: bubbles.append(args),
            on_clear_bubble=lambda: None,
            on_event=lambda kind: events.append(kind),
        )

        # 1) Opposite pull does NOT abort prematurely — only Esc does
        ctrl2 = desktop_companion.MouseTugController(
            on_bubble=lambda *args: bubbles.append(args),
            on_clear_bubble=lambda: None,
            on_event=lambda kind: events.append(kind),
        )
        pull_pos = iter([(1000, 500), (1400, 500), (1500, 500), (1600, 500), (1700, 500), (1800, 500)])

        def _stop_after_five(*_args):
            if len(moved) >= 4:
                ctrl2.stop()

        with patch.object(ctrl2, "is_escape_pressed", return_value=False), \
             patch.object(ctrl2, "get_cursor_pos", side_effect=lambda: next(pull_pos, (1800, 500))), \
             patch.object(ctrl2, "monitor_rect_at", return_value=(0, 0, 1920, 1080)), \
             patch.object(ctrl2, "set_cursor_pos", side_effect=lambda x, y: (moved.append((x, y)), _stop_after_five())):
            ctrl2._run({"mode": "tug_of_war", "duration_sec": 6.0})
        self.assertEqual(len(moved), 4)
        self.assertNotIn("mouse_escaped", events)

        # 2) Esc aborts immediately
        moved.clear()
        ticks = {"count": 0}

        def _fake_esc():
            ticks["count"] += 1
            return ticks["count"] >= 2

        with patch.object(ctrl, "is_escape_pressed", side_effect=_fake_esc), \
             patch.object(ctrl, "get_cursor_pos", return_value=(500, 500)), \
             patch.object(ctrl, "monitor_rect_at", return_value=(0, 0, 1920, 1080)), \
             patch.object(ctrl, "set_cursor_pos", side_effect=lambda x, y: moved.append((x, y))):
            ctrl._run({"mode": "tug_of_war", "duration_sec": 6.0})

        self.assertIn("mouse_escaped", events)
        self.assertEqual(len(moved), 1)
        self.assertTrue(len(bubbles) >= 1)

    def test_pause_if_playing_never_falls_back_to_appcommand(self):
        ctrl = desktop_companion.NeteaseDesktopController()
        with patch("desktop_companion.find_cloudmusic_hwnd", return_value=(12345, "Song - Artist")), \
             patch.object(ctrl, "_run_smtc", return_value="NONE") as mock_smtc, \
             patch("desktop_companion.send_appcommand") as mock_appcmd:
            self.assertEqual(ctrl.pause_if_playing(), "NONE")
            mock_smtc.assert_called_once_with("pause")
            mock_appcmd.assert_not_called()

        with patch("desktop_companion.find_cloudmusic_hwnd", return_value=(0, "")), \
             patch.object(ctrl, "_run_smtc") as mock_smtc, \
             patch("desktop_companion.send_appcommand") as mock_appcmd:
            self.assertEqual(ctrl.pause_if_playing(), "NONE")
            mock_smtc.assert_not_called()
            mock_appcmd.assert_not_called()

    def test_mouse_tug_skips_fullscreen(self):
        sensor = desktop_companion.DesktopSensor()
        moved: list[tuple[int, int]] = []
        ctrl = desktop_companion.MouseTugController(sensor=sensor)
        with patch.object(sensor, "get_foreground_info", return_value={"process": "game.exe", "title": "Game", "is_fullscreen": True}), \
             patch.object(ctrl, "set_cursor_pos", side_effect=lambda x, y: moved.append((x, y))):
            ctrl._run({"mode": "tug", "duration_sec": 3.0})
        self.assertEqual(moved, [])

    def test_graffiti_entry_centers_duo_with_strokes_stays_on_screen(self):
        for sw, sh in ((3440, 1440), (1920, 1080)):
            duo = desktop_companion.compute_graffiti_entry_centers(sw, sh, 2, has_strokes=True)
            self.assertEqual(len(duo), 2)
            for _cx, cy in duo:
                self.assertGreaterEqual(cy, int(sh * 0.30))
                self.assertLessEqual(cy, int(sh * 0.75))
            self.assertGreater(duo[1][1], duo[0][1] + 150)

            duo_plain = desktop_companion.compute_graffiti_entry_centers(sw, sh, 2, has_strokes=False)
            self.assertGreater(duo_plain[1][1], duo_plain[0][1] + 150)

            single_stroke = desktop_companion.compute_graffiti_entry_centers(sw, sh, 1, has_strokes=True)
            single_plain = desktop_companion.compute_graffiti_entry_centers(sw, sh, 1, has_strokes=False)
            single_rest = desktop_companion.compute_graffiti_entry_centers(sw, sh, 1, has_strokes=True, rest_mode=True)
            self.assertGreater(single_stroke[0][1], single_plain[0][1])
            self.assertGreater(single_rest[0][1], int(sh * 0.40))

        # Verify 3440x1440 duo + strokes keeps doodle strictly above Entry 0 and inside screen bounds
        duo_3440 = desktop_companion.compute_graffiti_entry_centers(3440, 1440, 2, has_strokes=True)
        content_top = float(duo_3440[0][1] - 100)
        content_bottom = float(duo_3440[1][1] + 80)
        _left, top, size = desktop_companion.compute_non_overlapping_doodle_box(
            3440, 1440,
            content_top=content_top,
            content_bottom=content_bottom,
            bottom_limit=1440.0 - 52.0 - 90.0,
            preferred="above",
        )
        self.assertGreaterEqual(top, 48.0)
        self.assertLessEqual(top + size, content_top - 20.0 + 0.1)

    def test_non_overlapping_doodle_box_above_and_below(self):
        # 1) Plenty of headroom above -> places doodle strictly above content_top
        left, top, size = desktop_companion.compute_non_overlapping_doodle_box(
            3440, 1440,
            content_top=680.0,
            content_bottom=820.0,
            bottom_limit=1300.0,
            preferred="above",
        )
        self.assertLessEqual(top + size, 680.0 - 20.0 + 0.1)
        self.assertGreaterEqual(top, 48.0)
        self.assertAlmostEqual(left, (3440 - size) / 2.0)

        # 2) Tight above space, plenty below -> drops below content_bottom
        left2, top2, size2 = desktop_companion.compute_non_overlapping_doodle_box(
            1920, 1080,
            content_top=140.0,
            content_bottom=300.0,
            bottom_limit=940.0,
            preferred="above",
        )
        self.assertGreaterEqual(top2, 300.0 + 20.0 - 0.1)
        self.assertLessEqual(top2 + size2, 940.0 + 0.1)

    def test_autoclear_holds_while_user_is_away_and_clears_after_return(self):
        tracker = desktop_companion.GraffitiAutoClearTracker()
        tracker.arm(20.0, idle_seconds=120.0, hold_if_away=True, now=100.0)
        self.assertTrue(tracker.waiting_for_return)
        self.assertFalse(tracker.should_clear(idle_seconds=150.0, now=500.0))

        # User comes back -> transition starts fresh 20s countdown (does not vanish right away)
        self.assertFalse(tracker.should_clear(idle_seconds=1.0, now=505.0))
        self.assertFalse(tracker.waiting_for_return)
        self.assertFalse(tracker.should_clear(idle_seconds=2.0, now=524.0))

        # Extend via typing resets countdown
        tracker.reset(30.0, now=524.0)
        self.assertFalse(tracker.should_clear(idle_seconds=0.5, now=550.0))
        self.assertTrue(tracker.should_clear(idle_seconds=10.0, now=554.0))

    def test_graffiti_history_store_persistence_and_cap(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            hist_path = Path(tmp) / "history.json"
            store = desktop_companion.GraffitiHistoryStore(hist_path, max_items=5)
            for idx in range(7):
                store.add("board", {"actor": "aion" if idx % 2 == 0 else "connor", "actor_name": "Aion", "text": f"留言{idx}", "shape": "heart"})

            reloaded = desktop_companion.GraffitiHistoryStore(hist_path, max_items=5)
            self.assertEqual(reloaded.count(), 5)
            self.assertIn("留言6", reloaded.latest()["summary"])
            self.assertIn("留言2", reloaded.get_by_index(4)["summary"])
            self.assertIsNone(reloaded.get_by_index(5))

    def test_duo_board_auto_merge_and_history_replace(self):
        import tempfile

        aion_cmd = {
            "action": "board",
            "actor": "aion",
            "actor_name": "Aion",
            "entries": [{"actor": "aion", "name": "Aion", "text": "少熬夜"}],
            "shape": "fox",
            "strokes": desktop_companion.PRESET_SHAPES["fox"],
            "rest_mode": False,
        }
        connor_text_only = {
            "action": "board",
            "actor": "connor",
            "actor_name": "Connor",
            "entries": [{"actor": "connor", "name": "Connor", "text": "喝口水再写"}],
            "shape": "",
            "strokes": [],
            "rest_mode": False,
        }
        merged_keep_fox = desktop_companion.merge_duo_board_cmd(aion_cmd, connor_text_only)
        self.assertIsNotNone(merged_keep_fox)
        self.assertEqual(len(merged_keep_fox["entries"]), 2)
        self.assertEqual(merged_keep_fox["actor_name"], "Aion & Connor")
        self.assertEqual(merged_keep_fox["shape"], "fox")
        self.assertEqual(merged_keep_fox["stroke_actor"], "aion")

        connor_with_heart = {
            **connor_text_only,
            "shape": "heart",
            "strokes": desktop_companion.PRESET_SHAPES["heart"],
        }
        merged_heart = desktop_companion.merge_duo_board_cmd(aion_cmd, connor_with_heart)
        self.assertIsNotNone(merged_heart)
        self.assertEqual(merged_heart["shape"], "heart")
        self.assertEqual(merged_heart["stroke_actor"], "connor")

        # Same actor, already-duo, or rest_mode must not merge
        self.assertIsNone(desktop_companion.merge_duo_board_cmd(aion_cmd, aion_cmd))
        self.assertIsNone(desktop_companion.merge_duo_board_cmd(merged_keep_fox, connor_text_only))
        self.assertIsNone(desktop_companion.merge_duo_board_cmd(aion_cmd, {**connor_text_only, "rest_mode": True}))

        # History replace updates in place without duplicating count
        with tempfile.TemporaryDirectory() as tmp:
            store = desktop_companion.GraffitiHistoryStore(Path(tmp) / "h.json")
            first = store.add("board", aion_cmd)
            updated = store.replace(first["id"], "board", merged_keep_fox)
            self.assertIsNotNone(updated)
            self.assertEqual(store.count(), 1)
            self.assertEqual(store.latest()["actor_name"], "Aion & Connor")
            self.assertIn("少熬夜", store.latest()["summary"])
            self.assertIn("喝口水再写", store.latest()["summary"])

    def test_normalize_render_strokes_legacy_and_rich(self):
        # Legacy bare polyline
        legacy = desktop_companion.normalize_render_strokes(
            [[[0.1, 0.2], [0.9, 0.8]]],
            default_color="#4CE09B",
            default_width=9,
        )
        self.assertEqual(len(legacy), 1)
        self.assertEqual(legacy[0]["color"], "#4CE09B")
        self.assertEqual(legacy[0]["width"], 9)
        self.assertTrue(legacy[0]["smooth"])

        # Rich multi-color dict, 1-point dot promotion, chroma-key rejection, smooth=False
        rich = desktop_companion.normalize_render_strokes(
            [
                {"points": [[0.5, 0.5]], "color": "#010203", "width": 12, "smooth": False},
                {"points": [[0.2, 0.3], [0.8, 0.3]], "color": "#fd6", "width": 30, "smooth": True},
                {"points": []},
            ],
            default_color="#62B0FF",
        )
        self.assertEqual(len(rich), 2)
        self.assertEqual(len(rich[0]["points"]), 2)
        self.assertEqual(rich[0]["color"], "#62B0FF")
        self.assertFalse(rich[0]["smooth"])
        self.assertEqual(rich[1]["color"], "#FFDD66")
        self.assertEqual(rich[1]["width"], 16)

    def test_graffiti_history_and_merge_preserve_doodle_title(self):
        import tempfile

        aion_cmd = {
            "action": "board",
            "actor": "aion",
            "actor_name": "Aion",
            "entries": [{"actor": "aion", "name": "Aion", "text": "喝口水"}],
            "shape": "热拿铁",
            "doodle_title": "冒热气的热拿铁",
            "strokes": [
                {"points": [[0.2, 0.4], [0.8, 0.4]], "color": "#FFF3D6", "width": 8, "smooth": True},
            ],
            "rest_mode": False,
        }
        connor_text_only = {
            "action": "board",
            "actor": "connor",
            "actor_name": "Connor",
            "entries": [{"actor": "connor", "name": "Connor", "text": "我加点奶"}],
            "shape": "",
            "strokes": [],
            "rest_mode": False,
        }
        merged = desktop_companion.merge_duo_board_cmd(aion_cmd, connor_text_only)
        self.assertIsNotNone(merged)
        self.assertEqual(merged["doodle_title"], "冒热气的热拿铁")

        with tempfile.TemporaryDirectory() as tmp:
            store = desktop_companion.GraffitiHistoryStore(Path(tmp) / "h.json")
            item = store.add("board", merged)
            self.assertEqual(item["doodle_title"], "冒热气的热拿铁")
            self.assertIn("冒热气的热拿铁", item["summary"])

    def test_graffiti_stays_until_manual_clear(self):
        import tempfile
        import tkinter as tk

        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                g = desktop_companion.DirectScreenGraffiti(
                    root,
                    on_submit_reply=lambda _t: None,
                    on_rest_accepted=lambda: None,
                    history=desktop_companion.GraffitiHistoryStore(Path(tmp) / "h.json"),
                )
                g.present({
                    "action": "board",
                    "actor": "aion",
                    "actor_name": "Aion",
                    "entries": [{"actor": "aion", "name": "Aion", "text": "先看消息"}],
                    "shape": "",
                    "strokes": [],
                })
                self.assertIsNone(g._clear_after)
                self.assertIsNotNone(g._active_board_cmd)

                # Connor follows up while Aion is still on screen -> auto-merges into 1 duo history item
                g.present({
                    "action": "board",
                    "actor": "connor",
                    "actor_name": "Connor",
                    "entries": [{"actor": "connor", "name": "Connor", "text": "我也补充一句"}],
                    "shape": "heart",
                    "strokes": desktop_companion.PRESET_SHAPES["heart"],
                })
                self.assertIsNone(g._clear_after)
                self.assertEqual(g.history.count(), 1)
                self.assertEqual(g.history.latest()["actor_name"], "Aion & Connor")

                # Doodles also stay permanently without an auto-clear timer until manual clear
                g.play_doodle({"action": "doodle", "actor": "aion", "actor_name": "Aion", "shape": "star", "text": "盯"})
                self.assertIsNone(g._clear_after)
                self.assertIsNone(g._active_board_cmd)

                # Multi-color rich-stroke doodle renders cleanly via play_doodle and present
                rich_strokes = [
                    {"points": [[0.2, 0.4], [0.5, 0.2], [0.8, 0.4]], "color": "#FFD166", "width": 8, "smooth": True},
                    {"points": [[0.45, 0.55], [0.454, 0.554]], "color": "#FF8FAB", "width": 10, "smooth": False},
                ]
                g.play_doodle({
                    "action": "doodle",
                    "actor": "connor",
                    "actor_name": "Connor",
                    "shape": "小云朵",
                    "doodle_title": "飘过的小云朵",
                    "strokes": rich_strokes,
                    "text": "休息一下",
                })
                self.assertIsNone(g._clear_after)
                g.present({
                    "action": "board",
                    "actor": "aion",
                    "actor_name": "Aion",
                    "entries": [{"actor": "aion", "name": "Aion", "text": "喝水"}],
                    "shape": "小雏菊",
                    "doodle_title": "小雏菊",
                    "strokes": rich_strokes,
                })
                self.assertIsNone(g._clear_after)
                g.clear()
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
