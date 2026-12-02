import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiosqlite


ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


async def _init_schedule_db(db_path: Path):
    async with aiosqlite.connect(db_path) as db:
        await db.execute(
            """
            CREATE TABLE schedules (
                id TEXT PRIMARY KEY,
                type TEXT NOT NULL,
                trigger_at TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                origin TEXT DEFAULT 'aion',
                origin_room_id TEXT DEFAULT '',
                ended_at REAL
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE chatroom_messages (
                id TEXT PRIMARY KEY,
                room_id TEXT NOT NULL,
                sender TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at REAL NOT NULL,
                attachments TEXT DEFAULT '[]',
                reasoning_content TEXT DEFAULT ''
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE chatroom_rooms (
                id TEXT PRIMARY KEY,
                type TEXT NOT NULL DEFAULT 'group',
                updated_at REAL
            )
            """
        )
        await db.execute(
            "INSERT INTO chatroom_rooms (id, type, updated_at) VALUES (?, ?, ?)",
            ("room-1", "group", 0.0),
        )
        await db.commit()


class BackgroundScheduleNoticesTests(unittest.IsolatedAsyncioTestCase):
    async def test_process_schedule_commands_emits_chatroom_system_notice_without_notify(self):
        import schedule

        tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        db_path = Path(tempdir.name) / "chat.db"
        await _init_schedule_db(db_path)

        broadcast = AsyncMock()
        with patch.object(schedule, "get_db", lambda: aiosqlite.connect(db_path)), \
             patch.object(schedule, "get_schedule_origin_name", return_value="Connor"), \
             patch.object(schedule.manager, "broadcast", broadcast):
            cleaned = await schedule.process_schedule_commands(
                "[Monitor:2030-08-07T00:30|确认Ithil是否已经睡沉]",
                None,
                origin="connor",
                origin_room_id="room-1",
                after_msg_id="msg-empty",
            )

        self.assertEqual(cleaned, "")
        async with aiosqlite.connect(db_path) as db:
            sched = await (
                await db.execute("SELECT type, trigger_at, content, origin, origin_room_id FROM schedules")
            ).fetchone()
            sys_row = await (
                await db.execute("SELECT room_id, sender, content FROM chatroom_messages")
            ).fetchone()

        self.assertEqual(sched, ("monitor", "2030-08-07 00:30", "确认Ithil是否已经睡沉", "connor", "room-1"))
        self.assertEqual(sys_row[0], "room-1")
        self.assertEqual(sys_row[1], "system")
        self.assertIn("【Connor】设定了监督：2030-08-07 00:30", sys_row[2])
        self.assertIn("确认Ithil是否已经睡沉", sys_row[2])
        broadcast_types = [call.args[0].get("type") for call in broadcast.await_args_list]
        self.assertIn("chatroom_msg_created", broadcast_types)

    async def test_fire_monitor_peer_dm_and_new_monitor_skips_blank_bubble_but_emits_notice(self):
        import schedule

        tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        db_path = Path(tempdir.name) / "chat.db"
        await _init_schedule_db(db_path)
        async with aiosqlite.connect(db_path) as db:
            await db.execute(
                "INSERT INTO schedules (id, type, trigger_at, content, created_at, status, origin, origin_room_id) VALUES (?,?,?,?,?,?,?,?)",
                ("sch-old", "monitor", "2030-08-07 00:10", "看看有没有睡", 1.0, "active", "connor", "room-1"),
            )
            await db.commit()

        async def fake_stream(messages, model, meta):
            yield "[伙伴私聊：屋里已经黑了，先别喊她。][Monitor:2030-08-07T00:30|确认Ithil是否已经睡沉]"

        mgr = schedule.ScheduleManager()
        save_to_chatroom = AsyncMock()
        broadcast = AsyncMock()
        deliver_peer = AsyncMock()
        fake_monitor_ctx = SimpleNamespace(
            image_result=SimpleNamespace(filename="", no_image_context="", image_bytes=None),
            prompt_attachment=None,
            snapshot_attachment=None,
        )

        with patch.object(schedule, "DB_PATH", db_path), \
             patch.object(schedule, "get_db", lambda: aiosqlite.connect(db_path)), \
             patch.object(schedule, "get_schedule_origin_name", return_value="Connor"), \
             patch.object(schedule, "last_user_private_conversation", AsyncMock(return_value={"id": "conv-1", "model": "test-model"})), \
             patch.object(schedule.manager, "broadcast", broadcast), \
             patch.object(mgr, "_resolve_target", return_value={"type": "chatroom", "room_id": "room-1"}), \
             patch.object(schedule, "_load_connor_stream_runtime", return_value=(lambda m: "test-model", fake_stream, lambda: {"connor_model": "test-model"})), \
             patch.object(schedule, "_tts_voice_for_target", return_value=""), \
             patch.object(schedule, "_process_background_reply_commands", AsyncMock(side_effect=lambda text, **kw: text)), \
             patch.object(schedule, "_broadcast_trigger_debug", AsyncMock()), \
             patch.object(mgr, "_save_to_chatroom", save_to_chatroom), \
             patch("camera.acquire_prompt_monitor_context", AsyncMock(return_value=fake_monitor_ctx)), \
             patch("chatroom.build_connor_group_context", AsyncMock(return_value=([{"role": "user", "content": "ctx"}], None))), \
             patch("app_supervision_ai.inject_app_supervision_context", lambda msgs: None), \
             patch("peer_dm_wake.start_peer_dm", deliver_peer):
            await mgr._fire_monitor({
                "id": "sch-old",
                "type": "monitor",
                "trigger_at": "2030-08-07 00:10",
                "content": "看看有没有睡",
                "origin": "connor",
            })

        deliver_peer.assert_awaited_once()
        save_to_chatroom.assert_not_awaited()
        async with aiosqlite.connect(db_path) as db:
            rows = await (await db.execute("SELECT sender, content FROM chatroom_messages")).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "system")
        self.assertIn("【Connor】设定了监督：2030-08-07 00:30", rows[0][1])

    async def test_autonomy_chatroom_monitor_only_emits_notice_without_blank_bubble(self):
        import autonomy
        import schedule
        import routes.chatroom as chatroom_routes

        tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        db_path = Path(tempdir.name) / "chat.db"
        await _init_schedule_db(db_path)

        save_msg = AsyncMock()
        broadcast = AsyncMock()
        with patch.object(schedule, "get_db", lambda: aiosqlite.connect(db_path)), \
             patch.object(schedule, "get_schedule_origin_name", return_value="Connor"), \
             patch.object(schedule.manager, "broadcast", broadcast), \
             patch.object(chatroom_routes, "_save_msg", save_msg):
            result = await autonomy._save_autonomy_chatroom_message(
                "room-1",
                "connor",
                "[Monitor:2030-08-07T00:30|复查睡眠状态]",
            )

        self.assertIsNone(result)
        save_msg.assert_not_awaited()
        async with aiosqlite.connect(db_path) as db:
            rows = await (await db.execute("SELECT sender, content FROM chatroom_messages")).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "system")
        self.assertIn("【Connor】设定了监督：2030-08-07 00:30", rows[0][1])

    async def test_background_reply_strips_no_reply_tag_while_keeping_monitor_notice(self):
        import schedule

        tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        db_path = Path(tempdir.name) / "chat.db"
        await _init_schedule_db(db_path)

        passthrough = AsyncMock(side_effect=lambda text, *args, **kwargs: text)
        no_supervision = AsyncMock(side_effect=lambda text, **kwargs: (text, None))
        broadcast = AsyncMock()
        with patch.object(schedule, "get_db", lambda: aiosqlite.connect(db_path)), \
             patch.object(schedule, "get_schedule_origin_name", return_value="Connor"), \
             patch.object(schedule.manager, "broadcast", broadcast), \
             patch("routes.chat._process_home_commands", passthrough), \
             patch.object(schedule, "_process_background_wechat_commands", passthrough), \
             patch.object(schedule, "process_band_vibration", passthrough), \
             patch.object(schedule, "process_hug_pillow_commands", passthrough), \
             patch("app_supervision_ai.queue_app_supervision_reply_command", no_supervision), \
             patch("app_supervision_ai.broadcast_app_supervision_command", AsyncMock()):
            only_no_reply = await schedule._process_background_reply_commands(
                "[不回复]",
                target={"type": "chatroom", "room_id": "room-1"},
                conv_id=None,
                sender="connor",
                ai_msg_id="msg-no-reply",
            )
            with_monitor = await schedule._process_background_reply_commands(
                "[不回复][Monitor:2030-08-07T15:20|复查起床状态]",
                target={"type": "chatroom", "room_id": "room-1"},
                conv_id=None,
                sender="connor",
                ai_msg_id="msg-no-reply-monitor",
            )

        self.assertEqual(only_no_reply, "")
        self.assertEqual(with_monitor, "")
        async with aiosqlite.connect(db_path) as db:
            rows = await (await db.execute("SELECT sender, content FROM chatroom_messages")).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "system")
        self.assertIn("【Connor】设定了监督：2030-08-07 15:20", rows[0][1])


if __name__ == "__main__":
    unittest.main()
