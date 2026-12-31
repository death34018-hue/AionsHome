import os
import tempfile
import unittest
from contextlib import asynccontextmanager

import aiosqlite

import chatroom
import main


class AutoDigestLoopTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmpdir.name, "chat.db")
        async with aiosqlite.connect(self.db_path) as db:
            await db.executescript(
                """
                CREATE TABLE messages (
                    id TEXT PRIMARY KEY,
                    role TEXT,
                    created_at REAL
                );
                CREATE TABLE chatroom_rooms (
                    id TEXT PRIMARY KEY,
                    type TEXT
                );
                CREATE TABLE chatroom_messages (
                    id TEXT PRIMARY KEY,
                    room_id TEXT,
                    sender TEXT,
                    created_at REAL
                );
                INSERT INTO chatroom_rooms (id, type) VALUES ('room_group', 'group');
                INSERT INTO chatroom_rooms (id, type) VALUES ('room_peer', 'peer_dm');
                INSERT INTO chatroom_rooms (id, type) VALUES ('room_connor', 'connor_1v1');
                """
            )
            await db.commit()

    async def asyncTearDown(self):
        self._tmpdir.cleanup()

    @asynccontextmanager
    async def _connect(self):
        async with aiosqlite.connect(self.db_path) as db:
            yield db

    async def _insert_private(self, msg_id: str, created_at: float, role: str = "user"):
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT INTO messages (id, role, created_at) VALUES (?, ?, ?)",
                (msg_id, role, created_at),
            )
            await db.commit()

    async def _insert_chatroom(self, msg_id: str, room_id: str, sender: str, created_at: float):
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT INTO chatroom_messages (id, room_id, sender, created_at) VALUES (?, ?, ?, ?)",
                (msg_id, room_id, sender, created_at),
            )
            await db.commit()

    def test_intervals(self):
        self.assertEqual(main.AUTO_DIGEST_CHECK_INTERVAL_SECONDS, 1200)
        self.assertEqual(main.AUTO_DIGEST_IDLE_SECONDS, 1800)
        self.assertEqual(main.AUTO_DIGEST_FAILURE_COOLDOWN_SECONDS, 1800)
        self.assertEqual(chatroom.CONNOR_AUTO_DIGEST_CHECK_INTERVAL_SECONDS, 1200)
        self.assertEqual(chatroom.CONNOR_AUTO_DIGEST_IDLE_SECONDS, 1800)

    async def test_active_user_skips_without_calling_digest(self):
        await self._insert_private("m1", 1000.0)
        state = {"settled_ts": 0.0, "retry_after": 0.0}
        calls = 0

        async def fake_digest():
            nonlocal calls
            calls += 1
            return {"ok": True, "message": "ok"}

        status = await main._run_auto_digest_check(
            state,
            now_ts=1000.0 + 1799.0,
            get_db_fn=self._connect,
            auto_digest_fn=fake_digest,
        )
        self.assertEqual(status, "active")
        self.assertEqual(calls, 0)

    async def test_idle_user_settles_once_and_skips_repeat_ticks(self):
        await self._insert_private("m1", 1000.0)
        state = {"settled_ts": 0.0, "retry_after": 0.0}
        calls = 0

        async def fake_digest():
            nonlocal calls
            calls += 1
            return {"ok": True, "message": "总结完成"}

        status1 = await main._run_auto_digest_check(
            state,
            now_ts=1000.0 + 1800.0,
            get_db_fn=self._connect,
            auto_digest_fn=fake_digest,
        )
        status2 = await main._run_auto_digest_check(
            state,
            now_ts=1000.0 + 2100.0,
            get_db_fn=self._connect,
            auto_digest_fn=fake_digest,
        )
        self.assertEqual(status1, "settled")
        self.assertEqual(status2, "already_settled")
        self.assertEqual(calls, 1)

    async def test_new_group_and_peer_dm_messages_rearm_digest(self):
        await self._insert_private("m1", 1000.0)
        state = {"settled_ts": 0.0, "retry_after": 0.0}
        calls = 0

        async def fake_digest():
            nonlocal calls
            calls += 1
            return {"ok": True, "message": "总结完成"}

        self.assertEqual(
            await main._run_auto_digest_check(
                state, now_ts=2800.0, get_db_fn=self._connect, auto_digest_fn=fake_digest
            ),
            "settled",
        )
        await self._insert_chatroom("c1", "room_group", "user", 3000.0)
        self.assertEqual(
            await main._run_auto_digest_check(
                state, now_ts=4500.0, get_db_fn=self._connect, auto_digest_fn=fake_digest
            ),
            "active",
        )
        self.assertEqual(
            await main._run_auto_digest_check(
                state, now_ts=4800.0, get_db_fn=self._connect, auto_digest_fn=fake_digest
            ),
            "settled",
        )
        await self._insert_chatroom("c2", "room_peer", "aion", 5000.0)
        self.assertEqual(
            await main._run_auto_digest_check(
                state, now_ts=6800.0, get_db_fn=self._connect, auto_digest_fn=fake_digest
            ),
            "settled",
        )
        self.assertEqual(calls, 3)

    async def test_failure_and_partial_anchor_schedule_cooldown_then_retry(self):
        await self._insert_private("m1", 1000.0)
        state = {"settled_ts": 0.0, "retry_after": 0.0}
        results = [
            {"ok": False, "message": "读取待总结消息失败，锚点未变"},
            {"ok": True, "message": "部分消息未完成，锚点停在最后成功写入的分组"},
            {"ok": True, "message": "总结完成"},
        ]
        calls = 0

        async def fake_digest():
            nonlocal calls
            res = results[calls]
            calls += 1
            return res

        self.assertEqual(
            await main._run_auto_digest_check(
                state, now_ts=2800.0, get_db_fn=self._connect, auto_digest_fn=fake_digest
            ),
            "retry_scheduled",
        )
        self.assertEqual(
            await main._run_auto_digest_check(
                state, now_ts=3100.0, get_db_fn=self._connect, auto_digest_fn=fake_digest
            ),
            "cooldown",
        )
        self.assertEqual(calls, 1)

        self.assertEqual(
            await main._run_auto_digest_check(
                state, now_ts=4600.0, get_db_fn=self._connect, auto_digest_fn=fake_digest
            ),
            "retry_scheduled",
        )
        self.assertEqual(
            await main._run_auto_digest_check(
                state, now_ts=4900.0, get_db_fn=self._connect, auto_digest_fn=fake_digest
            ),
            "cooldown",
        )
        self.assertEqual(calls, 2)

        self.assertEqual(
            await main._run_auto_digest_check(
                state, now_ts=6400.0, get_db_fn=self._connect, auto_digest_fn=fake_digest
            ),
            "settled",
        )
        self.assertEqual(calls, 3)


if __name__ == "__main__":
    unittest.main()
