import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import capabilities
import database
import message_reactions as mr
from safe_live_stream import consume_safe_live_stream


def test_extract_single_emoji():
    assert mr.extract_single_emoji("💗") == "💗"
    assert mr.extract_single_emoji("❤️") == "❤️"
    assert mr.extract_single_emoji("❤️‍🔥") == "❤️‍🔥"
    assert mr.extract_single_emoji("👍🏻") == "👍🏻"
    assert mr.extract_single_emoji("🐶😏") == "🐶"
    assert mr.extract_single_emoji("爱心") == ""
    assert mr.extract_single_emoji("heart") == ""
    assert mr.extract_single_emoji("") == ""


def test_parse_reaction_and_no_reply_combinations():
    # Emoji + normal text reply
    d1 = mr.parse_message_reaction_commands(
        "[贴表情：💗] 去吧，路上小心点。",
        allow_emoji=True,
        allow_no_reply=True,
    )
    assert d1.emoji == "💗"
    assert d1.no_reply is False
    assert d1.cleaned_text == "去吧，路上小心点。"

    # Emoji + explicit [不回复]
    d2 = mr.parse_message_reaction_commands(
        "[贴表情：🐶][不回复]",
        allow_emoji=True,
        allow_no_reply=True,
    )
    assert d2.emoji == "🐶"
    assert d2.no_reply is True
    assert d2.cleaned_text == ""

    # Pure [不回复] with accidental trailing text -> dropped
    d3 = mr.parse_message_reaction_commands(
        "[不回复] 好吧那我不打扰你了",
        allow_emoji=True,
        allow_no_reply=True,
    )
    assert d3.emoji == ""
    assert d3.no_reply is True
    assert d3.cleaned_text == ""

    # Emoji-only without body when no-reply enabled -> treated as silent no-reply
    d4 = mr.parse_message_reaction_commands(
        "[贴表情：🌙]",
        allow_emoji=True,
        allow_no_reply=True,
    )
    assert d4.emoji == "🌙"
    assert d4.no_reply is True
    assert d4.cleaned_text == ""

    # Independent switches: emoji OFF, no_reply ON
    d5 = mr.parse_message_reaction_commands(
        "[贴表情：💗][不回复]",
        allow_emoji=False,
        allow_no_reply=True,
    )
    assert d5.emoji == ""
    assert d5.no_reply is True
    assert d5.cleaned_text == ""

    # Independent switches: emoji ON, no_reply OFF
    d6 = mr.parse_message_reaction_commands(
        "[贴表情：💗][不回复] 嗯，知道了。",
        allow_emoji=True,
        allow_no_reply=False,
    )
    assert d6.emoji == "💗"
    assert d6.no_reply is False
    assert d6.cleaned_text == "嗯，知道了。"


def test_stream_interception_and_safe_live_hiding():
    async def run():
        seen_emojis = []
        visible_chunks = []

        async def chunks_with_reply():
            for part in ["[贴表", "情：💗] ", "好，去", "遛狗吧。"]:
                yield part

        result = await consume_safe_live_stream(
            mr.intercept_reaction_stream(
                chunks_with_reply(),
                allow_emoji=True,
                allow_no_reply=True,
                on_emoji=lambda e: seen_emojis.append(e),
            ),
            lambda c: visible_chunks.append(c),
        )
        assert seen_emojis == ["💗"]
        assert "".join(visible_chunks).strip() == "好，去遛狗吧。"
        assert "[贴表情：💗]" in result.committed_text

        # Accidental trailing text after [不回复] is suppressed from UI
        silent_visible = []
        silent_emojis = []

        async def chunks_silent():
            for part in ["[贴表情：🐶]", "[不回", "复]", " 偷偷多说一句"]:
                yield part

        result2 = await consume_safe_live_stream(
            mr.intercept_reaction_stream(
                chunks_silent(),
                allow_emoji=True,
                allow_no_reply=True,
                on_emoji=lambda e: silent_emojis.append(e),
            ),
            lambda c: silent_visible.append(c),
        )
        assert silent_emojis == ["🐶"]
        assert "".join(silent_visible).strip() == ""
        parsed = mr.parse_message_reaction_commands(
            result2.committed_text, allow_emoji=True, allow_no_reply=True
        )
        assert parsed.emoji == "🐶"
        assert parsed.no_reply is True

    asyncio.run(run())


