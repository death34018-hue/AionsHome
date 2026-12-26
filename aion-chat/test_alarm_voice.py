import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import aiosqlite

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config
import schedule


class AlarmVoiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tempdir.name) / "test.db"
        self.alarm_dir = Path(self.tempdir.name) / "alarm_tts"
        self.alarm_dir.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                CREATE TABLE schedules (
                    id TEXT PRIMARY KEY,
                    type TEXT NOT NULL,
                    trigger_at TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    ended_at REAL,
                    origin TEXT DEFAULT 'aion',
                    origin_room_id TEXT DEFAULT '',
                    voice_speaker TEXT DEFAULT '',
                    voice_text TEXT DEFAULT '',
                    voice_audio_url TEXT DEFAULT ''
                )
                """
            )
            await db.execute(
                """
                CREATE TABLE chatroom_rooms (
                    id TEXT PRIMARY KEY,
                    type TEXT NOT NULL,
                    updated_at REAL DEFAULT 0
                )
                """
            )
            await db.commit()

    async def asyncTearDown(self):
        self.tempdir.cleanup()

    def _fake_get_db(self):
        @asynccontextmanager
        async def _ctx():
            async with aiosqlite.connect(self.db_path) as db:
                db.row_factory = aiosqlite.Row
                yield db
        return _ctx()

    def test_split_schedule_content_supports_voice_text_and_options(self):
        content, opts = schedule._split_schedule_content(
            "喝水|小鬣狗，快去喝水。",
            allow_voice_text=True,
        )
        self.assertEqual(content, "喝水")
        self.assertEqual(opts["voice_text"], "小鬣狗，快去喝水。")

        content2, opts2 = schedule._split_schedule_content(
            "访谈|event_at=2026-11-09T14:00|id=sch_1",
            allow_voice_text=True,
        )
        self.assertEqual(content2, "访谈")
        self.assertEqual(opts2["event_at"], "2026-11-09T14:00")
        self.assertEqual(opts2["item_id"], "sch_1")
        self.assertNotIn("voice_text", opts2)

    async def test_process_schedule_commands_spawns_alarm_tts_when_voice_text_given(self):
        added = AsyncMock(return_value={"id": "sch_abc", "created": True})
        with patch.object(schedule, "_add_schedule", added), patch.object(
            schedule, "_is_schedule_time_stale", return_value=False
        ), patch.object(schedule, "spawn_alarm_voice_synthesis") as mock_spawn:
            cleaned = await schedule.process_schedule_commands(
                "好。[ALARM:2099-01-01T08:00|起床|小鬣狗，起床了，别赖床。]",
                origin="connor",
                notify=AsyncMock(),
            )

        self.assertEqual(cleaned, "好。")
        added.assert_awaited_once()
        kwargs = added.await_args.kwargs
        self.assertEqual(kwargs["voice_speaker"], "connor")
        self.assertEqual(kwargs["voice_text"], "小鬣狗，起床了，别赖床。")
        self.assertEqual(kwargs["voice_audio_url"], config.DEFAULT_ALARM_AUDIO_URL)
        mock_spawn.assert_called_once_with("sch_abc", "connor", "小鬣狗，起床了，别赖床。")

    async def test_fire_alarm_broadcasts_default_voice_and_wakes_ai(self):
        now_trigger = datetime.now().strftime("%Y-%m-%d %H:%M")
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT INTO schedules (id, type, trigger_at, content, created_at, status, origin, voice_speaker, voice_text, voice_audio_url) "
                "VALUES (?,?,?,?,?,'active',?,?,?,?)",
                ("sch_default", "alarm", now_trigger, "早起", 1.0, "user", "aion", "", config.DEFAULT_ALARM_AUDIO_URL),
            )
            await db.commit()

        mgr = schedule.ScheduleManager()
        mgr._resolve_target = lambda item: {"type": "private"}
        mgr._save_to_private = AsyncMock()
        broadcast = AsyncMock()
        tts_spy = patch.object(schedule, "TTSStreamer")

        async def fake_stream_ai(*args, **kwargs):
            yield "小鬣狗，该起床了。"

        item = {
            "id": "sch_default",
            "type": "alarm",
            "trigger_at": now_trigger,
            "content": "早起",
            "origin": "user",
            "voice_speaker": "aion",
            "voice_text": "",
            "voice_audio_url": config.DEFAULT_ALARM_AUDIO_URL,
        }
        with patch.object(schedule, "DB_PATH", self.db_path), patch.object(
            schedule, "ALARM_TTS_DIR", self.alarm_dir
        ), patch.object(schedule, "get_db", self._fake_get_db), patch.object(
            schedule, "last_user_private_conversation", AsyncMock(return_value={"id": "conv_1", "model": "test"})
        ), patch.object(schedule.manager, "broadcast", broadcast), patch.object(
            schedule, "stream_ai", fake_stream_ai
        ), patch.object(schedule, "recall_memories", AsyncMock(return_value=([], []))), patch.object(
            schedule, "get_active_schedules", AsyncMock(return_value=[])
        ), patch.object(
            schedule, "_process_background_reply_commands", AsyncMock(side_effect=lambda text, **kw: text)
        ), patch("context_builder.fetch_merged_timeline", AsyncMock(return_value=[])), patch(
            "context_builder.render_merged_timeline", return_value=[]
        ), patch("schedule_timeline.build_routine_prompt", AsyncMock(return_value="")), patch(
            "chatroom.resolve_aion_model_with_pool", return_value=("test", False)
        ), patch.object(schedule, "_broadcast_trigger_debug", AsyncMock()), patch.object(
            schedule, "broadcast_background_music", AsyncMock()
        ), patch.object(schedule, "autonomy_prompt_text", AsyncMock(return_value="")), tts_spy as mock_tts:
            await mgr._fire_alarm(item)

        first_event = broadcast.await_args_list[0].args[0]
        self.assertEqual(first_event["type"], "schedule_alarm")
        self.assertEqual(first_event["data"]["audio_url"], config.DEFAULT_ALARM_AUDIO_URL)
        self.assertEqual(first_event["data"]["voice_text"], config.DEFAULT_ALARM_VOICE_TEXT)
        self.assertEqual(first_event["data"]["voice_speaker"], "aion")
        self.assertEqual(broadcast.await_args_list[1].args[0], {"type": "schedule_changed"})
        mock_tts.assert_not_called()
        mgr._save_to_private.assert_awaited_once()
        self.assertFalse(mgr._save_to_private.await_args.kwargs.get("expressive_autoplay", True))

    async def test_fire_alarm_falls_back_when_custom_audio_missing(self):
        now_trigger = datetime.now().strftime("%Y-%m-%d %H:%M")
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT INTO schedules (id, type, trigger_at, content, created_at, status, origin, voice_speaker, voice_text, voice_audio_url) "
                "VALUES (?,?,?,?,?,'active',?,?,?,?)",
                ("sch_missing", "alarm", now_trigger, "吃药", 1.0, "connor", "connor", "记得吃药。", "/alarm-tts/missing.mp3"),
            )
            await db.commit()

        mgr = schedule.ScheduleManager()
        mgr._resolve_target = lambda item: {"type": "chatroom", "room_id": "room_1"}
        broadcast = AsyncMock()
        item = {
            "id": "sch_missing",
            "type": "alarm",
            "trigger_at": now_trigger,
            "content": "吃药",
            "origin": "connor",
            "voice_speaker": "connor",
            "voice_text": "记得吃药。",
            "voice_audio_url": "/alarm-tts/missing.mp3",
        }
        with patch.object(schedule, "DB_PATH", self.db_path), patch.object(
            schedule, "ALARM_TTS_DIR", self.alarm_dir
        ), patch.object(schedule, "get_db", self._fake_get_db), patch.object(
            schedule, "last_user_private_conversation", AsyncMock(return_value=None)
        ), patch.object(schedule.manager, "broadcast", broadcast):
            await mgr._fire_alarm(item)

        first_event = broadcast.await_args_list[0].args[0]
        self.assertEqual(first_event["data"]["audio_url"], config.DEFAULT_ALARM_AUDIO_URL)
        self.assertEqual(first_event["data"]["voice_text"], "记得吃药。")
        self.assertEqual(first_event["data"]["voice_speaker"], "connor")

    async def test_stale_alarm_marks_triggered_without_ringing(self):
        old_trigger = (datetime.now() - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M")
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT INTO schedules (id, type, trigger_at, content, created_at, status, origin, voice_speaker, voice_text, voice_audio_url) "
                "VALUES (?,?,?,?,?,'active',?,?,?,?)",
                ("sch_stale", "alarm", old_trigger, "过期测试", 1.0, "aion", "aion", "迟到了", config.DEFAULT_ALARM_AUDIO_URL),
            )
            await db.commit()

        mgr = schedule.ScheduleManager()
        broadcast = AsyncMock()
        item = {
            "id": "sch_stale",
            "type": "alarm",
            "trigger_at": old_trigger,
            "content": "过期测试",
            "origin": "aion",
            "voice_speaker": "aion",
            "voice_text": "迟到了",
            "voice_audio_url": config.DEFAULT_ALARM_AUDIO_URL,
        }
        with patch.object(schedule, "DB_PATH", self.db_path), patch.object(
            schedule, "ALARM_TTS_DIR", self.alarm_dir
        ), patch.object(schedule.manager, "broadcast", broadcast):
            await mgr._fire_alarm(item)

        self.assertEqual(broadcast.await_count, 1)
        self.assertEqual(broadcast.await_args_list[0].args[0], {"type": "schedule_changed"})


if __name__ == "__main__":
    unittest.main()
