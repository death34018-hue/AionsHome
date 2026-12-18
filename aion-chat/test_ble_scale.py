import contextlib
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

import aiosqlite
from cryptography.hazmat.primitives.ciphers.aead import AESCCM

import ble_scale
from routes import health


SCHEMA = """
CREATE TABLE health_weight_entries (
    date TEXT PRIMARY KEY,
    weight_kg REAL NOT NULL,
    note TEXT DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE health_weight_readings (
    id TEXT PRIMARY KEY,
    date TEXT NOT NULL,
    period TEXT NOT NULL,
    weight_kg REAL NOT NULL,
    raw_aux INTEGER DEFAULT 0,
    source TEXT DEFAULT 'ble_scale',
    device_name TEXT DEFAULT '',
    frame_counter INTEGER DEFAULT 0,
    measured_at REAL NOT NULL,
    created_at REAL NOT NULL
);
"""


def _build_mibeacon_scale_packet(
    mac: str,
    beaconkey_hex: str,
    weight_kg: float,
    *,
    raw_aux: int = 9522,
    frame_cnt: int = 2,
    ext_cnt: bytes = b"\x08\x00\x00",
    product_id: bytes = b"\x29\x90",
) -> bytes:
    frame_ctrl = b"\x48\x59"  # v5 (0x5000) | has_object (0x0040) | encrypted (0x0008) -> 0x5948 LE = 48 59
    cnt_b = bytes([frame_cnt & 0xFF])
    weight_raw = int(round(weight_kg * 100))
    plaintext = b"\x1b\x4a\x04" + raw_aux.to_bytes(2, "little") + weight_raw.to_bytes(2, "little")
    mac_rev = bytes.fromhex(mac.replace(":", ""))[::-1]
    nonce = mac_rev + product_id + cnt_b + ext_cnt
    enc = AESCCM(bytes.fromhex(beaconkey_hex), tag_length=4).encrypt(nonce, plaintext, b"\x11")
    ct, mic = enc[:-4], enc[-4:]
    return frame_ctrl + product_id + cnt_b + ct + ext_cnt + mic


class BleScaleDecoderTest(unittest.TestCase):
    def test_decode_valid_mibeacon_v5_packet(self):
        mac = "E2:00:00:01:F0:E6"
        key = "00112233445566778899aabbccddeeff"
        pkt = _build_mibeacon_scale_packet(mac, key, 64.95, raw_aux=9522, frame_cnt=7, ext_cnt=b"\x08\x00\x00")
        decoded = ble_scale.decode_mibeacon_scale_packet(mac, key, pkt)
        self.assertIsNotNone(decoded)
        self.assertEqual(decoded["obj_id"], 0x4A1B)
        self.assertEqual(decoded["weight_kg"], 64.95)
        self.assertEqual(decoded["raw_aux"], 9522)
        self.assertEqual(decoded["frame_counter"], 0x00000807)

    def test_reject_wrong_mac_or_tampered_mic(self):
        mac = "E2:00:00:01:F0:E6"
        key = "00112233445566778899aabbccddeeff"
        pkt = _build_mibeacon_scale_packet(mac, key, 64.95)
        self.assertIsNone(ble_scale.decode_mibeacon_scale_packet("AA:BB:CC:DD:EE:FF", key, pkt))
        tampered = pkt[:-1] + bytes([pkt[-1] ^ 0xFF])
        self.assertIsNone(ble_scale.decode_mibeacon_scale_packet(mac, key, tampered))


class BleScaleIngestionTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "scale.db"
        async with aiosqlite.connect(self.db_path) as db:
            await db.executescript(SCHEMA)
            await db.commit()
        self.cfg = {
            "enabled": True,
            "device_name": "苏子智能体脂秤A181",
            "min_weight_kg": 50.0,
            "max_weight_kg": 70.0,
            "max_jump_kg": 5.0,
            "morning_start_hour": 8,
            "morning_end_hour": 11,
            "evening_start_hour": 22,
            "evening_end_hour": 1,
            "dedup_same_weight_seconds": 900,
            "settle_merge_seconds": 300,
        }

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

    async def test_roommate_and_jump_filters(self):
        broadcaster = AsyncMock()
        # Roommate ~80.2 kg and pet/object 12 kg rejected
        r1 = await ble_scale.record_scale_reading(
            80.20,
            measured_at=datetime(2026, 12, 18, 8, 0).timestamp(),
            cfg=self.cfg,
            db_provider=self.get_db,
            broadcaster=broadcaster,
        )
        self.assertFalse(r1["accepted"])
        self.assertEqual(r1["reason"], "out_of_range")

        r2 = await ble_scale.record_scale_reading(
            12.00,
            measured_at=datetime(2026, 12, 18, 8, 5).timestamp(),
            cfg=self.cfg,
            db_provider=self.get_db,
            broadcaster=broadcaster,
        )
        self.assertFalse(r2["accepted"])
        self.assertEqual(r2["reason"], "out_of_range")

        # Valid 64.50 kg accepted
        r3 = await ble_scale.record_scale_reading(
            64.50,
            measured_at=datetime(2026, 12, 18, 8, 10).timestamp(),
            cfg=self.cfg,
            db_provider=self.get_db,
            broadcaster=broadcaster,
        )
        self.assertTrue(r3["accepted"])

        # Sudden 8.5 kg drop to 56.00 kg rejected by jump guard
        r4 = await ble_scale.record_scale_reading(
            56.00,
            measured_at=datetime(2026, 12, 18, 8, 30).timestamp(),
            cfg=self.cfg,
            db_provider=self.get_db,
            broadcaster=broadcaster,
        )
        self.assertFalse(r4["accepted"])
        self.assertEqual(r4["reason"], "jump_too_large")

    async def test_morning_first_and_preserves_manual_note(self):
        broadcaster = AsyncMock()

        # Day 1: Pre-existing manual fasted entry must NOT be overwritten by daytime ('other' 11:40) or evening BLE
        async with self.get_db() as db:
            await db.execute(
                "INSERT INTO health_weight_entries VALUES('2026-12-18', 63.80, '空腹喝水前', 1, 1)"
            )
            await db.commit()

        day1_daytime_clothed = datetime(2026, 12, 18, 11, 40).timestamp()
        day1_evening = datetime(2026, 12, 18, 22, 40).timestamp()

        r1_o = await ble_scale.record_scale_reading(
            64.95,
            measured_at=day1_daytime_clothed,
            cfg=self.cfg,
            db_provider=self.get_db,
            broadcaster=broadcaster,
        )
        self.assertTrue(r1_o["accepted"])
        self.assertEqual(r1_o["period"], "other")
        self.assertEqual(r1_o["entry"]["weight_kg"], 63.80)
        self.assertEqual(r1_o["entry"]["note"], "测 64.95kg (11:40) | 空腹喝水前")
        broadcaster.assert_awaited()

        r1_e = await ble_scale.record_scale_reading(
            65.30,
            measured_at=day1_evening,
            cfg=self.cfg,
            db_provider=self.get_db,
            broadcaster=broadcaster,
        )
        self.assertTrue(r1_e["accepted"])
        self.assertEqual(r1_e["period"], "evening")
        self.assertEqual(r1_e["entry"]["weight_kg"], 63.80)
        self.assertEqual(
            r1_e["entry"]["note"],
            "晚 65.30kg (22:40) · 测 64.95kg (11:40) | 空腹喝水前",
        )
        async with self.get_db() as db:
            cur = await db.execute("SELECT COUNT(*) FROM health_weight_readings WHERE date='2026-12-18'")
            self.assertEqual((await cur.fetchone())[0], 2)

        # Day 2: Fresh auto-managed day — lightest morning (08:35) wins over later morning (10:30),
        # and post-midnight 00:30 on 2026-12-20 is attributed to 2026-12-19 evening without overwriting 64.10
        day2_naked = datetime(2026, 12, 19, 8, 35).timestamp()
        day2_clothed = datetime(2026, 12, 19, 10, 30).timestamp()
        day2_after_midnight = datetime(2026, 12, 20, 0, 30).timestamp()

        r2_m1 = await ble_scale.record_scale_reading(
            64.10,
            measured_at=day2_naked,
            cfg=self.cfg,
            db_provider=self.get_db,
            broadcaster=broadcaster,
        )
        self.assertTrue(r2_m1["accepted"])
        self.assertEqual(r2_m1["period"], "morning")
        self.assertEqual(r2_m1["entry"]["weight_kg"], 64.10)

        r2_m2 = await ble_scale.record_scale_reading(
            64.95,
            measured_at=day2_clothed,
            cfg=self.cfg,
            db_provider=self.get_db,
            broadcaster=broadcaster,
        )
        self.assertTrue(r2_m2["accepted"])
        self.assertEqual(r2_m2["period"], "morning")
        self.assertEqual(r2_m2["entry"]["weight_kg"], 64.10)

        r2_e = await ble_scale.record_scale_reading(
            65.05,
            measured_at=day2_after_midnight,
            cfg=self.cfg,
            db_provider=self.get_db,
            broadcaster=broadcaster,
        )
        self.assertTrue(r2_e["accepted"])
        self.assertEqual(r2_e["period"], "evening")
        self.assertEqual(r2_e["entry"]["date"], "2026-12-19")
        self.assertEqual(r2_e["entry"]["weight_kg"], 64.10)
        self.assertEqual(
            r2_e["entry"]["note"],
            "早 64.10kg (08:35) · 晚 65.05kg (00:30)",
        )

        # Day 3: Evening-only fallback sets daily weight
        day3_eve = datetime(2026, 12, 20, 22, 10).timestamp()
        r3 = await ble_scale.record_scale_reading(
            64.80,
            measured_at=day3_eve,
            cfg=self.cfg,
            db_provider=self.get_db,
            broadcaster=broadcaster,
        )
        self.assertTrue(r3["accepted"])
        self.assertEqual(r3["entry"]["weight_kg"], 64.80)
        self.assertEqual(r3["entry"]["note"], "晚 64.80kg (22:10)")

    async def test_dedup_and_settle_merge(self):
        broadcaster = AsyncMock()
        t0 = datetime(2026, 12, 18, 9, 0).timestamp()

        r1 = await ble_scale.record_scale_reading(
            64.95, measured_at=t0, cfg=self.cfg, db_provider=self.get_db, broadcaster=broadcaster
        )
        self.assertTrue(r1["accepted"])

        # Same weight 30s later -> duplicate_reading
        r2 = await ble_scale.record_scale_reading(
            64.95, measured_at=t0 + 30, cfg=self.cfg, db_provider=self.get_db, broadcaster=broadcaster
        )
        self.assertFalse(r2["accepted"])
        self.assertEqual(r2["reason"], "duplicate_reading")

        # Adjusted reading 60s later -> settles into the same morning reading row
        r3 = await ble_scale.record_scale_reading(
            64.90, measured_at=t0 + 60, cfg=self.cfg, db_provider=self.get_db, broadcaster=broadcaster
        )
        self.assertTrue(r3["accepted"])
        self.assertEqual(r3["entry"]["weight_kg"], 64.90)

        async with self.get_db() as db:
            cur = await db.execute("SELECT COUNT(*) FROM health_weight_readings WHERE date='2026-12-18'")
            self.assertEqual((await cur.fetchone())[0], 1)

    async def test_status_redacts_beaconkey_and_readings_route(self):
        fake_cfg = {
            "enabled": True,
            "device_name": "苏子智能体脂秤A181",
            "mac": "e2:00:00:01:f0:e6",
            "beaconkey": "00112233445566778899aabbccddeeff",
            "min_weight_kg": 50.0,
            "max_weight_kg": 70.0,
        }
        with patch.object(ble_scale.ble_scale_listener, "load_config", return_value=fake_cfg):
            status = await health.get_scale_status()
        self.assertTrue(status["configured"])
        self.assertTrue(status["enabled"])
        self.assertEqual(status["mac"], "E2:00:00:01:F0:E6")
        self.assertNotIn("beaconkey", status)
        self.assertNotIn("00112233445566778899aabbccddeeff", str(status))

        with patch.object(health, "get_db", self.get_db):
            await ble_scale.record_scale_reading(
                64.50,
                measured_at=datetime(2026, 12, 18, 9, 30).timestamp(),
                cfg=self.cfg,
                db_provider=self.get_db,
                broadcaster=AsyncMock(),
            )
            res = await health.list_weight_readings(date="2026-12-18", limit=10)
            self.assertEqual(len(res["items"]), 1)
            self.assertEqual(res["items"][0]["weight_kg"], 64.50)


if __name__ == "__main__":
    unittest.main()
