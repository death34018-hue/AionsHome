import contextlib
from datetime import datetime
import pathlib
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import aiosqlite

from routes import health
import sleep_store


SCHEMA = """
CREATE TABLE health_miband_activity (
    source TEXT NOT NULL,
    measured_at REAL NOT NULL,
    device_name TEXT DEFAULT '',
    raw_kind INTEGER NOT NULL DEFAULT 0,
    intensity INTEGER NOT NULL DEFAULT 0,
    steps INTEGER NOT NULL DEFAULT 0,
    heart_rate INTEGER NOT NULL DEFAULT 0,
    unknown_value INTEGER NOT NULL DEFAULT 0,
    sleep_value INTEGER NOT NULL DEFAULT 0,
    deep_sleep_value INTEGER NOT NULL DEFAULT 0,
    rem_sleep_value INTEGER NOT NULL DEFAULT 0,
    sleep_stage TEXT DEFAULT '',
    synced_at REAL NOT NULL,
    PRIMARY KEY (source, measured_at)
);
CREATE TABLE health_ring_heart_rates (
    id TEXT PRIMARY KEY, device_name TEXT, heart_rate INTEGER NOT NULL,
    measured_at REAL NOT NULL, source TEXT, raw_json TEXT, created_at REAL NOT NULL
);
CREATE TABLE health_ring_latest (
    id INTEGER PRIMARY KEY, device_name TEXT, heart_rate INTEGER,
    measured_at REAL, raw_json TEXT, synced_at REAL NOT NULL
);
CREATE TABLE health_weight_entries (
    date TEXT PRIMARY KEY, weight_kg REAL NOT NULL, note TEXT DEFAULT '',
    created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE health_period_entries (
    id TEXT PRIMARY KEY, start_date TEXT NOT NULL, end_date TEXT DEFAULT '',
    flow TEXT DEFAULT '', symptoms TEXT DEFAULT '', note TEXT DEFAULT '',
    created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE health_heart_config (
    id INTEGER PRIMARY KEY, sleep_low_max INTEGER DEFAULT 65,
    normal_min INTEGER DEFAULT 70, normal_max INTEGER DEFAULT 95,
    elevated_min INTEGER DEFAULT 96, exercise_min INTEGER DEFAULT 100,
    attention_low INTEGER DEFAULT 45, attention_high INTEGER DEFAULT 135,
    large_delta INTEGER DEFAULT 25, night_start_hour INTEGER DEFAULT 0,
    night_end_hour INTEGER DEFAULT 6, stale_minutes INTEGER DEFAULT 30,
    updated_at REAL DEFAULT 0
);
CREATE TABLE health_heart_events (
    id TEXT PRIMARY KEY, event_type TEXT NOT NULL, severity TEXT NOT NULL DEFAULT 'info',
    heart_rate INTEGER NOT NULL, previous_heart_rate INTEGER, delta INTEGER,
    category TEXT DEFAULT '', previous_category TEXT DEFAULT '',
    measured_at REAL NOT NULL, summary TEXT NOT NULL, details_json TEXT DEFAULT '{}',
    created_at REAL NOT NULL
);
"""


def _minute_rows(start_dt: datetime, minutes: int, stage: str = "light"):
    base = start_dt.timestamp()
    return [(base + i * 60, stage) for i in range(minutes)]


class SleepStoreAggregationTest(unittest.TestCase):
    def test_pre_midnight_rolls_over_and_night_wake_merges_while_nap_splits(self):
        rows = []
        # 23:30-23:55 on 11-29 -> rolls over to sleep_date 2026-11-30
        rows.extend(_minute_rows(datetime(2026, 11, 29, 23, 30), 25, "light"))
        # 00:05-03:05 on 11-30 (10m gap from 23:55, should merge into main episode)
        rows.extend(_minute_rows(datetime(2026, 11, 30, 0, 5), 180, "deep"))
        # 03:20-05:20 on 11-30 (15m night wake gap)
        rows.extend(_minute_rows(datetime(2026, 11, 30, 3, 20), 120, "rem"))
        # 14:00-14:30 afternoon nap on 11-30
        rows.extend(_minute_rows(datetime(2026, 11, 30, 14, 0), 30, "light"))

        days = sleep_store.aggregate_miband_sleep_days(rows)
        self.assertEqual(["2026-11-30"], list(days.keys()))
        day = days["2026-11-30"]
        self.assertEqual(355, day["total_min"])
        self.assertEqual(325, day["main_min"])
        self.assertEqual(30, day["nap_min"])
        self.assertEqual(25, day["wake_min"])
        self.assertEqual(2, day["wake_count"])
        self.assertEqual(180, day["deep_min"])
        self.assertEqual(55, day["light_min"])
        self.assertEqual(120, day["rem_min"])
        self.assertEqual(datetime(2026, 11, 29, 23, 30).timestamp(), day["main_start_at"])
        self.assertEqual(datetime(2026, 11, 30, 5, 20).timestamp(), day["main_end_at"])
        self.assertEqual(["main", "main", "main", "nap"], [s["kind"] for s in day["sessions"]])

    def test_drops_truncated_oldest_boundary_fragment(self):
        min_ts = datetime(2026, 10, 22, 10, 5).timestamp()
        rows = _minute_rows(datetime(2026, 10, 22, 10, 5), 20, "light")
        days = sleep_store.aggregate_miband_sleep_days(rows, min_activity_ts=min_ts)
        self.assertEqual({}, days)


class SleepStoreDbAndRoutesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = pathlib.Path(self.temp.name) / "health.db"
        async with aiosqlite.connect(self.db_path) as db:
            await db.executescript(SCHEMA)
            await db.commit()

    async def asyncTearDown(self):
        self.temp.cleanup()

    def get_db(self):
        path = self.db_path

        @contextlib.asynccontextmanager
        async def manager():
            db = await aiosqlite.connect(path)
            try:
                yield db
            finally:
                await db.close()

        return manager()

    async def test_sync_is_idempotent_never_shrinks_and_respects_manual_override(self):
        old_start = datetime(2026, 11, 1, 1, 0).timestamp()
        async with aiosqlite.connect(self.db_path) as db:
            await db.executemany(
                "INSERT INTO health_miband_activity(source,measured_at,device_name,sleep_stage,synced_at) VALUES('mi_band_7',?,?,?,?)",
                [(old_start + i * 60, "Band 7", "deep" if i < 100 else "light", old_start) for i in range(240)],
            )
            await sleep_store.sync_sleep_daily_from_miband(db, target_dates=None, now=old_start + 50000)
            await db.commit()

            # Simulate 45-day pruning deleting half of Nov 1 raw rows: re-backfill must NOT shrink archived day
            await db.execute("DELETE FROM health_miband_activity WHERE measured_at < ?", (old_start + 120 * 60,))
            await sleep_store.sync_sleep_daily_from_miband(db, target_dates=None, now=old_start + 60000)
            await db.commit()
            rows = await sleep_store.list_sleep_daily(db)
            self.assertEqual(1, len(rows))
            self.assertEqual(240, rows[0]["total_min"])

            # Note-only update preserves mi_band_7 source
            saved = await sleep_store.upsert_manual_sleep(
                db,
                sleep_date="2026-11-01",
                main_start_at=rows[0]["main_start_at"],
                main_end_at=rows[0]["main_end_at"],
                total_min=240,
                deep_min=100,
                light_min=140,
                rem_min=0,
                wake_min=0,
                nap_min=0,
                note="睡得不错",
            )
            self.assertEqual("mi_band_7", saved["source"])
            self.assertEqual("睡得不错", saved["note"])

            # Manual override protects against subsequent mi_band sync overwrite
            manual = await sleep_store.upsert_manual_sleep(
                db,
                sleep_date="2026-11-01",
                main_start_at=old_start,
                main_end_at=old_start + 450 * 60,
                total_min=450,
                deep_min=0,
                light_min=0,
                rem_min=0,
                wake_min=0,
                nap_min=0,
                note="手动补录",
            )
            self.assertEqual("manual", manual["source"])
            await sleep_store.sync_sleep_daily_from_miband(db, target_dates={"2026-11-01"})
            await db.commit()
            after = await sleep_store.list_sleep_daily(db)
            self.assertEqual(450, after[0]["total_min"])
            self.assertEqual("manual", after[0]["source"])

    async def test_miband_batch_archives_before_45_day_cleanup_and_routes_broadcast(self):
        now_dt = datetime(2026, 12, 6, 10, 0)
        old_dt = datetime(2026, 10, 2, 2, 0)
        samples = [
            health.MiBandActivitySample(measured_at=old_dt.timestamp() + i * 60, raw_kind=120, sleep_stage="light")
            for i in range(200)
        ] + [
            health.MiBandActivitySample(measured_at=datetime(2026, 12, 6, 1, 0).timestamp() + i * 60, raw_kind=120, sleep_stage="deep")
            for i in range(240)
        ]
        body = health.MiBandActivityBatch(device_name="Xiaomi Smart Band 7", samples=samples)
        broadcasts = AsyncMock()
        with (
            patch.object(health, "get_db", self.get_db),
            patch.object(health, "analyze_heart_rate_entry", AsyncMock(return_value=[])),
            patch.object(health, "get_heart_events", AsyncMock(return_value=[])),
            patch.object(health.manager, "broadcast", broadcasts),
            patch.object(health.time, "time", return_value=now_dt.timestamp()),
        ):
            await health.save_mi_band_activity_batch(body)
            summary = await health.get_health_summary()
            listed = await health.list_sleeps()
            self.assertEqual(2, len(summary["sleeps"]))
            self.assertEqual(2, len(listed["items"]))
            self.assertEqual(200, listed["items"][1]["total_min"])

            deleted = await health.delete_sleep("2026-10-02")
            self.assertEqual({"ok": True}, deleted)
            bad = await health.delete_sleep("bad-date")
            self.assertIn("error", bad)

        broadcast_types = [call.args[0]["type"] for call in broadcasts.await_args_list]
        self.assertIn("health_sleep_updated", broadcast_types)
        self.assertIn("health_sleep_deleted", broadcast_types)


if __name__ == "__main__":
    unittest.main()
