"""Integration & unit tests for Phase 1-3 long-term memory optimization (temp DB only)."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import aiosqlite
from fastapi import FastAPI
from fastapi.testclient import TestClient

import long_term_memory_curation as curation
import memory
import memory_compression
from routes import memory_library as library


def _vec(values: list[float]) -> bytes:
    return memory._pack_embedding(values)


class RecallVectorizationTests(unittest.TestCase):
    def test_batch_cosine_similarities_matches_scalar_and_handles_bad_blobs(self):
        query = [1.0, 0.5, 0.0, 0.0]
        good = [0.8, 0.6, 0.0, 0.0]
        ortho = [0.0, 0.0, 1.0, 0.0]
        blobs = [_vec(good), _vec(ortho), None, b"short", _vec([0.0, 0.0, 0.0, 0.0])]
        got = memory.batch_cosine_similarities(query, blobs)
        self.assertAlmostEqual(got[0], memory.cosine_similarity(query, good), places=5)
        self.assertAlmostEqual(got[1], 0.0, places=5)
        self.assertEqual(got[2:], [0.0, 0.0, 0.0])

    def test_select_diverse_memories_dedups_near_identical_and_respects_min_results(self):
        v_a = _vec([1.0, 0.0, 0.0, 0.0])
        v_a_dup = _vec([0.99, 0.14, 0.0, 0.0])  # cos ~ 0.99
        v_b = _vec([0.0, 1.0, 0.0, 0.0])
        scored = [
            {"id": "a_new", "score": 0.90, "_emb_blob": v_a},
            {"id": "a_old", "score": 0.88, "_emb_blob": v_a_dup},
            {"id": "b", "score": 0.70, "_emb_blob": v_b},
        ]
        picked = memory.select_diverse_memories(scored, threshold=0.50, top_k=2, dedup_sim=0.90)
        self.assertEqual([m["id"] for m in picked], ["a_new", "b"])

        # When min_results exceeds unique items, fallback fills remaining IDs.
        picked_min = memory.select_diverse_memories(
            scored[:2], threshold=0.50, top_k=2, min_results=2, dedup_sim=0.90
        )
        self.assertEqual([m["id"] for m in picked_min], ["a_new", "a_old"])

    def test_recency_bonus_prefers_newer_identical_memory(self):
        now = time.time()
        self.assertGreater(
            memory._recency_bonus(now - 2 * 86400, now),
            memory._recency_bonus(now - 180 * 86400, now),
        )
        self.assertEqual(memory._recency_bonus(None, now), 0.0)


class MemoryLibraryArchiveAndBatchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "mem.db"
        self.connect = lambda: aiosqlite.connect(self.path)
        self.patches = [
            patch.object(m, "get_db", self.connect)
            for m in (library, memory_compression, curation)
        ] + [
            patch.object(library, "get_embedding", AsyncMock(return_value=[0.1, 0.2, 0.3, 0.4])),
            patch.object(library, "_names", return_value=("用户", "主AI", "第二AI")),
            patch.object(library, "_broadcast", AsyncMock()),
        ]
        for p in self.patches:
            p.start()
        async with self.connect() as db:
            for table in ("memories", "chatroom_memories"):
                await db.execute(f"""CREATE TABLE {table} (
                    id TEXT PRIMARY KEY, content TEXT, type TEXT DEFAULT 'important', scope TEXT DEFAULT 'connor',
                    room_id TEXT DEFAULT 'connor_unified', source_conv TEXT, created_at REAL DEFAULT 100,
                    source_start_ts REAL, source_end_ts REAL, source_msg_id TEXT, keywords TEXT DEFAULT '',
                    importance REAL DEFAULT .8, embedding BLOB, unresolved INTEGER DEFAULT 0,
                    memory_kind TEXT DEFAULT 'long_term', evidence_summary TEXT DEFAULT '',
                    evidence_detail_level TEXT DEFAULT 'summary', archive_state TEXT DEFAULT 'active',
                    archived_at REAL, compression_stage INTEGER DEFAULT 0, period_kind TEXT DEFAULT '',
                    compression_batch_id TEXT DEFAULT '', source_memory_ids TEXT)""")
            await db.execute("CREATE TABLE memory_compression_batch_inputs (batch_id TEXT, store TEXT, memory_id TEXT)")
            await db.executemany(
                "INSERT INTO memories (id,content,type,period_kind,archive_state,embedding) VALUES (?,?,?,?,?,?)",
                [
                    ("lt_active", "旧规则", "important", "fact", "active", _vec([1.0, 0.0, 0.0, 0.0])),
                    ("lt_cold_with_emb", "已归档长期", "important", "fact", "cold", _vec([0.0, 1.0, 0.0, 0.0])),
                    ("lt_cold_no_emb", "无向量归档", "important", "", "cold", None),
                ],
            )
            await db.commit()
        app = FastAPI()
        app.include_router(library.router)
        self.client = TestClient(app)

    async def asyncTearDown(self):
        self.client.close()
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    async def test_archived_view_and_restore_preserve_or_rebuild_embedding(self):
        resp = self.client.get("/api/memory-library/main?view=archived")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual({m["id"] for m in resp.json()["items"]}, {"lt_cold_with_emb", "lt_cold_no_emb"})

        # Restoring row with existing embedding must not call get_embedding.
        r1 = self.client.post("/api/memory-library/main/lt_cold_with_emb/restore")
        self.assertEqual(r1.status_code, 200)
        self.assertTrue(r1.json()["embedding_ready"])
        library.get_embedding.assert_not_awaited()

        # Restoring row without embedding rebuilds it.
        r2 = self.client.post("/api/memory-library/main/lt_cold_no_emb/restore")
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.json()["embedding_ready"])
        library.get_embedding.assert_awaited_once()
        self.assertEqual(self.client.get("/api/memory-library/main?view=archived").json()["total"], 0)

    async def test_batch_archive_downgrade_and_restore(self):
        r_arch = self.client.post("/api/memory-library/main/batch", json={"ids": ["lt_active"], "action": "archive"})
        self.assertEqual(r_arch.json(), {"ok": True, "affected": 1})
        async with self.connect() as db:
            row = await (await db.execute("SELECT archive_state, embedding FROM memories WHERE id='lt_active'")).fetchone()
        self.assertEqual(row[0], "cold")
        self.assertIsNotNone(row[1])  # Embedding preserved for instant restore.

        r_rest = self.client.post("/api/memory-library/main/batch", json={"ids": ["lt_active"], "action": "restore"})
        self.assertEqual(r_rest.json(), {"ok": True, "affected": 1})

        r_down = self.client.post("/api/memory-library/main/batch", json={"ids": ["lt_active"], "action": "downgrade_daily"})
        self.assertEqual(r_down.json(), {"ok": True, "affected": 1})
        async with self.connect() as db:
            row2 = await (await db.execute("SELECT type, period_kind FROM memories WHERE id='lt_active'")).fetchone()
        self.assertEqual(row2, ("daily", ""))


class LongTermCurationEngineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "curation.db"
        self.connect = lambda: aiosqlite.connect(self.path)
        self.now = time.time()
        async with self.connect() as db:
            await curation.ensure_long_term_curation_tables(db)
            await db.execute("""CREATE TABLE memories (
                id TEXT PRIMARY KEY, content TEXT, type TEXT DEFAULT 'important',
                created_at REAL, source_conv TEXT, embedding BLOB, keywords TEXT DEFAULT '',
                importance REAL DEFAULT 0.8, source_start_ts REAL, source_end_ts REAL,
                unresolved INTEGER DEFAULT 0, source_msg_id TEXT DEFAULT '[]',
                compression_stage INTEGER DEFAULT 0, evidence_summary TEXT DEFAULT '',
                evidence_detail_level TEXT DEFAULT 'summary', archive_state TEXT DEFAULT 'active',
                archived_at REAL, period_kind TEXT DEFAULT 'fact',
                compression_batch_id TEXT DEFAULT '', source_memory_ids TEXT)""")
            await db.execute("""CREATE TABLE chatroom_memories (
                id TEXT PRIMARY KEY, room_id TEXT DEFAULT 'connor_unified', scope TEXT DEFAULT 'connor',
                content TEXT, keywords TEXT DEFAULT '', importance REAL DEFAULT 0.8,
                embedding BLOB, source_start_ts REAL, source_end_ts REAL, created_at REAL,
                unresolved INTEGER DEFAULT 0, source_msg_id TEXT DEFAULT '[]',
                memory_kind TEXT DEFAULT 'long_term', compression_stage INTEGER DEFAULT 0,
                evidence_summary TEXT DEFAULT '', evidence_detail_level TEXT DEFAULT 'summary',
                archive_state TEXT DEFAULT 'active', archived_at REAL, period_kind TEXT DEFAULT 'fact',
                compression_batch_id TEXT DEFAULT '', source_memory_ids TEXT)""")
            await db.execute("""CREATE TABLE sync_events (
                seq INTEGER PRIMARY KEY AUTOINCREMENT, event_type TEXT, entity_type TEXT,
                entity_id TEXT, payload TEXT, created_at REAL)""")
            old_ts = self.now - 120 * 86400
            await db.executemany(
                "INSERT INTO memories (id,content,type,created_at,source_start_ts,source_end_ts,embedding,unresolved,period_kind) VALUES (?,?,?,?,?,?,?,?,?)",
                [
                    ("dup_1", "Riley对虾过敏，禁喂虾。", "important", self.now - 10 * 86400, self.now - 10 * 86400, self.now - 10 * 86400, _vec([1.0, 0.0, 0.0, 0.0]), 0, "fact"),
                    ("dup_2", "Riley对甲壳和虾蛋白过敏，严禁喂虾。", "important", self.now - 5 * 86400, self.now - 5 * 86400, self.now - 5 * 86400, _vec([0.98, 0.19, 0.0, 0.0]), 0, "fact"),
                    ("stale_1", "2026-08-01 晨重 65.2kg。", "important", old_ts, old_ts, old_ts, _vec([0.0, 0.0, 1.0, 0.0]), 0, "fact"),
                    ("unres_1", "未完成约定", "important", old_ts, old_ts, old_ts, _vec([0.0, 0.0, 0.0, 1.0]), 1, ""),
                ],
            )
            await db.commit()
        self.model_patch = patch.dict(curation.MODELS, {"test-model": {"provider": "test"}})
        self.model_patch.start()
        self.actor_patch = patch.object(curation, "_compression_actor_context", return_value={"name": "Aion", "user_name": "Ithil"})
        self.actor_patch.start()
        self.emb_patch = patch.object(curation, "get_embedding", AsyncMock(return_value=[0.99, 0.1, 0.0, 0.0]))
        self.emb_patch.start()

    async def asyncTearDown(self):
        self.emb_patch.stop()
        self.actor_patch.stop()
        self.model_patch.stop()
        self.tmp.cleanup()

    async def test_reconcile_skips_llm_when_distant_and_handles_upsert_decisions(self):
        call = AsyncMock(return_value='{"action":"skip","reason":"完全重复"}')
        with patch.object(curation, "_call_compression_model", call):
            far = await curation.reconcile_durable_fact_before_insert(
                "main", {"content": "无关新事实"}, [0.0, 1.0, 0.0, 0.0],
                model_key="test-model", get_db_fn=self.connect,
            )
            self.assertEqual(far["action"], "keep_both")
            call.assert_not_awaited()

            near = await curation.reconcile_durable_fact_before_insert(
                "main", {"content": "Riley对虾过敏"}, [1.0, 0.0, 0.0, 0.0],
                model_key="test-model", get_db_fn=self.connect,
            )
            self.assertEqual(near["action"], "skip")
            call.assert_awaited_once()

        # Model failure fails safe to keep_both.
        with patch.object(curation, "_call_compression_model", AsyncMock(side_effect=RuntimeError("boom"))):
            safe = await curation.reconcile_durable_fact_before_insert(
                "main", {"content": "Riley对虾过敏"}, [1.0, 0.0, 0.0, 0.0],
                model_key="test-model", get_db_fn=self.connect,
            )
            self.assertEqual(safe["action"], "keep_both")

    async def test_post_save_reconcile_never_archives_new_row_and_preserves_old_embedding(self):
        async with self.connect() as db:
            await db.execute(
                "INSERT INTO memories (id,content,type,created_at,source_start_ts,source_end_ts,embedding,unresolved,period_kind) "
                "VALUES ('new_rule','最新规则：16+8改为12:00-20:00','important',?,?,?, ?,0,'')",
                (self.now, self.now, self.now, _vec([0.99, 0.1, 0.0, 0.0])),
            )
            await db.commit()
        model_resp = json.dumps({"action": "supersede", "archive_refs": ["E1", "E2"], "reason": "新规则覆盖"})
        with patch.object(curation, "_call_compression_model", AsyncMock(return_value=model_resp)), \
             patch.object(curation, "_schedule_ws_event"):
            res = await curation.reconcile_saved_long_term_memory(
                "main", "new_rule", model_key="test-model", get_db_fn=self.connect,
            )
        self.assertTrue(res["ok"])
        self.assertEqual(res["action"], "supersede")
        async with self.connect() as db:
            new_state = (await (await db.execute("SELECT archive_state FROM memories WHERE id='new_rule'")).fetchone())[0]
            old_row = await (await db.execute("SELECT archive_state, embedding FROM memories WHERE id='dup_1'")).fetchone()
            act_cnt = (await (await db.execute("SELECT COUNT(*) FROM long_term_curation_actions")).fetchone())[0]
        self.assertEqual(new_state, "active")
        self.assertEqual(old_row[0], "cold")
        self.assertIsNotNone(old_row[1])
        self.assertEqual(act_cnt, 1)

    async def test_groups_plan_dry_run_and_apply_with_exclusion(self):
        built = await curation.build_long_term_curation_groups("main", now_ts=self.now, get_db_fn=self.connect)
        self.assertEqual(built["cluster_count"], 1)
        self.assertEqual(built["stale_count"], 1)
        self.assertEqual(built["active_long_term_count"], 3)  # unres_1 excluded

        responses = [
            json.dumps({
                "actions": [{
                    "action": "merge",
                    "source_refs": ["L1", "L2"],
                    "merged_content": "Riley对虾及甲壳蛋白严重过敏，严禁喂食。",
                    "keywords": ["Riley", "过敏"],
                    "reason": "同义合并",
                }],
                "reflection": "把两条过敏提示合并成一条更清楚。",
            }),
            json.dumps({
                "actions": [{
                    "action": "downgrade_daily",
                    "target_refs": ["L1"],
                    "reason": "单日称重记录",
                }],
            }),
        ]
        with patch.object(curation, "_call_compression_model", AsyncMock(side_effect=responses)), \
             patch.object(curation, "_schedule_ws_event"):
            plan = await curation.generate_curation_plan("main", "test-model", now_ts=self.now, get_db_fn=self.connect)
            self.assertTrue(plan["ok"])
            self.assertEqual(plan["action_count"], 2)
            # Dry run leaves DB untouched.
            async with self.connect() as db:
                act_cnt = (await (await db.execute("SELECT COUNT(*) FROM memories WHERE archive_state='active'")).fetchone())[0]
            self.assertEqual(act_cnt, 4)

            # Exclude the downgrade action and apply only the merge.
            excluded_id = [a["id"] for a in plan["actions"] if a["action"] == "downgrade_daily"]
            applied = await curation.apply_curation_run(
                plan["run_id"], excluded_action_ids=excluded_id, get_db_fn=self.connect,
            )
            self.assertTrue(applied["ok"])
            self.assertEqual((applied["merged_count"], applied["archived_count"], applied["downgraded_count"]), (1, 2, 0))
            async with self.connect() as db:
                stale_type = (await (await db.execute("SELECT type FROM memories WHERE id='stale_1'")).fetchone())[0]
                dup_state = await (await db.execute("SELECT archive_state, embedding FROM memories WHERE id='dup_1'")).fetchone()
            self.assertEqual(stale_type, "important")
            self.assertEqual(dup_state[0], "cold")
            self.assertIsNotNone(dup_state[1])

    async def test_scheduler_seeds_on_first_boot_and_runs_after_interval(self):
        run_mock = AsyncMock(return_value={"ok": True})
        with patch.object(curation, "run_long_term_curation", run_mock), \
             patch("memory_compression_scheduler._compression_model_for_target", AsyncMock(return_value="test-model")):
            r1 = await curation.run_due_long_term_curation(now_ts=self.now, get_db_fn=self.connect)
            self.assertEqual(r1["main"]["action"], "seeded")
            self.assertEqual(r1["chatroom"]["action"], "seeded")
            run_mock.assert_not_awaited()

            # 1 day later: still skipped.
            await curation.run_due_long_term_curation(now_ts=self.now + 86400, get_db_fn=self.connect)
            run_mock.assert_not_awaited()

            # 15 days later: runs both stores.
            await curation.run_due_long_term_curation(now_ts=self.now + 15 * 86400, get_db_fn=self.connect)
            self.assertEqual(run_mock.await_count, 2)

    async def test_reconcile_durable_facts_batch_uses_single_llm_call_for_multiple_hits(self):
        facts = [
            ({"content": "Riley对虾过敏"}, [1.0, 0.0, 0.0, 0.0]),      # hits dup_1/dup_2
            ({"content": "完全无关的新事实"}, [0.0, 1.0, 0.0, 0.0]),   # distant
            ({"content": "最新晨重 63kg"}, [0.0, 0.0, 1.0, 0.0]),      # hits stale_1
        ]
        model_resp = json.dumps({
            "decisions": [
                {"fact_ref": "F1", "action": "skip", "reason": "重复过敏事实"},
                {"fact_ref": "F2", "action": "supersede", "archive_refs": ["F2_E1"], "reason": "更新晨重"},
            ]
        })
        call = AsyncMock(return_value=model_resp)
        with patch.object(curation, "_call_compression_model", call):
            res = await curation.reconcile_durable_facts_batch(
                "main", facts, model_key="test-model", get_db_fn=self.connect,
            )
        call.assert_awaited_once()
        self.assertEqual([r["action"] for r in res], ["skip", "keep_both", "supersede"])
        self.assertEqual(res[2]["archive_ids"], ["stale_1"])

        # Exception fails safe to keep_both for every fact.
        with patch.object(curation, "_call_compression_model", AsyncMock(side_effect=RuntimeError("boom"))):
            res_err = await curation.reconcile_durable_facts_batch(
                "main", facts, model_key="test-model", get_db_fn=self.connect,
            )
        self.assertEqual([r["action"] for r in res_err], ["keep_both", "keep_both", "keep_both"])

    async def test_default_max_groups_is_six_while_preview_exposes_all_clusters(self):
        # Replace seeded rows with 8 distinct orthogonal clusters (16 rows).
        async with self.connect() as db:
            await db.execute("DELETE FROM memories")
            rows = []
            for i in range(8):
                v = [0.0] * 8
                v[i] = 1.0
                rows.append((f"c{i}_a", f"cluster {i} a", "important", self.now, self.now, self.now, _vec(v), 0, "fact"))
                rows.append((f"c{i}_b", f"cluster {i} b", "important", self.now, self.now, self.now, _vec(v), 0, "fact"))
            await db.executemany(
                "INSERT INTO memories (id,content,type,created_at,source_start_ts,source_end_ts,embedding,unresolved,period_kind) VALUES (?,?,?,?,?,?,?,?,?)",
                rows,
            )
            await db.commit()
        preview = await curation.curation_preview("main", now_ts=self.now, get_db_fn=self.connect)
        self.assertEqual(preview["cluster_count"], 8)
        self.assertEqual(preview["group_count"], 6)
        self.assertEqual(preview["estimated_calls"], 6)
        self.assertEqual(preview["max_groups"], 6)
        self.assertEqual(len(preview["clusters"]), 8)

    async def test_complete_linkage_prevents_chaining_unrelated_memories(self):
        async with self.connect() as db:
            await db.execute("DELETE FROM memories")
            rows = [
                ("chain_a", "topic A", "important", self.now, self.now, self.now, _vec([1.0, 0.0, 0.0, 0.0]), 0, "fact"),
                ("chain_b", "bridge B", "important", self.now, self.now, self.now, _vec([0.87, 0.493, 0.0, 0.0]), 0, "fact"),
                ("chain_c", "topic C", "important", self.now, self.now, self.now, _vec([0.55, 0.835, 0.0, 0.0]), 0, "fact"),
            ]
            await db.executemany(
                "INSERT INTO memories (id,content,type,created_at,source_start_ts,source_end_ts,embedding,unresolved,period_kind) VALUES (?,?,?,?,?,?,?,?,?)",
                rows,
            )
            await db.commit()
        preview = await curation.curation_preview("main", now_ts=self.now, get_db_fn=self.connect)
        self.assertEqual(preview["cluster_count"], 1)
        items = preview["clusters"][0]["items"]
        self.assertEqual(len(items), 2)
        self.assertEqual({it["id"] for it in items}, {"chain_b", "chain_c"})
        self.assertGreaterEqual(preview["clusters"][0]["min_sim"], 0.85)
