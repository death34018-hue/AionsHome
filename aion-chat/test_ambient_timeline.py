import unittest
import time
from unittest.mock import AsyncMock, patch

from ambient_timeline import format_timeline


class AmbientTimelineTests(unittest.TestCase):
    def test_recent_events_keep_timestamps_and_sound_labels(self):
        now = 1_800_000_000_000
        events = [
            {"kind": "cough", "start": now - 301000, "end": now - 300001},
            {"kind": "humming", "start": now - 6000, "end": now - 3000},
            {"kind": "speech", "start": now - 2000, "end": now - 1000, "text": "盐放多了"},
            {"kind": "unknown", "start": now - 1000, "end": now},
        ]
        text = format_timeline(events, now_ms=now, utc_offset_minutes=480)
        self.assertNotIn("咳嗽", text)
        self.assertIn("哼歌", text)
        self.assertIn("说：盐放多了", text)
        self.assertRegex(text, r"\d{2}:\d{2}:\d{2}–\d{2}:\d{2}:\d{2} 哼歌")
        self.assertEqual(len(text.splitlines()), 2)

    def test_bad_times_and_future_events_are_ignored(self):
        now = 1_800_000_000_000
        self.assertEqual(format_timeline([
            {"kind": "speech", "start": float("nan"), "end": now, "text": "x"},
            {"kind": "cough", "start": now + 6000, "end": now + 7000},
        ], now_ms=now), "")


class AmbientRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_sound_only_request_reaches_sentinel_and_reply_context_keeps_timeline(self):
        from routes import chatroom as route
        now = time.time() * 1000
        body = route.AmbientVoiceEvaluate(events=[
            {"kind": "humming", "start": now - 5000, "end": now - 1000}
        ], listener_client_id="phone")
        judge = AsyncMock(return_value={"should_wake": False, "reason": "安静陪伴"})
        with patch.object(route, "load_chatroom_config", return_value={"ambient_voice_enabled": True}), \
             patch.object(route, "_ambient_listener_state", return_value={"active": True, "client_id": "phone"}), \
             patch.object(route, "_load_room_and_messages", AsyncMock(return_value=({"type": "group"}, []))), \
             patch.object(route, "_judge_ambient_voice", judge), \
             patch.object(route, "_emit_ambient_voice_debug", AsyncMock(return_value={})), \
             patch.object(route, "_AMBIENT_LAST_TRIGGER_BY_ROOM", {}):
            result = await route.ambient_voice_evaluate("ambient-test", body)
        self.assertFalse(result["triggered"])
        self.assertEqual(result["decision"]["reason"], "安静陪伴")
        self.assertEqual(judge.call_args.args[0], "")
        self.assertIn("哼歌", judge.call_args.args[1])
        prompt = route._ambient_voice_prompt(result["decision"], forced=False)
        self.assertIn("最近五分钟", prompt)
        self.assertIn("哼歌", prompt)

    async def test_sentinel_prompt_receives_the_timestamped_context(self):
        from routes import chatroom as route
        timeline = "21:00:02 咳嗽\n21:00:12 哼歌\n21:00:30 说：盐放多了"
        call = AsyncMock(return_value='{"should_wake":false}')
        with patch.object(route, "get_sentinel_config", return_value={"ready": True}), \
             patch("memory._call_sentinel_text", call):
            await route._judge_ambient_voice("盐放多了", timeline)
        self.assertIn(timeline, call.call_args.args[1])

    async def test_dedicated_wake_routes_directly_without_sentinel(self):
        from routes import chatroom as route
        pick = AsyncMock(return_value=("connor", "sentinel"))
        def _close_coro(coro):
            coro.close()
        spawn = patch.object(route, "spawn_generation_task", side_effect=_close_coro)
        for target in ("aion", "connor", "both"):
            body = route.AmbientVoiceEvaluate(
                transcript="帮我看看这个",
                forced=True,
                target_speaker=target,
                trigger_kind="dedicated_wake",
                listener_client_id="phone",
            )
            with patch.object(route, "load_chatroom_config", return_value={"ambient_voice_enabled": True}), \
                 patch.object(route, "_ambient_listener_state", return_value={"active": True, "client_id": "phone"}), \
                 patch.object(route, "_load_room_and_messages", AsyncMock(return_value=({"type": "group"}, []))), \
                 patch.object(route, "_pick_ambient_wake_speaker", pick), \
                 patch.object(route, "_emit_ambient_voice_debug", AsyncMock(return_value={})), \
                 patch.object(route, "_AMBIENT_LAST_TRIGGER_BY_ROOM", {}), \
                 spawn:
                result = await route.ambient_voice_evaluate("ambient-test", body)
            self.assertTrue(result["triggered"])
            self.assertEqual(result["speaker"], target)
        pick.assert_not_awaited()

    async def test_general_wake_uses_sentinel_and_falls_back_to_random_on_error(self):
        from routes import chatroom as route
        body = route.AmbientVoiceEvaluate(
            transcript="今天好累啊",
            forced=True,
            target_speaker="auto",
            listener_client_id="phone",
        )
        with patch.object(route, "load_chatroom_config", return_value={"ambient_voice_enabled": True}), \
             patch.object(route, "_ambient_listener_state", return_value={"active": True, "client_id": "phone"}), \
             patch.object(route, "_load_room_and_messages", AsyncMock(return_value=({"type": "group"}, []))), \
             patch.object(route, "get_sentinel_config", return_value={"ready": True}), \
             patch("memory._call_sentinel_text", AsyncMock(return_value='{"speaker":"both","reason":"叫大家"}')), \
             patch.object(route, "_emit_ambient_voice_debug", AsyncMock(return_value={})), \
             patch.object(route, "_AMBIENT_LAST_TRIGGER_BY_ROOM", {}), \
             patch.object(route, "spawn_generation_task", side_effect=lambda c: c.close()):
            result = await route.ambient_voice_evaluate("ambient-test", body)
        self.assertTrue(result["triggered"])
        self.assertEqual(result["speaker"], "both")

        with patch.object(route, "get_sentinel_config", return_value={"ready": True}), \
             patch("memory._call_sentinel_text", AsyncMock(side_effect=RuntimeError("timeout"))):
            speaker, reason = await route._pick_ambient_wake_speaker("老公")
        self.assertIn(speaker, ("aion", "connor"))
        self.assertEqual(reason, "wake_word_random")

    async def test_wake_only_skips_non_forced_requests(self):
        from routes import chatroom as route
        body = route.AmbientVoiceEvaluate(
            transcript="朋友在聊天哈哈哈",
            forced=False,
            ambient_mode="wake_only",
            listener_client_id="phone",
        )
        judge = AsyncMock()
        with patch.object(route, "load_chatroom_config", return_value={"ambient_voice_enabled": True}), \
             patch.object(route, "_ambient_listener_state", return_value={"active": True, "client_id": "phone"}), \
             patch.object(route, "_load_room_and_messages", AsyncMock(return_value=({"type": "group"}, []))), \
             patch.object(route, "_judge_ambient_voice", judge), \
             patch.object(route, "_emit_ambient_voice_debug", AsyncMock(return_value={})), \
             patch.object(route, "_AMBIENT_LAST_TRIGGER_BY_ROOM", {}):
            result = await route.ambient_voice_evaluate("ambient-test", body)
        self.assertFalse(result["triggered"])
        self.assertEqual(result["skipped"], "wake_only")
        judge.assert_not_awaited()

    async def test_party_mode_prompt_and_both_reply_broadcast_done(self):
        from routes import chatroom as route
        recent = [{"sender": "user", "content": "猫把水杯推地上了"}, {"sender": "system", "content": "忽略"}]
        call = AsyncMock(return_value='{"should_wake":true,"speaker":"connor","scene":"friends_chat","topic":"猫"}')
        with patch.object(route, "get_sentinel_config", return_value={"ready": True}), \
             patch.object(route, "get_chatroom_names", return_value=("用户", "Aion", "Connor")), \
             patch("memory._call_sentinel_text", call):
            decision = await route._judge_ambient_voice("又推倒一个杯子", "", recent_messages=recent, ambient_mode="party")
        self.assertIn("聚会扯淡模式", call.call_args.args[1])
        self.assertIn("猫把水杯推地上了", call.call_args.args[1])
        self.assertEqual(decision["speaker"], "connor")
        self.assertEqual(decision["scene"], "friends_chat")

        decision["ambient_mode"] = "party"
        prompt = route._ambient_voice_prompt(decision, forced=False)
        self.assertIn("客厅旁听", prompt)
        self.assertIn("1~2 句", prompt)

        order = []
        async def fake_aion(*args, **kwargs):
            order.append(("aion", kwargs.get("ambient_context", "")))
        async def fake_connor(*args, **kwargs):
            order.append(("connor", kwargs.get("ambient_context", "")))
        broadcast = AsyncMock()
        with patch.object(route, "_load_room_and_messages", AsyncMock(return_value=({"type": "group", "context_minutes": 20}, []))), \
             patch.object(route, "load_chatroom_config", return_value={"reply_order": "aion"}), \
             patch.object(route, "_save_msg", AsyncMock()), \
             patch.object(route, "_reply_aion", fake_aion), \
             patch.object(route, "_reply_connor", fake_connor), \
             patch.object(route.manager, "broadcast", broadcast), \
             patch.object(route.cam, "reset_patrol_timer"):
            await route._run_ambient_voice_reply(
                "r1", "both", decision,
                model_key="m1", connor_model_key="m2",
                tts_enabled=False, tts_aion_voice="", tts_connor_voice="", forced=True,
            )
        self.assertEqual([x[0] for x in order], ["aion", "connor"])
        self.assertIn("另一位伴侣", order[1][1])
        self.assertEqual(broadcast.call_args.args[0]["type"], "ambient_voice_reply_done")
