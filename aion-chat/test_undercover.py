"""Tests for 「谁是卧底」 game engine and API routes."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import undercover as uc


class UndercoverEngineTests(unittest.TestCase):
    def test_word_bank_integrity_and_anti_repeat(self):
        total = 0
        seen_pairs = set()
        for cat, pairs in uc.WORD_BANK.items():
            self.assertIn(cat, uc.CATEGORIES)
            for a, b in pairs:
                self.assertTrue(a.strip())
                self.assertTrue(b.strip())
                self.assertNotEqual(a, b)
                key = uc._pair_key(a, b)
                self.assertNotIn(key, seen_pairs)
                seen_pairs.add(key)
                total += 1
        self.assertGreaterEqual(total, 80)

        all_food = [uc._pair_key(a, b) for a, b in uc.WORD_BANK["food"]]
        state = uc.new_game(
            ["user", "aion", "connor", "seeky"],
            category="food",
            recent_pairs=all_food[:-1],
        )
        self.assertEqual(state["pair_key"], all_food[-1])

    def test_role_distributions_and_view_isolation(self):
        players4 = ["user", "aion", "connor", "seeky"]
        classic = uc.new_game(players4, with_blank=False)
        roles = list(classic["roles"].values())
        self.assertEqual(sorted(roles), ["civilian", "civilian", "civilian", "undercover"])

        with_blank = uc.new_game(players4, with_blank=True)
        blank_roles = list(with_blank["roles"].values())
        self.assertEqual(sorted(blank_roles), ["blank", "civilian", "civilian", "undercover"])

        players3 = ["user", "aion", "connor"]
        three = uc.new_game(players3, with_blank=True)
        self.assertFalse(three["with_blank"])
        self.assertEqual(sorted(three["roles"].values()), ["civilian", "civilian", "undercover"])

        blank_player = next(p for p, r in with_blank["roles"].items() if r == "blank")
        civ_player = next(p for p, r in with_blank["roles"].items() if r == "civilian")

        blank_view = uc.view(with_blank, blank_player)
        self.assertTrue(blank_view["your_is_blank"])
        self.assertEqual(blank_view["your_word"], "")
        self.assertIsNone(blank_view["reveal"])
        self.assertNotIn("words", blank_view)
        self.assertNotIn("roles", blank_view)

        civ_view = uc.view(with_blank, civ_player)
        self.assertFalse(civ_view["your_is_blank"])
        self.assertEqual(civ_view["your_word"], with_blank["civilian_word"])
        self.assertIsNone(civ_view["your_role"])

    def test_forbidden_word_check_and_blank_freedom(self):
        state = uc.new_game(["user", "aion", "connor", "seeky"], with_blank=True)
        blank_player = next(p for p, r in state["roles"].items() if r == "blank")
        civ_player = next(p for p, r in state["roles"].items() if r == "civilian")

        state["speak_order"] = [civ_player, blank_player] + [
            p for p in state["players"] if p not in (civ_player, blank_player)
        ]
        state["speak_index"] = 0
        state["turn"] = civ_player

        with self.assertRaises(ValueError):
            uc.submit_speech(state, civ_player, f"我觉得就是{state['civilian_word']}吧")

        uc.submit_speech(state, civ_player, "平时挺常见的一个东西。")
        self.assertEqual(state["turn"], blank_player)
        uc.submit_speech(state, blank_player, f"听起来像{state['civilian_word']}相关的。")

    def test_vote_isolation_tie_pk_and_peaceful_round(self):
        state = uc.new_game(["user", "aion", "connor", "seeky"])
        state["roles"] = {"user": "civilian", "aion": "undercover", "connor": "civilian", "seeky": "civilian"}
        state["words"] = {"user": "奶茶", "aion": "咖啡", "connor": "奶茶", "seeky": "奶茶"}
        state["civilian_word"], state["undercover_word"] = "奶茶", "咖啡"
        state["speak_order"] = ["user", "aion", "connor", "seeky"]
        state["speak_index"] = 0
        state["turn"] = "user"

        for p in state["speak_order"]:
            uc.submit_speech(state, p, f"{p} 的描述。")
        self.assertEqual(state["phase"], "voting")

        # 2 vs 2 tie -> PK between user & aion
        uc.submit_vote(state, "user", "aion", "可疑")
        mid_view = uc.view(state, "connor")
        self.assertEqual(mid_view["voted_players"], ["user"])
        self.assertNotIn("votes", mid_view)
        uc.submit_vote(state, "connor", "aion")
        uc.submit_vote(state, "aion", "user")
        uc.submit_vote(state, "seeky", "user")

        self.assertEqual(state["phase"], "pk_speaking")
        self.assertEqual(state["pk_candidates"], ["user", "aion"])
        uc.submit_speech(state, "user", "我真不是卧底。")
        uc.submit_speech(state, "aion", "我也不是。")

        self.assertEqual(state["phase"], "pk_voting")
        self.assertEqual(state["eligible_voters"], ["connor", "seeky"])

        # Second tie -> peaceful round, advance to round 2
        uc.submit_vote(state, "connor", "user")
        uc.submit_vote(state, "seeky", "aion")
        self.assertEqual(state["round"], 2)
        self.assertEqual(state["phase"], "speaking")
        self.assertEqual(len(state["alive"]), 4)
        self.assertEqual(state["vote_history"][-1]["outcome"], "tie_skip")

    def test_win_conditions_civilian_undercover_and_blank(self):
        # Civilian win when undercover eliminated
        s1 = uc.new_game(["user", "aion", "connor", "seeky"])
        s1["roles"] = {"user": "civilian", "aion": "undercover", "connor": "civilian", "seeky": "civilian"}
        s1["words"] = {"user": "奶茶", "aion": "咖啡", "connor": "奶茶", "seeky": "奶茶"}
        s1["phase"] = "voting"
        s1["eligible_voters"] = ["user", "aion", "connor", "seeky"]
        uc.submit_vote(s1, "user", "aion")
        uc.submit_vote(s1, "connor", "aion")
        uc.submit_vote(s1, "seeky", "aion")
        uc.submit_vote(s1, "aion", "user")
        self.assertEqual(s1["phase"], "game_over")
        self.assertEqual(s1["winner_side"], "civilian")
        self.assertEqual(set(s1["winners"]), {"user", "connor", "seeky"})
        self.assertIsNotNone(uc.view(s1, "user")["reveal"])

        # Undercover win when surviving to 2
        s2 = uc.new_game(["user", "aion", "connor", "seeky"])
        s2["roles"] = {"user": "civilian", "aion": "undercover", "connor": "civilian", "seeky": "civilian"}
        s2["alive"] = ["user", "aion", "connor"]
        s2["phase"] = "voting"
        s2["eligible_voters"] = ["user", "aion", "connor"]
        uc.submit_vote(s2, "user", "connor")
        uc.submit_vote(s2, "aion", "connor")
        uc.submit_vote(s2, "connor", "user")
        self.assertEqual(s2["phase"], "game_over")
        self.assertEqual(s2["winner_side"], "undercover")
        self.assertEqual(s2["winners"], ["aion"])

        # Blank win when surviving to 2 (even with undercover also alive)
        s3 = uc.new_game(["user", "aion", "connor", "seeky"], with_blank=True)
        s3["roles"] = {"user": "civilian", "aion": "undercover", "connor": "civilian", "seeky": "blank"}
        s3["alive"] = ["user", "connor", "seeky"]
        s3["phase"] = "voting"
        s3["eligible_voters"] = ["user", "connor", "seeky"]
        uc.submit_vote(s3, "user", "connor")
        uc.submit_vote(s3, "seeky", "connor")
        uc.submit_vote(s3, "connor", "user")
        self.assertEqual(s3["phase"], "game_over")
        self.assertEqual(s3["winner_side"], "blank")
        self.assertEqual(s3["winners"], ["seeky"])


class UndercoverApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from routes import undercover as api
        self.api = api
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.enterContext(patch.object(api, "DATA_DIR", Path(self.temp.name)))
        self.enterContext(patch.object(api.companion, "_player_names", return_value={
            "user": "测试用户", "aion": "Aion", "connor": "Connor",
        }))
        self.enterContext(patch.object(api, "load_seeky_profile", AsyncMock(return_value={
            "name": "Seeky", "persona": "你是 Seeky，爱冒泡的小鲸鱼。", "model": "Gemini-3.1-lite",
        })))
        api._thinking = None

    async def test_seeky_ai_step_is_stateless_and_retries_forbidden_word(self):
        res = await self.api.new_game(self.api.NewUndercover(include_seeky=True, with_blank=False, category="food"))
        state = self.api._load()
        state["roles"] = {"user": "civilian", "aion": "civilian", "connor": "undercover", "seeky": "civilian"}
        state["words"] = {"user": "奶茶", "aion": "奶茶", "connor": "咖啡", "seeky": "奶茶"}
        state["civilian_word"], state["undercover_word"] = "奶茶", "咖啡"
        state["speak_order"] = ["seeky", "user", "aion", "connor"]
        state["speak_index"] = 0
        state["turn"] = "seeky"
        self.api._save(state)

        calls = []

        async def fake_seeky(messages, model_key, *, max_tokens=700):
            calls.append(messages)
            if len(calls) == 1:
                return json.dumps({"speech": "我喜欢喝珍珠奶茶。"})
            return json.dumps({"speech": "甜甜的冰饮，下午来一杯很治愈。"})

        with patch.object(self.api, "collect_seeky_text", fake_seeky), \
             patch.object(self.api.companion, "_latest_group_context", AsyncMock(side_effect=AssertionError("seeky must be stateless"))):
            step = await self.api.ai_step(self.api.StepBody(game_id=state["id"], revision=state["revision"]))

        self.assertEqual(len(calls), 2)
        self.assertEqual(step["state"]["speeches"][0]["player"], "seeky")
        self.assertEqual(step["state"]["speeches"][0]["text"], "甜甜的冰饮，下午来一杯很治愈。")
        self.assertEqual(step["state"]["turn"], "user")
        self.assertEqual(calls[0][0]["role"], "system")
        self.assertIn("没有独立记忆库", calls[0][0]["content"])

    async def test_full_round_report_and_early_end_no_report(self):
        await self.api.new_game(self.api.NewUndercover(include_seeky=True))
        state = self.api._load()
        state["roles"] = {"user": "civilian", "aion": "undercover", "connor": "civilian", "seeky": "civilian"}
        state["words"] = {"user": "西瓜", "aion": "哈密瓜", "connor": "西瓜", "seeky": "西瓜"}
        state["civilian_word"], state["undercover_word"] = "西瓜", "哈密瓜"
        state["phase"] = "voting"
        state["eligible_voters"] = ["user", "aion", "connor", "seeky"]
        state["turn"] = None
        self.api._save(state)

        send_card = AsyncMock(return_value=True)
        with patch.object(self.api, "last_active_group", AsyncMock(return_value={"type": "chatroom", "id": "g1"})), \
             patch.object(self.api, "save_chat_card", send_card):
            voted = await self.api.user_vote(self.api.VoteBody(
                game_id=state["id"], revision=state["revision"], target="aion", reason="感觉像卧底"
            ))
            state = voted["state"]
            self.assertEqual(state["pending_ai"], "aion")

            with patch.object(self.api.companion, "_latest_group_context", AsyncMock(return_value=("g1", {"context_minutes": 30}, []))), \
                 patch.object(self.api.companion, "build_aion_group_context", AsyncMock(return_value=([], {}))), \
                 patch.object(self.api.companion, "build_connor_group_context", AsyncMock(return_value=([], {}))), \
                 patch.object(self.api.companion, "_collect_ai_text", AsyncMock(side_effect=[
                     json.dumps({"target": "user", "reason": "甩锅"}),
                     json.dumps({"target": "aion", "reason": "可疑"}),
                 ])), \
                 patch.object(self.api, "collect_seeky_text", AsyncMock(return_value=json.dumps({"target": "aion", "reason": "我也投它"}))):
                for _ in range(3):
                    res = await self.api.ai_step(self.api.StepBody(game_id=state["id"], revision=state["revision"]))
                    state = res["state"]

        self.assertEqual(state["phase"], "game_over")
        self.assertEqual(state["reveal"]["winner_side"], "civilian")
        send_card.assert_awaited_once()
        self.assertEqual(send_card.call_args.args[2][0]["title"], "谁是卧底")

        # Early end should not emit group report
        send_early = AsyncMock(return_value=True)
        await self.api.new_game(self.api.NewUndercover(include_seeky=False))
        s2 = self.api._load()
        with patch.object(self.api, "save_chat_card", send_early):
            ended = await self.api.end_game(self.api.StepBody(game_id=s2["id"], revision=s2["revision"]))
        self.assertEqual(ended["state"]["phase"], "game_over")
        self.assertIsNone(ended["state"]["reveal"]["winner_side"])
        send_early.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
