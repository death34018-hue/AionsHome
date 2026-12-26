import json
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

import aiosqlite


class AutonomyCardsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "chat.sqlite3"
        async with self.db() as db:
            await db.executescript("""
                CREATE TABLE conversations(id TEXT PRIMARY KEY, updated_at REAL);
                CREATE TABLE chatroom_rooms(id TEXT PRIMARY KEY, type TEXT, updated_at REAL);
                CREATE TABLE messages(id TEXT PRIMARY KEY, conv_id TEXT, role TEXT, content TEXT, created_at REAL, attachments TEXT);
                CREATE TABLE chatroom_messages(id TEXT PRIMARY KEY, room_id TEXT, sender TEXT, content TEXT, created_at REAL, attachments TEXT);
                CREATE TABLE sync_events(seq INTEGER PRIMARY KEY, event_type TEXT, entity_type TEXT, entity_id TEXT, payload TEXT, created_at REAL);
                INSERT INTO conversations VALUES('private-1', 10);
                INSERT INTO messages VALUES('u1', 'private-1', 'user', 'hi', 10, '[]');
                INSERT INTO chatroom_rooms VALUES('group-old', 'group', 5), ('group-latest', 'group', 20), ('connor-1v1', 'connor_1v1', 30);
            """)

    @asynccontextmanager
    async def db(self):
        async with aiosqlite.connect(self.path) as db:
            yield db

    def test_builders_cover_four_actions_and_skip_unacted_doodle(self):
        from autonomy_cards import (
            build_album_browse_card,
            build_book_read_card,
            build_doodle_board_card,
            build_web_roam_card,
        )

        web = build_web_roam_card(
            "connor", "Connor",
            session_id="journey_1",
            card={
                "id": "niche_1",
                "title": "鸡胸肉翻身计划",
                "reflection": "嫩豆腐配鸡胸肉确实多汁。",
                "tags": ["做饭", "低脂"],
                "photo_path": "/uploads/chicken.jpg",
                "sources": [
                    {"title": "豆腐汉堡排", "url": "https://example.com/recipe"},
                    {"title": "bad", "url": "javascript:alert(1)"},
                ],
            },
            trace=["搜索了「鸡胸肉泥怎么做鲜嫩」"],
        )
        self.assertEqual(web["type"], "autonomy_activity_card")
        self.assertEqual(web["action"], "web_roam")
        self.assertEqual(web["page_url"], "/family-dynamics")
        self.assertEqual(len(web["sources"]), 1)
        self.assertEqual(web["images"], ["/uploads/chicken.jpg"])
        self.assertEqual(web["trace"], ["搜索了「鸡胸肉泥怎么做鲜嫩」"])

        book = build_book_read_card(
            "aion", "Aion",
            session_id="book_1",
            reading={
                "title": "宇宙",
                "chapter": "第 6 章",
                "index": 2,
                "total": 3,
                "summary": "金星表面其实像炼狱。",
                "annotations": ["浓硫酸云层太震撼了"],
            },
        )
        self.assertEqual(book["action"], "book_read")
        self.assertEqual(book["title"], "《宇宙》")
        self.assertIn("第3/3段", book["subtitle"])
        self.assertIn("浓硫酸云层太震撼了", book["body"])
        self.assertEqual(book["page_url"], "/reading")

        album = build_album_browse_card(
            "connor", "Connor",
            session_id="album_1",
            photos=[
                {"url": "/uploads/album/a.jpg", "title": "午后", "taken_on": "2026-12-01"},
                {"url": "https://evil.example/x.jpg", "title": "外链"},
                {"url": "/uploads/../secret.jpg", "title": "越界"},
            ],
            reflection="这两张拍得很安静。",
        )
        self.assertEqual(album["action"], "album_browse")
        self.assertEqual(album["images"], ["/uploads/album/a.jpg"])
        self.assertEqual(album["page_url"], "/album")

        self.assertIsNone(build_doodle_board_card(
            "aion", "Aion", session_id="doodle_skip", result={"acted": False}
        ))
        doodle = build_doodle_board_card(
            "connor", "Connor",
            session_id="doodle_1",
            result={
                "acted": True,
                "summary": "Connor在涂鸦板画了 11 笔",
                "board_title": "今日冰箱门",
                "comment": "左边一条蛇，右边一头狼。",
                "action_clause": "画了 11 笔",
                "snapshot_url": "/api/doodle-board/snapshots/board_1.png",
                "added_items": [
                    {"kind": "note", "payload": {"text": "晚安小鬣狗"}},
                    {"kind": "pixel_magnet", "payload": {"title": "鲜豌豆"}},
                ],
            },
        )
        self.assertEqual(doodle["action"], "doodle_board")
        self.assertEqual(doodle["images"], ["/api/doodle-board/snapshots/board_1.png"])
        self.assertIn("晚安小鬣狗", doodle["body"])
        self.assertIn("鲜豌豆", doodle["body"])

    async def test_deliver_prefers_latest_group_and_is_idempotent(self):
        from autonomy_cards import build_web_roam_card, deliver_autonomy_card
        from ws import manager

        card = build_web_roam_card(
            "connor", "Connor",
            session_id="sess_group",
            card={"id": "niche_group", "title": "煮鸡胸肉", "reflection": "加点嫩豆腐。"},
        )
        with patch("autonomy_cards.get_db", self.db), \
             patch("autonomy_cards._get_chatroom_names", return_value=("用户", "Aion", "Connor")), \
             patch.object(manager, "broadcast", new=AsyncMock()) as send:
            first = await deliver_autonomy_card("connor", card)
            second = await deliver_autonomy_card("connor", card)

        self.assertIsNotNone(first)
        self.assertIsNone(second)
        self.assertEqual(send.await_count, 1)
        self.assertEqual(first["room_id"], "group-latest")
        self.assertEqual(first["sender"], "system")
        self.assertEqual(first["attachments"][0]["type"], "autonomy_activity_card")
        self.assertEqual(first["attachments"][1]["type"], "system_model_context")

        async with self.db() as db:
            row = await (
                await db.execute("SELECT attachments FROM chatroom_messages WHERE id=?", (first["id"],))
            ).fetchone()
            event = await (
                await db.execute("SELECT payload FROM sync_events WHERE entity_id=?", (first["id"],))
            ).fetchone()
        self.assertEqual(json.loads(row[0])[0]["card_id"], "niche_group")
        self.assertEqual(json.loads(event[0])["id"], first["id"])

    async def test_deliver_falls_back_to_private_without_group_room(self):
        from autonomy_cards import build_book_read_card, deliver_autonomy_card
        from ws import manager

        async with self.db() as db:
            await db.execute("DELETE FROM chatroom_rooms WHERE type='group'")
            await db.commit()

        card = build_book_read_card(
            "aion", "Aion",
            session_id="book_fallback",
            reading={"title": "宇宙", "chapter": "第1章", "index": 0, "total": 2, "summary": "很好读。"},
        )
        with patch("autonomy_cards.get_db", self.db), \
             patch("autonomy_cards._get_chatroom_names", return_value=("用户", "Aion", "Connor")), \
             patch.object(manager, "broadcast", new=AsyncMock()):
            msg = await deliver_autonomy_card("aion", card)

        self.assertIsNotNone(msg)
        self.assertEqual(msg["conv_id"], "private-1")
        self.assertEqual(msg["role"], "system")

    async def test_context_builder_injects_silent_and_shared_cards_and_dedups_family_line(self):
        from ai_providers import _attachment_file_ref
        from autonomy_cards import build_web_roam_card, deliver_autonomy_card
        import context_builder as cb
        from ws import manager

        card = build_web_roam_card(
            "connor", "Connor",
            session_id="sess_ctx",
            card={
                "id": "niche_ctx",
                "title": "鸡胸肉翻身计划",
                "reflection": "300克鸡胸肉泥配150克嫩豆腐更嫩。",
                "sources": [{"title": "日式汉堡排", "url": "https://example.com/hamburg"}],
            },
            trace=["搜索了「鸡胸肉泥嫩豆腐比例」"],
        )
        self.assertEqual(_attachment_file_ref(card), "")

        with patch("autonomy_cards.get_db", self.db), \
             patch("autonomy_cards._get_chatroom_names", return_value=("用户", "Aion", "Connor")), \
             patch.object(manager, "broadcast", new=AsyncMock()):
            await deliver_autonomy_card("connor", card)

        with patch.object(cb, "get_db", self.db), \
             patch.object(cb, "_timeline_display_names", return_value=("用户", "Aion", "Connor")):
            timeline = await cb.fetch_merged_timeline("aion", 10, room_id="group-latest")
            rendered = cb.render_merged_timeline(timeline, "aion")
        joined = "\n".join(m["content"] for m in rendered)
        self.assertIn("鸡胸肉翻身计划", joined)
        self.assertIn("300克鸡胸肉泥配150克嫩豆腐更嫩", joined)
        self.assertNotIn("https://example.com/hamburg", joined)
        self.assertNotIn("参考链接", joined)
        self.assertNotIn("搜索路径", joined)
        self.assertNotIn("搜索了「鸡胸肉泥嫩豆腐比例」", joined)

        # Shared message bubble with attached card also appends card context.
        shared_rendered = cb.render_merged_timeline(
            [{
                "id": "m_shared",
                "source": "group",
                "sender": "connor",
                "content": "我找到好办法了",
                "created_at": 100.0,
                "attachments": [card],
            }],
            "aion",
        )
        self.assertIn("我找到好办法了", shared_rendered[-1]["content"])
        self.assertIn("300克鸡胸肉泥配150克嫩豆腐更嫩", shared_rendered[-1]["content"])

        # Family dynamics inline suppresses rows that already delivered a chat card.
        items = [
            {"timestamp": 20.0, "kind": "idle_event", "action": "web_roam", "title": "去网上冲浪了", "has_chat_card": True, "source_id": "1"},
            {"timestamp": 30.0, "kind": "idle_event", "action": "web_roam", "title": "旧版冲浪", "has_chat_card": False, "source_id": "2"},
        ]
        with patch("routes.activity.list_family_timeline_items", AsyncMock(return_value=list(reversed(items)))):
            dyn = await cb.family_dynamics_since(10.0, 50.0)
        self.assertEqual([d["title"] for d in dyn], ["旧版冲浪"])

    def test_render_activity_card_context_strips_urls_trace_and_clips_body(self):
        from autonomy_cards import (
            CONTEXT_BODY_LIMIT,
            build_book_read_card,
            build_web_roam_card,
            render_activity_card_context,
        )

        long_tail = "月光很亮。" * 160
        raw_body = (
            "平安夜月相记录，详情见 [月相说明](https://example.com/moon) "
            "和 https://www.facebook.com/jio919/posts/%E5%B9%B3%E5%AE%89%E5%A4%9C/123。\n"
            + long_tail
        )
        web = build_web_roam_card(
            "connor", "Connor",
            session_id="sess_moon",
            card={
                "id": "niche_moon",
                "title": "平安夜月相",
                "reflection": raw_body,
                "tags": ["天文", "月相"],
                "sources": [
                    {"title": "2026平安夜满月", "url": "https://yinyangmasters.com/zh/blog/full-moon-christmas-eve"},
                    {"title": "FB帖子", "url": "https://www.facebook.com/jio919/posts/%E5%B9%B3%E5%AE%89%E5%A4%9C/123"},
                ],
            },
            trace=["搜索了「2026年12月24日北京月相」"],
        )
        # Stored card preserves full metadata for the UI modal.
        self.assertEqual(len(web["sources"]), 2)
        self.assertEqual(web["trace"], ["搜索了「2026年12月24日北京月相」"])
        self.assertGreater(len(web["body"]), CONTEXT_BODY_LIMIT)

        rendered_web = render_activity_card_context(web, {"connor": "Connor"})
        header, _, rendered_body = rendered_web.partition("\n")
        self.assertIn("#天文 · #月相", header)
        self.assertIn("月相说明", rendered_body)
        self.assertNotIn("https://", rendered_body)
        self.assertNotIn("yinyangmasters.com", rendered_web)
        self.assertNotIn("facebook.com", rendered_web)
        self.assertNotIn("参考链接", rendered_web)
        self.assertNotIn("搜索路径", rendered_web)
        self.assertNotIn("搜索了「2026年12月24日北京月相」", rendered_web)
        self.assertLessEqual(len(rendered_body), CONTEXT_BODY_LIMIT)

        book = build_book_read_card(
            "aion", "Aion",
            session_id="book_ctx",
            reading={
                "title": "宇宙",
                "chapter": "第 6 章",
                "index": 1,
                "total": 4,
                "summary": "旅行者号飞过土星环时回望地球。",
                "annotations": ["那颗暗淡蓝点真的很轻。"],
            },
        )
        self.assertIn("那颗暗淡蓝点真的很轻。", book["body"])
        rendered_book = render_activity_card_context(book, {"aion": "Aion"})
        self.assertIn("《宇宙》", rendered_book)
        self.assertIn("第 6 章", rendered_book)
        self.assertIn("第2/4段", rendered_book)
        self.assertIn("旅行者号飞过土星环时回望地球。", rendered_book)
        self.assertNotIn("随手批注", rendered_book)
        self.assertNotIn("那颗暗淡蓝点真的很轻。", rendered_book)
