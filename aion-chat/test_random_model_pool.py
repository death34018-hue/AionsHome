import sqlite3
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

import aiosqlite
import chatroom
import database
from routes import chat as chat_routes
from routes import chatroom as chatroom_routes


class RandomModelPoolCoreTests(unittest.TestCase):
    def setUp(self):
        chatroom._LAST_RANDOM_MODEL_BY_ACTOR.clear()

    def test_disabled_or_empty_pool_returns_none(self):
        models = {
            "Model-A": {"provider": "gemini", "model": "g-a"},
            "Model-B": {"provider": "codex_cli", "model": "c-b"},
        }
        self.assertIsNone(
            chatroom.pick_random_model_from_pool(
                "aion",
                {"aion_random_model_enabled": False, "aion_random_models": ["Model-A"]},
                available_models=models,
            )
        )
        self.assertIsNone(
            chatroom.pick_random_model_from_pool(
                "aion",
                {"aion_random_model_enabled": True, "aion_random_models": []},
                available_models=models,
            )
        )

    def test_filters_unavailable_and_deprecated_models_and_picks_from_valid(self):
        models = {
            "Model-A": {"provider": "gemini", "model": "g-a"},
            "Model-Old": {"provider": "gemini_cli", "model": "legacy"},
            "Model-B": {"provider": "custom_openai", "model": "c-b"},
        }
        cfg = {
            "aion_random_model_enabled": True,
            "aion_random_models": ["Missing", "Model-Old", "Model-A", "Model-A", "Model-B"],
        }
        with patch("chatroom.random.choice", side_effect=lambda seq: seq[-1]) as choice_mock:
            picked = chatroom.pick_random_model_from_pool("aion", cfg, available_models=models)

        self.assertEqual(picked, "Model-B")
        choice_mock.assert_called_once_with(["Model-A", "Model-B"])

    def test_connor_pool_allows_codex_alias(self):
        models = {"Model-A": {"provider": "gemini", "model": "g-a"}}
        cfg = {
            "connor_random_model_enabled": True,
            "connor_random_models": ["Codex"],
        }
        picked = chatroom.pick_random_model_from_pool("connor", cfg, available_models=models)
        self.assertEqual(picked, "Codex")

    def test_avoids_consecutive_repeat_when_pool_has_multiple_models(self):
        models = {
            "Model-A": {"provider": "gemini", "model": "g-a"},
            "Model-B": {"provider": "gemini", "model": "g-b"},
            "Model-C": {"provider": "gemini", "model": "g-c"},
        }
        cfg = {
            "aion_random_model_enabled": True,
            "aion_random_models": ["Model-A", "Model-B", "Model-C"],
            "connor_random_model_enabled": True,
            "connor_random_models": ["Model-A", "Model-B"],
        }
        aion_picks = [
            chatroom.pick_random_model_from_pool("aion", cfg, available_models=models)
            for _ in range(12)
        ]
        connor_picks = [
            chatroom.pick_random_model_from_pool("connor", cfg, available_models=models)
            for _ in range(6)
        ]
        for prev, curr in zip(aion_picks, aion_picks[1:]):
            self.assertNotEqual(prev, curr)
        for prev, curr in zip(connor_picks, connor_picks[1:]):
            self.assertNotEqual(prev, curr)


class RandomModelPoolRouteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        chatroom._LAST_RANDOM_MODEL_BY_ACTOR.clear()
    async def test_group_send_uses_both_random_pools_over_fixed_payload(self):
        captured = {}
        body = chatroom_routes.MsgSend(
            content="hello",
            model="fixed-aion",
            connor_model="fixed-connor",
        )

        async def fake_group_replies(room_id, room, msgs, model_key, connor_model_key, queue, context_limit, **kwargs):
            captured["model_key"] = model_key
            captured["connor_model_key"] = connor_model_key
            captured["aion_from_pool"] = kwargs.get("aion_from_pool")
            captured["connor_from_pool"] = kwargs.get("connor_from_pool")

        models = {
            "Pool-A1": {"provider": "gemini", "model": "ga1"},
            "Pool-C1": {"provider": "codex_cli", "model": "gc1"},
        }
        cfg = {
            "aion_model": "fixed-aion",
            "connor_model": "fixed-connor",
            "aion_random_model_enabled": True,
            "aion_random_models": ["Pool-A1"],
            "connor_random_model_enabled": True,
            "connor_random_models": ["Pool-C1"],
            "reply_order": "random",
        }
        with (
            patch.object(chatroom_routes, "MODELS", models),
            patch.object(chatroom_routes, "load_chatroom_config", return_value=cfg),
            patch.object(chatroom_routes, "_save_msg", new=AsyncMock(return_value={"id": "u1", "duplicate": False})),
            patch.object(chatroom_routes, "_load_room_and_messages", new=AsyncMock(return_value=({"id": "r1", "type": "group", "context_minutes": 30}, []))),
            patch.object(chatroom_routes, "record_chatroom_active", new=AsyncMock()),
            patch.object(chatroom_routes, "_generate_group_replies", new=fake_group_replies),
            patch.object(chatroom_routes.cam, "reset_patrol_timer"),
        ):
            response = await chatroom_routes.send_message("r1", body)
            async for _chunk in response.body_iterator:
                pass

        self.assertEqual(captured["model_key"], "Pool-A1")
        self.assertEqual(captured["connor_model_key"], "Pool-C1")
        self.assertTrue(captured["aion_from_pool"])
        self.assertTrue(captured["connor_from_pool"])

    async def test_connor_1v1_send_uses_connor_random_pool(self):
        captured = {}
        body = chatroom_routes.MsgSend(content="hi connor", connor_model="fixed-connor")

        async def fake_private_reply(*args, connor_model_key, **kwargs):
            captured["connor_model_key"] = connor_model_key
            captured["random_pool"] = kwargs.get("random_pool")

        models = {"Pool-C1": {"provider": "codex_cli", "model": "gc1"}}
        cfg = {
            "connor_model": "fixed-connor",
            "connor_random_model_enabled": True,
            "connor_random_models": ["Pool-C1"],
        }
        with (
            patch.object(chatroom_routes, "MODELS", models),
            patch.object(chatroom_routes, "load_chatroom_config", return_value=cfg),
            patch.object(chatroom_routes, "_save_msg", new=AsyncMock(return_value={"id": "u1", "duplicate": False})),
            patch.object(chatroom_routes, "_load_room_and_messages", new=AsyncMock(return_value=({"id": "r2", "type": "connor_1v1", "context_minutes": 30}, []))),
            patch.object(chatroom_routes, "record_chatroom_active", new=AsyncMock()),
            patch.object(chatroom_routes, "_generate_connor_reply", new=fake_private_reply),
        ):
            response = await chatroom_routes.send_message("r2", body)
            async for _chunk in response.body_iterator:
                pass

        self.assertEqual(captured["connor_model_key"], "Pool-C1")
        self.assertTrue(captured["random_pool"])

    async def test_ai_chat_picks_models_per_round(self):
        aion_calls = []
        connor_calls = []

        async def fake_reply_aion(*args, **kwargs):
            aion_calls.append((args[4], kwargs.get("random_pool")))
            return None

        async def fake_reply_connor(*args, connor_model_key, **kwargs):
            connor_calls.append((connor_model_key, kwargs.get("random_pool")))
            return None

        models = {
            "A1": {"provider": "gemini", "model": "a1"},
            "A2": {"provider": "gemini", "model": "a2"},
            "C1": {"provider": "codex_cli", "model": "c1"},
            "C2": {"provider": "codex_cli", "model": "c2"},
        }
        cfg = {
            "aion_random_model_enabled": True,
            "aion_random_models": ["A1", "A2"],
            "connor_random_model_enabled": True,
            "connor_random_models": ["C1", "C2"],
            "reply_order": "aion",
        }
        seq = iter(["A1", "C1", "A2", "C2"])
        with (
            patch.object(chatroom_routes, "MODELS", models),
            patch.object(chatroom_routes, "load_chatroom_config", return_value=cfg),
            patch.object(chatroom_routes, "_load_room_and_messages", new=AsyncMock(return_value=({"id": "r1", "type": "group", "context_minutes": 30}, [{"content": "hi"}]))),
            patch.object(chatroom_routes, "_reply_aion", new=fake_reply_aion),
            patch.object(chatroom_routes, "_reply_connor", new=fake_reply_connor),
            patch("chatroom.random.choice", side_effect=lambda _pool: next(seq)),
        ):
            response = await chatroom_routes.trigger_ai_chat(
                "r1",
                chatroom_routes.AiChatTrigger(rounds=2),
            )
            async for _chunk in response.body_iterator:
                pass

        self.assertEqual(aion_calls, [("A1", True), ("A2", True)])
        self.assertEqual(connor_calls, [("C1", True), ("C2", True)])

    async def test_digest_keeps_fixed_connor_model_even_when_pool_enabled(self):
        cfg = {
            "connor_model": "Fixed-Connor",
            "connor_random_model_enabled": True,
            "connor_random_models": ["Pool-C1", "Pool-C2"],
        }
        models = {
            "Fixed-Connor": {"provider": "codex_cli", "model": "fc"},
            "Pool-C1": {"provider": "codex_cli", "model": "c1"},
            "Pool-C2": {"provider": "codex_cli", "model": "c2"},
        }
        with (
            patch.object(chatroom_routes, "MODELS", models),
            patch.object(chatroom_routes, "load_chatroom_config", return_value=cfg),
            patch.object(chatroom_routes, "digest_chatroom", new=AsyncMock(return_value={"ok": True})) as digest_mock,
        ):
            await chatroom_routes.trigger_digest("r1")

        digest_mock.assert_awaited_once_with(model_key="Fixed-Connor")

    def test_private_chat_resolver_respects_allow_random_flag(self):
        models = {
            "Fixed-Aion": {"provider": "gemini", "model": "fa"},
            "Pool-A1": {"provider": "gemini", "model": "pa1"},
        }
        cfg = {
            "aion_random_model_enabled": True,
            "aion_random_models": ["Pool-A1"],
        }
        with (
            patch.object(chat_routes, "MODELS", models),
            patch.object(chat_routes, "resolve_model_key", side_effect=lambda k: k),
            patch("chatroom.load_chatroom_config", return_value=cfg),
        ):
            self.assertEqual(
                chat_routes._resolve_private_chat_model("Fixed-Aion", allow_random=True),
                ("Pool-A1", True),
            )
            self.assertEqual(
                chat_routes._resolve_private_chat_model("Fixed-Aion", allow_random=False),
                ("Fixed-Aion", False),
            )

    def test_config_update_normalizes_random_model_pools(self):
        cfg = chatroom_routes._apply_config_update(
            chatroom._normalize_chatroom_config({}),
            chatroom_routes.ConfigUpdate(
                aion_random_model_enabled=True,
                aion_random_models=[" M1 ", "M1", "", "M2"],
                connor_random_model_enabled=False,
                connor_random_models=["Codex", "Codex "],
            ),
        )
        self.assertTrue(cfg["aion_random_model_enabled"])
        self.assertEqual(cfg["aion_random_models"], ["M1", "M2"])
        self.assertFalse(cfg["connor_random_model_enabled"])
        self.assertEqual(cfg["connor_random_models"], ["Codex"])

    def test_debug_payload_exposes_model_key_and_random_flag(self):
        payload = chatroom_routes._chatroom_debug_payload(
            room_id="r1",
            model_key="Pool-A1",
            msg_id="m1",
            digest_result=None,
            random_pool=True,
        )
        self.assertEqual(payload["model"], "Pool-A1")
        self.assertEqual(payload["model_key"], "Pool-A1")
        self.assertTrue(payload["random_pool"])

    async def test_save_msg_and_private_insert_persist_model_key(self):
        async with aiosqlite.connect(":memory:") as db:
            await db.executescript("""
                CREATE TABLE chatroom_rooms (id TEXT PRIMARY KEY, type TEXT, updated_at REAL);
                CREATE TABLE chatroom_messages (
                    id TEXT PRIMARY KEY, room_id TEXT, sender TEXT, content TEXT,
                    attachments TEXT, reasoning_content TEXT, model_key TEXT DEFAULT '', created_at REAL
                );
                CREATE TABLE messages (
                    id TEXT PRIMARY KEY, conv_id TEXT, role TEXT, content TEXT,
                    created_at REAL, attachments TEXT, reasoning_content TEXT, model_key TEXT DEFAULT ''
                );
                INSERT INTO chatroom_rooms VALUES ('r1', 'group', 0);
            """)

            @asynccontextmanager
            async def fake_db():
                yield db

            with (
                patch.object(chatroom_routes, "get_db", fake_db),
                patch.object(chatroom_routes, "broadcast_synced", new=AsyncMock()),
                patch.object(chatroom_routes, "connor_1v1_on_message"),
                patch.object(chatroom_routes, "_with_link_previews", new=AsyncMock(side_effect=lambda _t, a, **_kw: a)),
                patch.object(chatroom_routes, "with_band_vibration_attachment", new=AsyncMock(side_effect=lambda _id, a: a)),
            ):
                saved = await chatroom_routes._save_msg(
                    "r1", "aion", "你好", msg_id="m_cr_1", auto_tts=False, model_key="Pool-A1"
                )
            self.assertEqual(saved["model_key"], "Pool-A1")
            cur = await db.execute("SELECT model_key FROM chatroom_messages WHERE id='m_cr_1'")
            self.assertEqual((await cur.fetchone())[0], "Pool-A1")

            await chat_routes._insert_private_assistant_message(
                db,
                msg_id="m_priv_1",
                conv_id="c1",
                content="hi",
                created_at=1.0,
                attachments_json="",
                reasoning_content="",
                model_key="Pool-A2",
            )
            cur2 = await db.execute("SELECT model_key FROM messages WHERE id='m_priv_1'")
            self.assertEqual((await cur2.fetchone())[0], "Pool-A2")


class PlanARandomPoolAndBadgeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        chatroom._LAST_RANDOM_MODEL_BY_ACTOR.clear()

    def test_require_vision_filters_non_vision_models(self):
        models = {
            "Text-Only": {"provider": "gemini", "model": "t1", "vision": False},
            "Vision-Model": {"provider": "gemini", "model": "v1", "vision": True},
        }
        cfg = {
            "aion_random_model_enabled": True,
            "aion_random_models": ["Text-Only", "Vision-Model"],
            "connor_random_model_enabled": True,
            "connor_random_models": ["Text-Only", "Codex"],
        }
        self.assertEqual(
            chatroom.pick_random_model_from_pool("aion", cfg, available_models=models, require_vision=True),
            "Vision-Model",
        )
        self.assertEqual(
            chatroom.pick_random_model_from_pool("connor", cfg, available_models=models, require_vision=True),
            "Codex",
        )

    async def test_doudizhu_uses_aion_model_and_random_pool(self):
        from routes import doudizhu

        models = {
            "Fixed-Aion": {"provider": "gemini", "model": "fa", "vision": True},
            "Pool-A1": {"provider": "gemini", "model": "pa1", "vision": True},
            "Pool-C1": {"provider": "codex_cli", "model": "pc1", "vision": True},
        }
        cfg = {
            "aion_model": "Fixed-Aion",
            "connor_model": "Codex",
            "aion_random_model_enabled": True,
            "aion_random_models": ["Pool-A1"],
            "connor_random_model_enabled": True,
            "connor_random_models": ["Pool-C1"],
        }
        seen = []
        saved_states = []

        async def fake_stream_ai(messages, model_key, *args, **kwargs):
            seen.append(model_key)
            yield "ok"

        with (
            patch.object(doudizhu, "load_chatroom_config", return_value=cfg),
            patch.object(doudizhu, "_save_state", side_effect=lambda s: saved_states.append(dict(s))),
            patch.object(doudizhu, "_load_state", return_value=None),
            patch.object(chatroom, "MODELS", models),
            patch.object(chatroom, "load_chatroom_config", return_value=cfg),
            patch.object(chatroom_routes, "MODELS", models),
            patch.object(chatroom_routes, "load_chatroom_config", return_value=cfg),
            patch("config.MODELS", models),
            patch.object(doudizhu, "stream_ai", side_effect=fake_stream_ai),
            patch("config.resolve_model_key", side_effect=lambda k: k),
        ):
            await doudizhu.new_game(doudizhu.NewGameBody())
            self.assertEqual(saved_states[-1]["model"], "Fixed-Aion")
            await doudizhu.get_state()
            self.assertEqual(saved_states[-1]["model"], "Fixed-Aion")

            out_aion = await doudizhu._collect_ai_text([{"role": "user", "content": "hi"}], "aion", "Fixed-Aion")
            out_connor = await doudizhu._collect_ai_text([{"role": "user", "content": "hi"}], "connor", "Fixed-Aion")

        self.assertEqual(out_aion, "ok")
        self.assertEqual(out_connor, "ok")
        self.assertEqual(seen, ["Pool-A1", "Pool-C1"])

    async def test_autonomy_uses_random_pool_and_persists_model_key(self):
        import autonomy

        models = {
            "Pool-A1": {"provider": "gemini", "model": "pa1", "vision": True},
            "Pool-C1": {"provider": "codex_cli", "model": "pc1", "vision": True},
        }
        cfg = {
            "aion_model": "Fixed-Aion",
            "connor_model": "Codex",
            "aion_random_model_enabled": True,
            "aion_random_models": ["Pool-A1"],
            "connor_random_model_enabled": True,
            "connor_random_models": ["Pool-C1"],
        }
        called = []
        broadcasts = []

        async def fake_stream_ai(messages, model_key, *args, **kwargs):
            called.append(("aion", model_key))
            yield "自主消息"

        async def fake_stream_connor(messages, model_key=None, *args, **kwargs):
            called.append(("connor", model_key))
            yield "Connor消息"

        async def fake_broadcast(payload, **kwargs):
            broadcasts.append(payload)

        async with aiosqlite.connect(":memory:") as db:
            await db.executescript("""
                CREATE TABLE conversations (id TEXT PRIMARY KEY, title TEXT, model TEXT, created_at REAL, updated_at REAL);
                CREATE TABLE messages (
                    id TEXT PRIMARY KEY, conv_id TEXT, role TEXT, content TEXT,
                    created_at REAL, attachments TEXT, reasoning_content TEXT, model_key TEXT DEFAULT ''
                );
                INSERT INTO conversations VALUES ('c1', '主对话', 'Fixed-Aion', 1, 1);
            """)

            @asynccontextmanager
            async def fake_db():
                yield db

            with (
                patch.object(autonomy, "get_db", fake_db),
                patch.object(autonomy, "_latest_conversation", new=AsyncMock(return_value=("c1", "Fixed-Aion"))),
                patch.object(autonomy, "_with_link_previews", new=AsyncMock(side_effect=lambda _t, a: a)),
                patch("routes.files.export_conversation", new=AsyncMock()),
                patch.object(autonomy.manager, "get_aion_last_active", return_value="private"),
                patch.object(autonomy.manager, "any_tts_enabled", return_value=False),
                patch.object(autonomy.manager, "broadcast", new=fake_broadcast),
                patch.object(chatroom, "MODELS", models),
                patch.object(chatroom, "load_chatroom_config", return_value=cfg),
                patch.object(chatroom, "resolve_model_key", side_effect=lambda k: k),
                patch.object(chatroom_routes, "MODELS", models),
                patch.object(chatroom_routes, "load_chatroom_config", return_value=cfg),
                patch.object(autonomy, "stream_ai", side_effect=fake_stream_ai),
                patch.object(chatroom_routes, "_stream_connor_model", side_effect=fake_stream_connor),
            ):
                reply = await autonomy._call_actor("aion", [{"role": "user", "content": "hi"}])
                saved = await autonomy._save_private_message("aion", reply, force_private=True, auto_tts=False)
                connor_reply = await autonomy._call_actor("connor", [{"role": "user", "content": "hi"}])

            self.assertEqual(reply, "自主消息")
            self.assertEqual(connor_reply, "Connor消息")
            self.assertEqual(called, [("aion", "Pool-A1"), ("connor", "Pool-C1")])
            self.assertEqual(saved["model_key"], "Pool-A1")
            cur = await db.execute("SELECT model_key FROM messages WHERE id=?", (saved["id"],))
            self.assertEqual((await cur.fetchone())[0], "Pool-A1")
            msg_events = [b["data"] for b in broadcasts if b.get("type") == "msg_created"]
            self.assertEqual(msg_events[-1]["model_key"], "Pool-A1")

    async def test_schedule_save_methods_persist_and_broadcast_model_key(self):
        import schedule

        mgr = schedule.ScheduleManager()
        broadcasts = []

        async def fake_broadcast(payload, **kwargs):
            broadcasts.append(payload)

        async with aiosqlite.connect(":memory:") as db:
            await db.executescript("""
                CREATE TABLE conversations (id TEXT PRIMARY KEY, updated_at REAL);
                CREATE TABLE messages (
                    id TEXT PRIMARY KEY, conv_id TEXT, role TEXT, content TEXT,
                    created_at REAL, attachments TEXT, reasoning_content TEXT, model_key TEXT DEFAULT ''
                );
                CREATE TABLE chatroom_rooms (id TEXT PRIMARY KEY, updated_at REAL);
                CREATE TABLE chatroom_messages (
                    id TEXT PRIMARY KEY, room_id TEXT, sender TEXT, content TEXT,
                    created_at REAL, attachments TEXT, reasoning_content TEXT, model_key TEXT DEFAULT ''
                );
                INSERT INTO conversations VALUES ('c1', 0);
                INSERT INTO chatroom_rooms VALUES ('r1', 0);
            """)

            @asynccontextmanager
            async def fake_db():
                yield db

            with (
                patch.object(schedule, "get_db", fake_db),
                patch.object(schedule, "with_band_vibration_attachment", new=AsyncMock(side_effect=lambda _id, a: a)),
                patch("routes.files.export_conversation", new=AsyncMock()),
                patch.object(schedule.manager, "broadcast", new=fake_broadcast),
            ):
                await mgr._save_to_private("c1", "", "闹铃正文", "m_p1", "[]", [], "思考", model_key="Pool-A1")
                await mgr._save_to_chatroom("r1", "connor", "", "群聊正文", "m_c1", "[]", [], "", model_key="Pool-C1")

            p_row = await (await db.execute("SELECT model_key FROM messages WHERE id='m_p1'")).fetchone()
            c_row = await (await db.execute("SELECT model_key FROM chatroom_messages WHERE id='m_c1'")).fetchone()
            self.assertEqual(p_row[0], "Pool-A1")
            self.assertEqual(c_row[0], "Pool-C1")
            self.assertEqual([b["data"]["model_key"] for b in broadcasts], ["Pool-A1", "Pool-C1"])

    async def test_other_plan_a_modules_use_random_pool(self):
        import doodle_board_ai
        import kitchen_chat
        import peer_dm
        from routes import book as book_routes
        from routes import moments as moments_routes

        models = {
            "Pool-A1": {"provider": "gemini", "model": "pa1", "vision": True},
            "Pool-C1": {"provider": "codex_cli", "model": "pc1", "vision": True},
        }
        cfg = {
            "aion_model": "Fixed-Aion",
            "connor_model": "Codex",
            "aion_random_model_enabled": True,
            "aion_random_models": ["Pool-A1"],
            "connor_random_model_enabled": True,
            "connor_random_models": ["Pool-C1"],
        }
        seen = []

        async def fake_stream_ai(messages, model_key, *args, **kwargs):
            seen.append(model_key)
            yield '{"message":"好","end":true}'

        async def fake_stream_connor(messages, model_key=None, *args, **kwargs):
            seen.append(model_key)
            yield '{"message":"行","end":true}'

        with (
            patch.object(chatroom, "MODELS", models),
            patch.object(chatroom, "load_chatroom_config", return_value=cfg),
            patch.object(chatroom, "resolve_model_key", side_effect=lambda k: k),
            patch.object(chatroom_routes, "MODELS", models),
            patch.object(chatroom_routes, "load_chatroom_config", return_value=cfg),
            patch.object(chatroom_routes, "_stream_connor_model", side_effect=fake_stream_connor),
            patch("autonomy._actor_context", new=AsyncMock(return_value=[])),
            patch("context_builder.fetch_merged_timeline", new=AsyncMock(return_value=[])),
            patch("chatroom.recall_main_chat_memories", new=AsyncMock(return_value=[])),
            patch("chatroom.recall_chatroom_memories", new=AsyncMock(return_value=[])),
            patch("ai_providers.stream_ai", side_effect=fake_stream_ai),
            patch.object(book_routes, "stream_ai", side_effect=fake_stream_ai),
            patch.object(book_routes, "load_chatroom_config", return_value=cfg),
            patch.object(moments_routes, "stream_ai", side_effect=fake_stream_ai),
            patch.object(moments_routes, "load_chatroom_config", return_value=cfg),
        ):
            await peer_dm._next_reply("aion", [("p0", "connor", "hi")])
            await peer_dm._next_reply("connor", [("p0", "aion", "hi")])
            await doodle_board_ai._default_call_actor("aion", [{"role": "user", "content": "draw"}])
            await doodle_board_ai._default_call_actor("connor", [{"role": "user", "content": "draw"}])
            await book_routes._run_aion_annotation([{"role": "user", "content": "note"}], "Fixed-Aion")
            await book_routes._run_connor_annotation([{"role": "user", "content": "note"}])

        self.assertEqual(seen, ["Pool-A1", "Pool-C1", "Pool-A1", "Pool-C1", "Pool-A1", "Pool-C1"])

    def test_migrates_legacy_agy_acp_keys_in_pool_and_config(self):
        models = {"ACP · 4Neon(Low)": {"provider": "antigravity_acp", "model": "gemini-4-neon-low", "vision": True}}
        valid = chatroom.filter_valid_random_models(
            "aion",
            ["AGY · Gemini 4 Neon (Low)", "AGY ACP · Gemini 4 Neon (Low)", "ACP · Gemini 4 Neon (Low)"],
            available_models=models,
        )
        self.assertEqual(valid, ["ACP · 4Neon(Low)"])

        with patch.dict(chatroom.MODELS, models, clear=True):
            normalized = chatroom._normalize_chatroom_config({
                "aion_model": "ACP · Gemini 4 Neon (Low)",
                "connor_model": "AGY ACP · Gemini 4 Neon (Low)",
                "aion_random_models": ["AGY · Gemini 4 Neon (Low)", "ACP · Gemini 4 Neon (Low)"],
            })
        self.assertEqual(normalized["aion_model"], "ACP · 4Neon(Low)")
        self.assertEqual(normalized["connor_model"], "ACP · 4Neon(Low)")
        self.assertEqual(normalized["aion_random_models"], ["ACP · 4Neon(Low)"])


if __name__ == "__main__":
    unittest.main()