def test_db_persistence_edit_clear_and_context_note(tmp_path, monkeypatch):
    test_db = tmp_path / "reactions_test.db"
    monkeypatch.setattr(database, "DB_PATH", test_db)

    async def run():
        await database.init_db()
        # Group chat: Aion silent skip, Connor emoji
        await mr.record_message_read("chatroom", "cm_1", "aion", silent_skip=True, now=100.0)
        state = await mr.upsert_message_reaction("chatroom", "cm_1", "connor", "🐶", now=101.0)
        assert len(state["reactions"]) == 1
        assert state["reactions"][0]["actor"] == "connor"
        assert state["reactions"][0]["emoji"] == "🐶"
        assert len(state["read_receipts"]) == 1
        assert state["read_receipts"][0]["actor"] == "aion"
        assert state["read_receipts"][0]["silent_skip"] is True

        msgs = [{"id": "cm_1", "sender": "user", "content": "遛狗去了"}]
        async with database.get_db() as db:
            await mr.attach_reactions_to_messages(db, "chatroom", msgs)
        note = mr.format_reaction_context_note(msgs[0], ai_name="Aion", connor_name="Connor")
        assert "Aion对这条消息已读未回" in note
        assert "Connor对这条消息贴了表情 🐶" in note

        # Edit-resend clears old reactions and reads
        async with database.get_db() as db:
            await mr.clear_message_reactions_and_reads(db, "chatroom", ["cm_1"])
            await db.commit()
            msgs2 = [{"id": "cm_1", "sender": "user", "content": "改口了"}]
            await mr.attach_reactions_to_messages(db, "chatroom", msgs2)
        assert "reactions" not in msgs2[0]
        assert "read_receipts" not in msgs2[0]

    asyncio.run(run())


def test_independent_capability_switches_in_prompts(monkeypatch):
    state = {
        mr.EMOJI_REACTION_CAPABILITY_KEY: True,
        mr.AUTONOMOUS_NO_REPLY_CAPABILITY_KEY: True,
    }
    monkeypatch.setattr(
        capabilities,
        "is_capability_enabled",
        lambda key: state.get(key, False),
    )

    async def run():
        # Both ON
        both_on = "\n".join(await capabilities.build_capability_prompt_items("小鬣狗"))
        assert "[贴表情：emoji]" in both_on
        assert "[不回复]" in both_on

        # Emoji ON, No-Reply OFF
        state[mr.AUTONOMOUS_NO_REPLY_CAPABILITY_KEY] = False
        emoji_only = "\n".join(await capabilities.build_capability_prompt_items("小鬣狗"))
        assert "[贴表情：emoji]" in emoji_only
        assert "[不回复]" not in emoji_only

        # Emoji OFF, No-Reply ON
        state[mr.EMOJI_REACTION_CAPABILITY_KEY] = False
        state[mr.AUTONOMOUS_NO_REPLY_CAPABILITY_KEY] = True
        no_reply_only = "\n".join(await capabilities.build_capability_prompt_items("小鬣狗"))
        assert "[贴表情：emoji]" not in no_reply_only
        assert "[不回复]" in no_reply_only

        # Excluded (e.g. regenerate / RPS / theater) overrides ON switch
        excluded = "\n".join(
            await capabilities.build_capability_prompt_items(
                "小鬣狗",
                excluded_capabilities={mr.AUTONOMOUS_NO_REPLY_CAPABILITY_KEY},
            )
        )
        assert "[不回复]" not in excluded

    asyncio.run(run())


