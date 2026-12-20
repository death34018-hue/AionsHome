import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import capabilities
import context_builder
import desktop_presence
import safe_live_stream
import tts
import web_search
from doodle_board import DoodleBoardStore
from routes.capabilities import CapabilityToggle, update_capability
from routes.desktop_presence import (
    BoardReplyRequest,
    MusicYieldRequest,
    post_board_reply,
    yield_desktop_music,
)
from ws import manager


class _FakeWs:
    def __init__(self):
        self.sent: list[dict] = []

    async def send_text(self, text: str):
        self.sent.append(json.loads(text))


class DesktopPresenceTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.state_path = Path(self.tmpdir.name) / "desktop_presence.json"
        self.doodle_store = DoodleBoardStore(Path(self.tmpdir.name) / "doodle.db")
        async def _fake_doodle_gen(*, subject="", actor="aion", context_text="", canonical_shape="", preset_shapes=None):
            base = (preset_shapes or {}).get(canonical_shape)
            if base:
                return {
                    "title": desktop_presence.SHAPE_LABELS.get(canonical_shape, canonical_shape),
                    "strokes": desktop_presence.compile_freehand_strokes(base) if hasattr(desktop_presence, "compile_freehand_strokes") else [
                        {"points": line, "color": "#4CE09B", "width": 8, "smooth": True} for line in base
                    ],
                    "source": "fake",
                }
            return {
                "title": subject or "小云朵",
                "strokes": [
                    {"points": [[0.2, 0.5], [0.5, 0.2], [0.8, 0.5]], "color": "#FFD166", "width": 8, "smooth": True},
                    {"points": [[0.3, 0.7], [0.7, 0.7]], "color": "#7CE8FF", "width": 7, "smooth": False},
                ],
                "source": "fake",
            }

        self.doodle_calls: list[dict] = []

        async def _recording_doodle_gen(**kwargs):
            self.doodle_calls.append(dict(kwargs))
            return await _fake_doodle_gen(**kwargs)

        self.mgr = desktop_presence.DesktopPresenceManager(
            state_path=self.state_path,
            doodle_generator=_recording_doodle_gen,
        )
        self.fake_ws = _FakeWs()
        manager.active.append(self.fake_ws)
        manager.set_desktop_state(self.fake_ws, {"platform": "win32"})
        self.orig_settings = dict(capabilities.SETTINGS)

    def tearDown(self):
        manager.disconnect(self.fake_ws)
        capabilities.SETTINGS.clear()
        capabilities.SETTINGS.update(self.orig_settings)
        self.tmpdir.cleanup()

    def test_capability_toggle_controls_prompt_and_execution(self):
        async def _run():
            # Available + enabled -> prompt injected and concise (<= 5 lines), no duplicate netease tag
            capabilities.set_capability_enabled("desktop_presence", True)
            capabilities.set_capability_enabled("music", True)
            items = await capabilities.build_capability_prompt_items("小鬣狗")
            matched = [it for it in items if "[桌面互动:" in it]
            self.assertEqual(len(matched), 1)
            self.assertLessEqual(len(matched[0].splitlines()), 5)
            self.assertNotIn("[桌面互动:放歌", matched[0])
            self.assertNotIn("heart/fox/star", matched[0])
            self.assertIn("实时手绘", matched[0])
            self.assertIn("小鬣狗", matched[0])
            self.assertIn("适用时机", matched[0])
            music_prompt = next(it for it in items if it.startswith("[MUSIC:"))
            self.assertIn("电脑网易云", music_prompt)

            # Toggle OFF -> no prompt injection, no context injection, desktop notified, command stripped without executing
            res = await update_capability("desktop_presence", CapabilityToggle(enabled=False))
            self.assertTrue(res["ok"])
            self.assertFalse(res["capability"]["enabled"])
            self.assertFalse(res["capability"]["injected_now"])
            self.assertTrue(any(m.get("type") == "desktop_presence_toggled" and m["data"]["enabled"] is False for m in self.fake_ws.sent))

            items_off = await capabilities.build_capability_prompt_items("小鬣狗")
            self.assertFalse(any("[桌面互动:" in it for it in items_off))
            music_prompt_off = next(it for it in items_off if it.startswith("[MUSIC:"))
            self.assertNotIn("电脑网易云", music_prompt_off)

            self.mgr._record_event("doodle", actor="aion", summary="测试惊喜")
            self.assertEqual(self.mgr.recent_context_text(), "")
            with patch("desktop_presence.desktop_presence_mgr", self.mgr), \
                 patch("context_builder.get_active_schedules", new=AsyncMock(return_value=[])), \
                 patch("context_builder.build_routine_prompt", new=AsyncMock(return_value="")):
                block = await context_builder.build_ability_block("小鬣狗")
            self.assertNotIn("桌面互动", block)
            self.assertNotIn("测试惊喜", block)

            before_count = len(self.fake_ws.sent)
            cleaned = await self.mgr.process_commands("好呀[桌面互动:涂鸦|heart]", sender="aion")
            self.assertEqual(cleaned, "好呀")
            self.assertEqual(len(self.fake_ws.sent), before_count)

        asyncio.run(_run())

    def test_offline_desktop_hides_prompt_and_availability(self):
        async def _run():
            capabilities.set_capability_enabled("desktop_presence", True)
            capabilities.set_capability_enabled("music", True)
            manager.disconnect(self.fake_ws)
            avail, reason = capabilities.capability_available("desktop_presence")
            self.assertFalse(avail)
            self.assertIn("不在线", reason)
            items = await capabilities.build_capability_prompt_items("小鬣狗")
            self.assertFalse(any("[桌面互动:" in it for it in items))
            music_prompt = next(it for it in items if it.startswith("[MUSIC:"))
            self.assertNotIn("电脑网易云", music_prompt)

        asyncio.run(_run())

    def test_unified_music_card_triggers_desktop_netease(self):
        async def _run():
            capabilities.set_capability_enabled("desktop_presence", True)
            song = {"id": 108858, "name": "编号89757", "artist": "林俊杰"}

            # 1) Enabled + online -> uses already-resolved song without duplicate search_songs
            with patch("desktop_presence.search_songs") as mock_search, \
                 patch.object(manager, "broadcast", new_callable=AsyncMock) as mock_bc:
                handled = await self.mgr.maybe_play_music_card(song, actor="connor", source="music_cmd")
            self.assertTrue(handled)
            mock_search.assert_not_called()
            takeover_calls = [
                c.args[0]
                for c in mock_bc.call_args_list
                if c.args and c.args[0].get("type") == "desktop_music_takeover"
            ]
            self.assertEqual(len(takeover_calls), 1)
            self.assertEqual(takeover_calls[0]["data"]["song"]["id"], 108858)
            play_cmd = next(m["data"] for m in self.fake_ws.sent if m.get("type") == "desktop_command")
            self.assertEqual(play_cmd["action"], "netease_play")
            self.assertEqual(play_cmd["song_id"], 108858)
            self.assertEqual(play_cmd["actor"], "connor")

            # 2) NetEase action disabled -> returns False without dispatch
            self.fake_ws.sent.clear()
            self.mgr.save_config({"enabled_actions": {"netease": False}})
            with patch.object(manager, "broadcast", new_callable=AsyncMock) as mock_bc:
                self.assertFalse(await self.mgr.maybe_play_music_card(song, actor="aion"))
            self.assertEqual(self.fake_ws.sent, [])
            mock_bc.assert_not_called()

            # 3) Capability disabled -> returns False
            self.mgr.save_config({"enabled_actions": {"netease": True}})
            capabilities.set_capability_enabled("desktop_presence", False)
            self.assertFalse(await self.mgr.maybe_play_music_card(song, actor="aion"))
            self.assertEqual(self.fake_ws.sent, [])

            # 4) Desktop offline -> returns False
            capabilities.set_capability_enabled("desktop_presence", True)
            manager.disconnect(self.fake_ws)
            self.assertFalse(await self.mgr.maybe_play_music_card(song, actor="aion"))

        asyncio.run(_run())

    def test_command_parsing_and_dispatch_all_four_actions(self):
        async def _run():
            capabilities.set_capability_enabled("desktop_presence", True)
            notices: list[str] = []

            async def _record_notice(text: str):
                notices.append(text)

            # 1) Board + doodle shape (desktop-only, must NOT write to doodle_board_store)
            with patch.object(self.doodle_store, "add_item") as mock_add:
                cleaned = await self.mgr.process_commands(
                    "给你留个言。[桌面互动:弹板|少喝冰的|涂鸦:狐狸][桌面互动:涂鸦|heart]",
                    sender="aion",
                    save_system_message=_record_notice,
                )
            self.assertEqual(cleaned, "给你留个言。")
            mock_add.assert_not_called()
            cmd_msgs = [m for m in self.fake_ws.sent if m.get("type") == "desktop_command"]
            self.assertEqual(len(cmd_msgs), 1)
            self.assertEqual(cmd_msgs[0]["data"]["action"], "board")
            self.assertEqual(cmd_msgs[0]["data"]["shape"], "fox")
            self.assertIn("在电脑屏幕上甩了大字", notices[-1])
            self.assertIn("小狐狸", notices[-1])

            # 2) Screen doodle
            self.fake_ws.sent.clear()
            cleaned = await self.mgr.process_commands(
                "看右下角 [桌面互动:涂鸦|clock|去休息]",
                sender="connor",
                save_system_message=_record_notice,
            )
            self.assertEqual(cleaned, "看右下角")
            doodle_cmd = next(m["data"] for m in self.fake_ws.sent if m.get("type") == "desktop_command")
            self.assertEqual(doodle_cmd["action"], "doodle")
            self.assertEqual(doodle_cmd["shape"], "clock")
            self.assertEqual(doodle_cmd["text"], "去休息")
            self.assertIn("在电脑屏幕上画了个时钟", notices[-1])
            self.assertIn("去休息", notices[-1])

            # 3) NetEase play + two-way mutex broadcast
            self.fake_ws.sent.clear()
            with patch("desktop_presence.search_songs", return_value=[{"id": 123456, "name": "稻香", "artist": "周杰伦"}]), \
                 patch.object(manager, "broadcast", new_callable=AsyncMock) as mock_bc:
                await self.mgr.process_commands("[桌面互动:放歌|稻香 周杰伦]", sender="aion")
                takeover_calls = [c.args[0] for c in mock_bc.call_args_list if c.args and c.args[0].get("type") == "desktop_music_takeover"]
                self.assertEqual(len(takeover_calls), 1)
                self.assertEqual(takeover_calls[0]["data"]["song"]["id"], 123456)
            play_cmd = next(m["data"] for m in self.fake_ws.sent if m.get("type") == "desktop_command")
            self.assertEqual(play_cmd["action"], "netease_play")
            self.assertEqual(play_cmd["song_id"], 123456)

            # Web yields -> desktop pauses NetEase
            self.fake_ws.sent.clear()
            with patch("routes.desktop_presence.desktop_presence_mgr", self.mgr):
                await yield_desktop_music(MusicYieldRequest(source="music_station"))
            pause_cmd = next(m["data"] for m in self.fake_ws.sent if m.get("type") == "desktop_command")
            self.assertEqual(pause_cmd["action"], "netease_pause")

            # 4) Mouse tug
            self.fake_ws.sent.clear()
            await self.mgr.process_commands(
                "[桌面互动:抢鼠标|拔河|别熬夜了]",
                sender="aion",
                save_system_message=_record_notice,
            )
            tug_cmd = next(m["data"] for m in self.fake_ws.sent if m.get("type") == "desktop_command")
            self.assertEqual(tug_cmd["action"], "mouse_tug")
            self.assertEqual(tug_cmd["mode"], "tug_of_war")
            self.assertIn("发起了桌面鼠标拔河", notices[-1])
            self.assertIn("别熬夜了", notices[-1])

        asyncio.run(_run())

    def test_freehand_doodle_parsing_and_substring_fix(self):
        async def _run():
            capabilities.set_capability_enabled("desktop_presence", True)
            # Substring bug fix: exact alias match only
            self.assertEqual(desktop_presence.resolve_shape_name("开心的小太阳"), "")
            self.assertEqual(desktop_presence.resolve_shape_name("星巴克拿铁"), "")
            self.assertEqual(desktop_presence.resolve_shape_name("狐狸"), "fox")

            # Empty doodle does not hardcode heart
            empty = desktop_presence.parse_desktop_command("涂鸦")
            self.assertEqual(empty["action"], "doodle")
            self.assertEqual(empty["payload"]["subject"], "")
            self.assertEqual(empty["payload"]["shape"], "")

            # Freeform board doodle
            notices: list[str] = []

            async def _record_notice(text: str):
                notices.append(text)

            self.doodle_calls.clear()
            self.fake_ws.sent.clear()
            cleaned = await self.mgr.process_commands(
                "歇会儿 [桌面互动:弹板|喝口热茶|涂鸦:冒热气的抹茶拿铁]",
                sender="aion",
                save_system_message=_record_notice,
            )
            self.assertEqual(cleaned, "歇会儿")
            self.assertEqual(self.doodle_calls[-1]["subject"], "冒热气的抹茶拿铁")
            board_cmd = next(m["data"] for m in self.fake_ws.sent if m.get("type") == "desktop_command")
            self.assertEqual(board_cmd["doodle_title"], "冒热气的抹茶拿铁")
            self.assertTrue(isinstance(board_cmd["strokes"][0], dict))
            self.assertIn("冒热气的抹茶拿铁", notices[-1])

            # Freeform standalone doodle
            self.doodle_calls.clear()
            self.fake_ws.sent.clear()
            cleaned = await self.mgr.process_commands(
                "送你 [桌面互动:涂鸦|一只戴墨镜的小鬣狗|快休息]",
                sender="connor",
                save_system_message=_record_notice,
            )
            self.assertEqual(cleaned, "送你")
            self.assertEqual(self.doodle_calls[-1]["subject"], "一只戴墨镜的小鬣狗")
            doodle_cmd = next(m["data"] for m in self.fake_ws.sent if m.get("type") == "desktop_command")
            self.assertEqual(doodle_cmd["doodle_title"], "一只戴墨镜的小鬣狗")
            self.assertEqual(doodle_cmd["text"], "快休息")
            self.assertIn("一只戴墨镜的小鬣狗", notices[-1])
            self.assertIn("快休息", notices[-1])

        asyncio.run(_run())

    def test_board_reply_and_caught_context(self):
        async def _run():
            capabilities.set_capability_enabled("desktop_presence", True)
            with patch("routes.desktop_presence.desktop_presence_mgr", self.mgr), \
                 patch.object(self.doodle_store, "add_item") as mock_add, \
                 patch("desktop_presence._append_board_reply_to_chat", new=AsyncMock(return_value={"scope": "chatroom", "target_id": "r1", "msg_id": "m1"})):
                res = await post_board_reply(
                    BoardReplyRequest(
                        text="回来啦，看到你们画的小狐狸了",
                        strokes=[{"points": [[0.1, 0.2], [0.5, 0.6]], "color": "#f2849e", "width": 6}],
                    )
                )
                strokes_only = await post_board_reply(
                    BoardReplyRequest(text="", strokes=[{"points": [[0.1, 0.2], [0.5, 0.6]], "color": "#f2849e", "width": 6}])
                )
            self.assertTrue(res["ok"])
            self.assertTrue(res["desktop_only"])
            self.assertTrue(strokes_only["ok"])
            mock_add.assert_not_called()
            ctx = self.mgr.recent_context_text()
            self.assertIn("回来啦", ctx)

        asyncio.run(_run())

    def test_tts_and_stream_filters_strip_desktop_commands(self):
        self.assertEqual(tts._strip_tags("快去喝水！[桌面互动:抢鼠标|拔河|别熬夜了]"), "快去喝水！")
        self.assertEqual(tts._strip_tags("给你听歌[桌面互动:放歌|稻香"), "给你听歌")

        sf = safe_live_stream.KnownCommandStreamFilter()
        out = sf.feed("好的呀") + sf.feed("[桌面") + sf.feed("互动:涂鸦|heart]") + sf.feed("早点睡") + sf.finish()[0]
        self.assertEqual(out, "好的呀早点睡")

        wf = web_search.WebCommandStreamFilter()
        wout = wf.feed("看屏幕") + wf.feed("[桌面互") + wf.feed("动:弹板|去休息]") + wf.flush()
        self.assertEqual(wout, "看屏幕")

    def test_no_auto_triggers_and_dnd_protects_mouse_tug(self):
        async def _run():
            capabilities.set_capability_enabled("desktop_presence", True)
            self.assertFalse(hasattr(self.mgr, "tick_once"))
            self.assertFalse(hasattr(self.mgr, "_loop"))
            self.assertFalse(hasattr(self.mgr, "start"))

            # Fullscreen / DND blocks mouse_tug (no notice emitted), while board still executes when AI invokes it
            blocked_notices: list[str] = []

            async def _record_blocked(text: str):
                blocked_notices.append(text)

            self.mgr.handle_heartbeat({
                "idle_seconds": 5,
                "active_work_seconds": 120,
                "foreground_process": "wemeetapp.exe",
                "is_fullscreen": False,
            })
            await self.mgr.process_commands("[桌面互动:抢鼠标|拔河|去喝水]", sender="aion", save_system_message=_record_blocked)
            self.assertEqual(blocked_notices, [])
            res_tug = await self.mgr.execute_action("mouse_tug", actor="aion", payload={"mode": "tug_of_war"})
            self.assertEqual(res_tug.get("skipped"), "dnd_active")
            res_board = await self.mgr.execute_action("board", actor="aion", payload={"text": "开完会记得喝水"})
            self.assertTrue(res_board.get("ok"))

            # Continuous active work duration surfaces in context text without triggering desktop commands
            before_count = len(self.fake_ws.sent)
            self.mgr.handle_heartbeat({
                "idle_seconds": 5,
                "active_work_seconds": 80 * 60,
                "foreground_process": "code.exe",
                "is_fullscreen": False,
            })
            ctx = self.mgr.recent_context_text()
            self.assertIn("连续在电脑前活跃", ctx)
            self.assertEqual(len(self.fake_ws.sent), before_count)

        asyncio.run(_run())

    def test_wakeup_injection_helpers_respect_toggle_offline_and_dedup(self):
        async def _run():
            capabilities.set_capability_enabled("desktop_presence", True)
            capabilities.set_capability_enabled("music", True)
            self.mgr._record_event("doodle", actor="aion", summary="桌面偷画了星星")
            self.mgr.handle_heartbeat({"idle_seconds": 5, "active_work_seconds": 100})

            with patch("desktop_presence.desktop_presence_mgr", self.mgr):
                messages = [
                    {"role": "user", "content": "人设"},
                    {"role": "user", "content": "[监控触发] 检查一下"},
                ]
                desktop_presence.inject_desktop_presence_ability(messages, "小鬣狗")
                self.assertEqual(len(messages), 4)
                self.assertIn("[系统能力 - 桌面互动]", messages[1]["content"])
                self.assertIn("[桌面互动:", messages[1]["content"])
                self.assertIn("桌面偷画了星星", messages[1]["content"])
                self.assertEqual(messages[2]["role"], "assistant")

                # Idempotent dedup: second injection skips
                desktop_presence.inject_desktop_presence_ability(messages, "小鬣狗")
                self.assertEqual(len(messages), 4)

                # Music prompt reflects desktop NetEase sync while online+enabled
                self.assertIn("电脑网易云", capabilities.build_music_ability_text())

                # Disabled -> neither wakeup injection nor desktop NetEase music mention
                capabilities.set_capability_enabled("desktop_presence", False)
                msgs_off = [{"role": "user", "content": "触发"}]
                desktop_presence.inject_desktop_presence_ability(msgs_off, "小鬣狗")
                self.assertEqual(len(msgs_off), 1)
                self.assertNotIn("电脑网易云", capabilities.build_music_ability_text())

                # Re-enable but desktop offline -> skips both
                capabilities.set_capability_enabled("desktop_presence", True)
                manager.disconnect(self.fake_ws)
                msgs_offline = [{"role": "user", "content": "触发"}]
                desktop_presence.inject_desktop_presence_ability(msgs_offline, "小鬣狗")
                self.assertEqual(len(msgs_offline), 1)
                self.assertNotIn("电脑网易云", capabilities.build_music_ability_text())

        asyncio.run(_run())

    def test_background_music_helpers_and_autonomy_desktop_commands(self):
        import autonomy
        import schedule

        async def _run():
            capabilities.set_capability_enabled("desktop_presence", True)
            with patch("schedule.search_songs", return_value=[{"id": 5566, "name": "晴天", "artist": "周杰伦"}]), \
                 patch("schedule.get_audio_url", return_value="https://audio.example/5566.mp3"):
                cleaned, cards, atts = await schedule.extract_background_music("去听听 [MUSIC:晴天 周杰伦]")
            self.assertEqual(cleaned, "去听听")
            self.assertEqual(len(cards), 1)
            self.assertEqual(cards[0]["id"], 5566)
            self.assertEqual(atts, [{"type": "music", "name": "晴天", "artist": "周杰伦", "id": 5566}])

            with patch("desktop_presence.desktop_presence_mgr", self.mgr), \
                 patch.object(manager, "broadcast", new_callable=AsyncMock) as mock_bc:
                await schedule.broadcast_background_music(cards, ai_msg_id="m_bg_1", sender="connor", is_chatroom=True)
            music_events = [c.args[0] for c in mock_bc.call_args_list if c.args and c.args[0].get("type") == "music"]
            self.assertEqual(len(music_events), 1)
            self.assertEqual(music_events[0]["data"]["source"], "chatroom")
            self.assertTrue(music_events[0]["data"]["desktop_handled"])
            self.assertFalse(music_events[0]["data"]["autoplay"])
            self.assertTrue(any(
                m.get("type") == "desktop_command" and m["data"]["action"] == "netease_play" and m["data"]["song_id"] == 5566
                for m in self.fake_ws.sent
            ))

            # Autonomy chatroom message executes and strips desktop commands when enabled
            self.fake_ws.sent.clear()
            saved_calls = []

            async def _fake_save(room_id, sender, content, **kwargs):
                saved_calls.append((room_id, sender, content, kwargs))
                return {"id": "cm_auto_1", "room_id": room_id, "sender": sender, "content": content}

            with patch("desktop_presence.desktop_presence_mgr", self.mgr), \
                 patch("schedule._chatroom_sys_msg", new_callable=AsyncMock) as mock_sys, \
                 patch("routes.chatroom._save_msg", new=AsyncMock(side_effect=_fake_save)):
                await autonomy._save_autonomy_chatroom_message("r1", "aion", "休息一下 [桌面互动:弹板|快去喝水]")
            self.assertEqual(saved_calls[-1][2], "休息一下")
            mock_sys.assert_awaited_once()
            self.assertIn("快去喝水", mock_sys.call_args.args[1])
            self.assertTrue(any(
                m.get("type") == "desktop_command" and m["data"]["action"] == "board"
                for m in self.fake_ws.sent
            ))

            # When disabled -> strips command cleanly without executing or emitting notice
            self.fake_ws.sent.clear()
            capabilities.set_capability_enabled("desktop_presence", False)
            with patch("desktop_presence.desktop_presence_mgr", self.mgr), \
                 patch("schedule._chatroom_sys_msg", new_callable=AsyncMock) as mock_sys_off, \
                 patch("routes.chatroom._save_msg", new=AsyncMock(side_effect=_fake_save)):
                await autonomy._save_autonomy_chatroom_message("r1", "aion", "喝水 [桌面互动:弹板|快去喝水]")
            self.assertEqual(saved_calls[-1][2], "喝水")
            self.assertEqual(self.fake_ws.sent, [])
            mock_sys_off.assert_not_awaited()

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
