import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import aiosqlite

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import database
import kitchen
import ws as ws_module
from routes import sync as sync_routes


class _DbContext:
    def __init__(self, path):
        self.path = path
        self.db = None

    async def __aenter__(self):
        self.db = await aiosqlite.connect(self.path, timeout=5.0)
        return self.db

    async def __aexit__(self, exc_type, exc, tb):
        if exc_type:
            await self.db.rollback()
        await self.db.close()
        return False


class WeakNetworkBackendTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "weak_net.db"

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def test_sync_changes_cursor_only_seeds_without_replay(self):
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "CREATE TABLE sync_events ("
                "seq INTEGER PRIMARY KEY AUTOINCREMENT, event_type TEXT, "
                "entity_type TEXT, entity_id TEXT, payload TEXT, created_at REAL)"
            )
            for i in range(5):
                await db.execute(
                    "INSERT INTO sync_events (event_type, entity_type, entity_id, payload, created_at) "
                    "VALUES (?, '', '', '{}', ?)",
                    (f"ev_{i}", float(i)),
                )
            await db.commit()

        with patch.object(sync_routes, "get_db", side_effect=lambda: _DbContext(self.db_path)):
            result = await sync_routes.sync_changes(after=0, limit=200, cursor_only=True)

        self.assertEqual(result["events"], [])
        self.assertEqual(result["latest_seq"], 5)
        self.assertFalse(result["has_more"])
        self.assertFalse(result["reset_required"])

    async def test_ws_broadcast_isolates_stalled_client_and_delivers_healthy(self):
        mgr = ws_module.ConnectionManager()

        class HealthySocket:
            def __init__(self):
                self.sent = []

            async def send_text(self, text):
                self.sent.append(text)

        class StalledSocket:
            async def send_text(self, text):
                await asyncio.sleep(5.0)

        healthy = HealthySocket()
        stalled = StalledSocket()
        mgr.active = [stalled, healthy]

        with (
            patch("expressive_voice.prepare_message", new=AsyncMock()),
            patch("expressive_voice.start_message"),
            patch("proactive_companionship.process_visible_message_event", new=AsyncMock(side_effect=lambda d: (d, False))),
            patch("autonomy_state.process_persona_message_event", new=AsyncMock(side_effect=lambda d: (d, False))),
            patch("sentinel_dispatch.observe_message_event"),
            patch.object(ws_module, "_offer_wechat_mode_event", return_value=False),
            patch("sync_events.is_sync_event_type", return_value=False),
        ):
            t0 = asyncio.get_running_loop().time()
            await mgr.broadcast({"type": "schedule_changed"})
            elapsed = asyncio.get_running_loop().time() - t0

        self.assertEqual(len(healthy.sent), 1)
        self.assertNotIn(stalled, mgr.active)
        self.assertIn(healthy, mgr.active)
        self.assertLess(elapsed, 3.0)

    async def test_kitchen_notify_broadcasts_pending_count_without_full_snapshot(self):
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "CREATE TABLE kitchen_pending ("
                "id TEXT PRIMARY KEY, name TEXT, description TEXT, "
                "source_id TEXT, payload TEXT, created_at REAL, resolved_at REAL)"
            )
            await db.execute(
                "INSERT INTO kitchen_pending VALUES ('p1','egg','d','s1','{}',1.0,NULL)"
            )
            await db.execute(
                "INSERT INTO kitchen_pending VALUES ('p2','milk','d','s2','{}',2.0,3.0)"
            )
            await db.commit()

        broadcast = AsyncMock()
        with (
            patch.object(kitchen, "get_db", side_effect=lambda: _DbContext(self.db_path)),
            patch.object(kitchen, "snapshot", side_effect=AssertionError("notify must not call snapshot")),
            patch.object(kitchen, "SETTINGS", {"kitchen_enabled": True}),
            patch.object(ws_module.manager, "broadcast", broadcast),
        ):
            await kitchen.notify()

        broadcast.assert_awaited_once_with({
            "type": "kitchen_changed",
            "data": {"enabled": True, "pending_count": 1},
        })

    async def test_init_db_enables_wal_mode(self):
        with (
            patch.object(database, "DB_PATH", str(self.db_path)),
            patch.object(database, "_bootstrap_english_corner_schema", new=AsyncMock(return_value=False)),
            patch.object(database, "_recover_lounge_runtime_state", new=AsyncMock()),
            patch("schedule_history.migrate_schedule_history", new=AsyncMock()),
            patch("message_dedup.ensure_message_ingress_dedupe_table", new=AsyncMock()),
            patch("message_reactions.ensure_message_reaction_tables", new=AsyncMock()),
            patch("rps.ensure_rps_tables", new=AsyncMock()),
            patch("app_supervision_ai.ensure_app_supervision_tables", new=AsyncMock()),
            patch("lounge_visit_repository.ensure_lounge_visit_tables", new=AsyncMock()),
            patch("autonomy_state.ensure_autonomy_tables", new=AsyncMock()),
            patch("autonomy_state.expire_overdue_packets", new=AsyncMock()),
            patch("autonomy_niches.ensure_autonomy_niche_tables", new=AsyncMock()),
            patch("sleep_store.ensure_sleep_daily_table", new=AsyncMock()),
            patch("sleep_store.sync_sleep_daily_from_miband", new=AsyncMock()),
            patch("user_mood_status.ensure_mood_status_tables", new=AsyncMock()),
            patch("chat_image_delivery.recover_interrupted_drawings", new=AsyncMock()),
        ):
            # Also ensure tables touched by init_db exist or skip missing optional migrations safely.
            async with aiosqlite.connect(self.db_path) as db:
                await db.execute("CREATE TABLE IF NOT EXISTS chatroom_messages (id TEXT PRIMARY KEY, sender TEXT, room_id TEXT, attachments TEXT DEFAULT '', created_at REAL)")
                await db.execute("CREATE TABLE IF NOT EXISTS schedules (id TEXT PRIMARY KEY, type TEXT, trigger_at TEXT, content TEXT, created_at REAL, status TEXT)")
                await db.commit()
            try:
                await database.init_db()
            except Exception:
                pass
            async with aiosqlite.connect(self.db_path) as db:
                mode = (await (await db.execute("PRAGMA journal_mode")).fetchone())[0]
        self.assertEqual(mode.lower(), "wal")


if __name__ == "__main__":
    unittest.main()