def test_user_emoji_and_read_stamp_on_ai_message(tmp_path, monkeypatch):
    test_db = tmp_path / "user_stamp_test.db"
    monkeypatch.setattr(database, "DB_PATH", test_db)

    async def run():
        await database.init_db()

        # User attaches emoji silently to Connor's message, then stamps '已阅'
        state1 = await mr.upsert_message_reaction("chatroom", "cm_ai_1", "user", "🙄", now=200.0)
        assert state1["reactions"] == [{"actor": "user", "emoji": "🙄", "updated_at": 200.0}]
        assert state1["read_receipts"] == []

        state2 = await mr.record_message_read("chatroom", "cm_ai_1", "user", silent_skip=True, now=201.0)
        assert state2["read_receipts"] == [{"actor": "user", "read_at": 201.0, "silent_skip": True}]

        ai_msgs = [{"id": "cm_ai_1", "sender": "connor", "content": "少拿这套敷衍我。"}]
        async with database.get_db() as db:
            await mr.attach_reactions_to_messages(db, "chatroom", ai_msgs)
        note = mr.format_reaction_context_note(
            ai_msgs[0], ai_name="Aion", connor_name="Connor", user_name="Ithil"
        )
        assert "Ithil对这条消息贴了表情 🙄，并盖上了「已阅」章，未回复文字" in note

        notice = mr.build_user_read_stamp_notice("Ithil", "少拿这套敷衍我。", emoji="🙄")
        assert "[已阅通知]" in notice
        assert "Ithil" in notice
        assert "已阅" in notice
        assert "🙄" in notice

        # Remove emoji and stamp independently
        state3 = await mr.remove_message_reaction("chatroom", "cm_ai_1", "user")
        assert state3["reactions"] == []
        assert len(state3["read_receipts"]) == 1

        state4 = await mr.remove_message_read("chatroom", "cm_ai_1", "user")
        assert state4["read_receipts"] == []

    asyncio.run(run())


def test_stamp_private_message_read_appends_meta_without_name_error(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock, MagicMock
    from routes import chat as chat_route

    test_db = tmp_path / "private_stamp_test.db"
    monkeypatch.setattr(database, "DB_PATH", test_db)
    captured_history = []

    async def fake_kitchen_stream(history, *_args, **_kwargs):
        captured_history.extend(history)
        yield "知道了。"

    monkeypatch.setattr(chat_route.manager, "set_last_sender", MagicMock())
    monkeypatch.setattr(chat_route.manager, "set_tts_fallback", MagicMock())
    monkeypatch.setattr(chat_route.manager, "broadcast", AsyncMock())
    monkeypatch.setattr(chat_route.cam, "reset_patrol_timer", MagicMock())
    monkeypatch.setattr(chat_route, "record_aion_private_active", AsyncMock())
    monkeypatch.setattr(chat_route, "build_health_summary", AsyncMock(return_value=""))
    monkeypatch.setattr(chat_route, "fetch_merged_timeline", AsyncMock(return_value=[]))
    monkeypatch.setattr(chat_route, "with_family_dynamics", AsyncMock(return_value=[]))
    monkeypatch.setattr(chat_route, "render_merged_timeline", lambda _m, _a: [])
    monkeypatch.setattr(chat_route, "export_conversation", AsyncMock())
    monkeypatch.setattr(chat_route, "kitchen_stream", fake_kitchen_stream)
    monkeypatch.setattr(chat_route, "load_worldbook", lambda: {"ai_name": "Aion", "user_name": "Ithil"})
    monkeypatch.setattr(chat_route, "_insert_private_ability_block", AsyncMock(return_value=0))
    monkeypatch.setattr(chat_route, "emit_chat_debug", AsyncMock())

    async def run():
        await database.init_db()
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO conversations (id, title, model, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                ("conv_1", "test", "gemini-3-flash", 100.0, 100.0),
            )
            await db.execute(
                "INSERT INTO messages (id, conv_id, role, content, created_at) VALUES (?, ?, ?, ?, ?)",
                ("msg_ai_1", "conv_1", "assistant", "早点睡。", 101.0),
            )
            await db.commit()

        resp = await chat_route.stamp_private_message_read(
            "msg_ai_1",
            chat_route.UserReadStampRequest(),
        )
        chunks = [chunk async for chunk in resp.body_iterator]
        assert chunks
        assert captured_history
        last = captured_history[-1]
        assert last["role"] == "user"
        assert "[已阅通知]" in last["content"]
        assert "已阅通知" in last["content"]

    asyncio.run(run())

