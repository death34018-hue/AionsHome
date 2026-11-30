"""Offline regression checks; never publish comments or use saved credentials."""
import asyncio
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from PIL import Image

import ai_providers
import autonomy
import autonomy_niches
import context_builder
import link_preview
import xhs_lite


class XhsReadFailureTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._root = Path(self._tmp.name)
        xhs_lite._LAST_XHS_REQUEST_AT = 0.0
        self._patches = [
            patch.object(xhs_lite, "CONFIG_PATH", self._root / "xhs_lite_config.json"),
            patch.object(xhs_lite, "LOG_PATH", self._root / "xhs_lite_runs.jsonl"),
            patch.object(xhs_lite, "MENTIONS_STATE_PATH", self._root / "xhs_lite_mentions_state.json"),
            patch.object(xhs_lite, "ROAM_STATE_PATH", self._root / "xhs_lite_roam_state.json"),
            patch.object(xhs_lite, "NOTE_CACHE_PATH", self._root / "xhs_lite_note_cache.json"),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    async def worker_result(self, endpoint, data):
        proc = SimpleNamespace(communicate=AsyncMock(return_value=(
            json.dumps({"ok": True, "status": 200, "data": data}).encode(), b"",
        )))
        with patch.object(xhs_lite.asyncio, "create_subprocess_exec", new=AsyncMock(return_value=proc)):
            return await xhs_lite._run_worker(endpoint, cookie="a1=offline")

    async def test_expired_login_reports_cookie_renewal(self):
        with self.assertRaisesRegex(xhs_lite.XhsApiError, "登录已过期.*Cookie") as ctx:
            await self.worker_result("check-login", {
                "logged_in": False,
                "raw": {"success": False, "code": -100, "msg": "登录已过期"},
            })
        self.assertEqual(ctx.exception.error_code, "LOGIN_EXPIRED")

    async def test_failed_read_is_not_returned_as_an_empty_feed(self):
        with self.assertRaisesRegex(RuntimeError, "user-profile.*-1.*请求被拒绝"):
            await self.worker_result("user-profile", {
                "success": False, "feeds": [],
                "raw_error": {"success": False, "code": -1, "msg": "请求被拒绝"},
            })

    async def test_successful_empty_feed_remains_a_valid_result(self):
        result = await self.worker_result("user-profile", {"success": True, "feeds": []})
        self.assertEqual(result["feeds"], [])

    async def test_login_service_rejection_keeps_its_real_reason(self):
        with self.assertRaisesRegex(RuntimeError, "check-login.*-1.*请求被拒绝"):
            await self.worker_result("check-login", {
                "logged_in": False,
                "raw": {"success": False, "code": -1, "msg": "请求被拒绝"},
            })

    async def test_invalid_login_trips_breaker_and_new_cookie_clears_it(self):
        xhs_lite.save_config({
            "enabled": True,
            "auto_enabled": True,
            "cookie": "a1=expired_cookie",
            "target_user_id": "65a776770000000008005bb6",
            "risk_cooldown_minutes": 120,
        })
        worker_mock = AsyncMock(side_effect=xhs_lite.XhsApiError("登录已过期", "LOGIN_EXPIRED"))
        with patch.object(xhs_lite, "actor_label", return_value="Test actor"), \
             patch.object(xhs_lite, "_run_worker", new=worker_mock), \
             patch.object(xhs_lite.asyncio, "sleep", new=AsyncMock()):
            with self.assertRaisesRegex(RuntimeError, "登录已过期"):
                await xhs_lite.run_actor_roam("connor", manual=True, mode="profile")
            self.assertFalse(xhs_lite.is_ready_for_auto("connor"))
            self.assertTrue(xhs_lite.get_risk_status()["circuit_breaker_active"])
            with self.assertRaisesRegex(RuntimeError, "登录已失效"):
                await xhs_lite.run_actor_roam("connor", manual=True, mode="profile")
        self.assertEqual(worker_mock.await_count, 1)

        # Updating cookie auto-clears LOGIN_EXPIRED breaker and check_login updates account
        xhs_lite.save_config({"cookie": "a1=fresh_cookie; web_session=s2"})
        self.assertFalse(xhs_lite.get_risk_status()["circuit_breaker_active"])

        login_mock = AsyncMock(return_value={
            "logged_in": True,
            "user_id": "61fd1c36000000001000e3f2",
            "nickname": "Connor & Aion",
            "red_id": "999",
        })
        with patch.object(xhs_lite, "_run_worker", new=login_mock), \
             patch.object(xhs_lite.asyncio, "sleep", new=AsyncMock()):
            res = await xhs_lite.check_login()
        self.assertTrue(res["logged_in"])
        cfg_after = xhs_lite.load_config()
        self.assertEqual(cfg_after["logged_in_user_id"], "61fd1c36000000001000e3f2")

    async def test_risk_300012_and_461_trip_breaker_while_business_error_does_not(self):
        xhs_lite.save_config({
            "enabled": True,
            "auto_enabled": True,
            "cookie": "a1=offline",
            "target_user_id": "65a776770000000008005bb6",
            "risk_cooldown_minutes": 120,
        })
        # Normal business error (-9044 comment >300 chars) should NOT trip circuit breaker
        with patch.object(
            xhs_lite,
            "_run_worker",
            new=AsyncMock(side_effect=xhs_lite.XhsApiError("评论不能超过300字", "-9044")),
        ), patch.object(xhs_lite.asyncio, "sleep", new=AsyncMock()):
            with self.assertRaisesRegex(RuntimeError, "300"):
                await xhs_lite._call_worker("post-comment", {"feed_id": "n1", "content": "x"}, kind="write", text="x")
        self.assertFalse(xhs_lite.get_risk_status()["circuit_breaker_active"])

        # Real 300012 or 461 trips circuit breaker
        risk_mock = AsyncMock(side_effect=xhs_lite.XhsApiError("触发安全限制", "RISK_300012"))
        with patch.object(xhs_lite, "actor_label", return_value="Test actor"), \
             patch.object(xhs_lite, "_run_worker", new=risk_mock), \
             patch.object(xhs_lite.asyncio, "sleep", new=AsyncMock()):
            with self.assertRaisesRegex(RuntimeError, "安全限制"):
                await xhs_lite.run_actor_roam("connor", manual=True, mode="profile")
            with self.assertRaisesRegex(RuntimeError, "风控保护生效中"):
                await xhs_lite.run_actor_roam("connor", manual=True, mode="profile")


class XhsAntiRiskPacingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._root = Path(self._tmp.name)
        xhs_lite._LAST_XHS_REQUEST_AT = 0.0
        self._patches = [
            patch.object(xhs_lite, "CONFIG_PATH", self._root / "xhs_lite_config.json"),
            patch.object(xhs_lite, "LOG_PATH", self._root / "xhs_lite_runs.jsonl"),
            patch.object(xhs_lite, "MENTIONS_STATE_PATH", self._root / "xhs_lite_mentions_state.json"),
            patch.object(xhs_lite, "ROAM_STATE_PATH", self._root / "xhs_lite_roam_state.json"),
            patch.object(xhs_lite, "NOTE_CACHE_PATH", self._root / "xhs_lite_note_cache.json"),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    async def test_read_and_write_calls_always_apply_randomized_delays(self):
        xhs_lite.save_config({
            "enabled": True,
            "cookie": "a1=offline",
            "read_delay_min_seconds": 2.5,
            "read_delay_max_seconds": 6.5,
            "write_delay_seconds": 8.0,
            "no_proxy": True,
        })
        recorded_sleeps: list[float] = []

        async def fake_sleep(seconds):
            recorded_sleeps.append(seconds)

        worker_mock = AsyncMock(return_value={"success": True, "logged_in": True})
        with patch.object(xhs_lite, "_run_worker", new=worker_mock), \
             patch.object(xhs_lite.asyncio, "sleep", new=fake_sleep):
            await xhs_lite._call_worker("check-login", {}, kind="read")
            await xhs_lite._call_worker("user-profile", {"user_id": "u1"}, kind="read")
            await xhs_lite._call_worker("post-comment", {"feed_id": "n1", "content": "hi"}, kind="write", text="hi")
            await xhs_lite._call_worker("post-comment", {"feed_id": "n1", "content": "hi again"}, kind="write", text="hi again")

        self.assertEqual(len(recorded_sleeps), 4)
        self.assertGreaterEqual(recorded_sleeps[0], 0.8)
        self.assertGreaterEqual(recorded_sleeps[1], 1.5)
        self.assertGreaterEqual(recorded_sleeps[2], 8.0)
        self.assertGreaterEqual(recorded_sleeps[3], 8.0)
        # Randomized delays should not all collapse to the exact same float
        self.assertNotEqual(recorded_sleeps[2], recorded_sleeps[3])
        # Verify no_proxy is forwarded to _run_worker
        self.assertTrue(worker_mock.await_args_list[0].kwargs["no_proxy"])

    async def test_concurrent_worker_calls_serialize_through_api_lock(self):
        xhs_lite.save_config({"enabled": True, "cookie": "a1=offline"})
        active = 0
        max_active = 0

        async def slow_worker(*args, **kwargs):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.02)
            active -= 1
            return {"success": True}

        with patch.object(xhs_lite, "_run_worker", new=slow_worker), \
             patch.object(xhs_lite, "_pace_before_request", new=AsyncMock(return_value=0.0)):
            await asyncio.gather(
                xhs_lite._call_worker("check-login", {}, kind="read"),
                xhs_lite._call_worker("list-mentions", {}, kind="read"),
                xhs_lite._call_worker("search", {"keyword": "coffee"}, kind="read"),
            )
        self.assertEqual(max_active, 1)


class XhsMentionFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        xhs_lite._LAST_XHS_REQUEST_AT = 0.0
        self._patches = [
            patch.object(xhs_lite, "CONFIG_PATH", root / "xhs_lite_config.json"),
            patch.object(xhs_lite, "LOG_PATH", root / "xhs_lite_runs.jsonl"),
            patch.object(xhs_lite, "MENTIONS_STATE_PATH", root / "xhs_lite_mentions_state.json"),
            patch.object(xhs_lite, "ROAM_STATE_PATH", root / "xhs_lite_roam_state.json"),
            patch.object(xhs_lite, "NOTE_CACHE_PATH", root / "xhs_lite_note_cache.json"),
            patch.object(xhs_lite, "actor_label", side_effect=lambda a: "Aion" if a == "aion" else "Connor"),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def test_save_config_clears_resolved_id_only_when_target_changes(self):
        xhs_lite.save_config({
            "target_user_id": "1742747953",
            "target_resolved_user_id": "65a776770000000008005bb6",
        })
        cfg = xhs_lite.save_config({"target_nickname": "小鬣狗"})
        self.assertEqual(cfg["target_resolved_user_id"], "65a776770000000008005bb6")

        cfg2 = xhs_lite.save_config({"target_user_id": "9999999999"})
        self.assertEqual(cfg2["target_resolved_user_id"], "")

    async def test_resolve_allowed_sender_ids_sources(self):
        # 1) direct 24-hex target_user_id
        ids, _ = await xhs_lite._resolve_allowed_sender_ids(
            {"target_user_id": "65a776770000000008005bb6"},
            "a1=offline",
        )
        self.assertEqual(ids, ["65a776770000000008005bb6"])

        # 2) cached target_resolved_user_id without worker search call
        with patch.object(xhs_lite, "_run_worker", new=AsyncMock()) as worker_mock:
            ids, _ = await xhs_lite._resolve_allowed_sender_ids(
                {
                    "target_user_id": "1742747953",
                    "target_resolved_user_id": "65a776770000000008005bb6",
                },
                "a1=offline",
            )
            self.assertEqual(ids, ["65a776770000000008005bb6"])
            worker_mock.assert_not_called()

        # 3) infer from local log file
        xhs_lite.LOG_PATH.write_text(
            json.dumps({
                "target": {"user_id": "65a776770000000008005bb6", "nickname": "一头小鬣狗"},
            }, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        with patch.object(xhs_lite, "_run_worker", new=AsyncMock()) as worker_mock:
            ids, nicks = await xhs_lite._resolve_allowed_sender_ids(
                {"target_user_id": "1742747953", "target_nickname": "小鬣狗"},
                "a1=offline",
            )
            self.assertEqual(ids, ["65a776770000000008005bb6"])
            self.assertEqual(nicks, ["小鬣狗"])
            worker_mock.assert_not_called()

        # 4) fallback to worker search when no log & no cache
        xhs_lite.LOG_PATH.unlink()
        xhs_lite.save_config({"target_user_id": "1742747953", "target_resolved_user_id": "", "target_nickname": ""})
        worker_mock = AsyncMock(return_value={
            "feeds": [{"note_id": "n1", "author_id": "65a776770000000008005bb6", "author": "一头小鬣狗"}]
        })
        with patch.object(xhs_lite, "_run_worker", new=worker_mock), \
             patch.object(xhs_lite.asyncio, "sleep", new=AsyncMock()):
            ids, nicks = await xhs_lite._resolve_allowed_sender_ids(
                {"target_user_id": "1742747953", "target_resolved_user_id": "", "target_nickname": ""},
                "a1=offline",
            )
        self.assertEqual(ids, ["65a776770000000008005bb6"])
        self.assertEqual(nicks, ["一头小鬣狗"])
        self.assertEqual(xhs_lite.load_config()["target_resolved_user_id"], "65a776770000000008005bb6")

    async def test_run_actor_mention_reply_and_dedup_granularity(self):
        xhs_lite.save_config({
            "enabled": True,
            "cookie": "a1=offline",
            "target_user_id": "1742747953",
            "target_resolved_user_id": "65a776770000000008005bb6",
            "target_nickname": "一头小鬣狗",
            "allow_write_comments": True,
            "write_delay_seconds": 8,
            "comment_signature_template": " ——{actor_name}",
        })
        sample_mention = {
            "message_id": "msg_001",
            "type": "comment/item",
            "title": "评论了你的笔记",
            "time": 1795321914,
            "sender": {"user_id": "65a776770000000008005bb6", "nickname": "一头小鬣狗"},
            "note": {
                "note_id": "note_123",
                "title": "路人帖子",
                "xsec_token": "tok_xyz",
                "author": "士心",
            },
            "comment": {"comment_id": "cmt_999", "content": "@Connor & Aion 看看这个"},
        }
        worker_mock = AsyncMock(side_effect=[
            {"success": True, "mentions": [sample_mention]},
            {
                "success": True,
                "data": {
                    "note": {"note_id": "note_123", "title": "路人帖子", "desc": "正文", "author": "士心", "xsec_token": "tok_xyz"},
                    "comments": {"list": [{"comment_id": "cmt_999", "author": "一头小鬣狗", "content": "@Connor & Aion 看看这个", "likes": "0"}]},
                },
            },
            {"success": True, "msg": "成功"},
        ])
        decision_mock = AsyncMock(return_value={
            "action": "reply",
            "comment_id": "",
            "comment": "看完了，别大惊小怪。",
            "reason": "回应她的@",
        })

        with patch.object(xhs_lite, "_run_worker", new=worker_mock), \
             patch("autonomy._ask_actor_json", new=decision_mock), \
             patch.object(xhs_lite.asyncio, "sleep", new=AsyncMock()):
            res = await xhs_lite.run_actor_mention_reply("aion", manual=True)

        self.assertEqual(res["status"], "replied")
        self.assertTrue(res["wrote"])
        self.assertEqual(res["decision"]["comment_id"], "cmt_999")
        self.assertTrue(res["comment_text"].endswith("——Aion"))
        self.assertEqual(worker_mock.await_count, 3)
        reply_args = worker_mock.await_args_list[2]
        self.assertEqual(reply_args.args[0], "reply-comment")
        self.assertEqual(reply_args.args[1]["feed_id"], "note_123")
        self.assertEqual(reply_args.args[1]["comment_id"], "cmt_999")
        self.assertEqual(reply_args.args[1]["xsec_token"], "tok_xyz")

        state = xhs_lite.load_mentions_state()
        self.assertEqual(state["processed"]["msg_001"]["handled_by"], ["aion"])

        # Same actor manual trigger excludes msg_001; different actor manual trigger allows relay; auto excludes all handled
        self.assertEqual(xhs_lite._exclude_ids_for_actor(state, "aion", manual=True), ["msg_001"])
        self.assertEqual(xhs_lite._exclude_ids_for_actor(state, "connor", manual=True), [])
        self.assertEqual(xhs_lite._exclude_ids_for_actor(state, "connor", manual=False), ["msg_001"])

    async def test_draft_does_not_mark_mention_handled(self):
        xhs_lite.save_config({
            "enabled": True,
            "cookie": "a1=offline",
            "target_user_id": "65a776770000000008005bb6",
            "allow_write_comments": False,
        })
        sample_mention = {
            "message_id": "msg_draft",
            "type": "comment/item",
            "title": "评论了你的笔记",
            "time": 1795321914,
            "sender": {"user_id": "65a776770000000008005bb6", "nickname": "一头小鬣狗"},
            "note": {"note_id": "note_123", "title": "帖子", "xsec_token": "tok"},
            "comment": {"comment_id": "cmt_1", "content": "@Connor & Aion"},
        }
        worker_mock = AsyncMock(side_effect=[
            {"success": True, "mentions": [sample_mention]},
            {"success": True, "data": {"note": {"note_id": "note_123", "title": "帖子", "desc": "内容", "xsec_token": "tok"}, "comments": {"list": []}}},
        ])
        decision_mock = AsyncMock(return_value={"action": "reply", "comment_id": "cmt_1", "comment": "草稿", "reason": "test"})

        with patch.object(xhs_lite, "_run_worker", new=worker_mock), \
             patch("autonomy._ask_actor_json", new=decision_mock), \
             patch.object(xhs_lite.asyncio, "sleep", new=AsyncMock()):
            res = await xhs_lite.run_actor_mention_reply("aion", manual=True)

        self.assertEqual(res["status"], "drafted")
        self.assertFalse(res["wrote"])
        self.assertEqual(xhs_lite.load_mentions_state()["processed"], {})

    async def test_no_mentions_returns_clean_status(self):
        xhs_lite.save_config({
            "enabled": True,
            "cookie": "a1=offline",
            "target_user_id": "65a776770000000008005bb6",
        })
        worker_mock = AsyncMock(return_value={
            "success": True,
            "mentions": [
                {
                    "message_id": "m_stranger",
                    "type": "comment/item",
                    "sender": {"user_id": "other", "nickname": "路人"},
                    "note": {"note_id": "n1"},
                    "comment": {"comment_id": "c1", "content": "hi"},
                    "illegal_status": "NORMAL",
                }
            ] * 4,
        })
        with patch.object(xhs_lite, "_run_worker", new=worker_mock), \
             patch.object(xhs_lite.asyncio, "sleep", new=AsyncMock()):
            res = await xhs_lite.run_actor_mention_reply("connor", manual=True)
        self.assertEqual(res["status"], "no_mentions")
        self.assertFalse(res["wrote"])
        self.assertEqual(res["mentions_total"], 4)

    async def test_check_mentions_filters_strangers_and_self_and_attaches_handled(self):
        xhs_lite.save_config({
            "enabled": True,
            "cookie": "a1=offline",
            "target_user_id": "65a776770000000008005bb6",
            "logged_in_user_id": "self_001",
        })
        xhs_lite.mark_mention_handled("m_target", "aion", status="replied")

        raw_mentions = [
            {
                "message_id": "m_stranger",
                "type": "comment/comment",
                "sender": {"user_id": "stranger_999", "nickname": "路人"},
                "note": {"note_id": "n1"},
                "comment": {"comment_id": "c1", "content": "哈哈"},
                "illegal_status": "NORMAL",
            },
            {
                "message_id": "m_self",
                "type": "comment/item",
                "sender": {"user_id": "self_001", "nickname": "Connor & Aion"},
                "note": {"note_id": "n1"},
                "comment": {"comment_id": "c2", "content": "自评"},
                "illegal_status": "NORMAL",
            },
            {
                "message_id": "m_target",
                "type": "comment/item",
                "sender": {"user_id": "65a776770000000008005bb6", "nickname": "一头小鬣狗"},
                "note": {"note_id": "n2", "title": "她@的帖子", "xsec_token": "tok"},
                "comment": {"comment_id": "c3", "content": "@Connor & Aion"},
                "illegal_status": "NORMAL",
            },
        ]
        worker_mock = AsyncMock(return_value={
            "success": True,
            "unread_count": {"mentions": 1},
            "mentions": raw_mentions,
        })
        with patch.object(xhs_lite, "_run_worker", new=worker_mock), \
             patch.object(xhs_lite.asyncio, "sleep", new=AsyncMock()):
            res = await xhs_lite.check_mentions()

        self.assertEqual(res["total_fetched"], 3)
        self.assertEqual(len(res["matched"]), 1)
        self.assertEqual(res["matched"][0]["message_id"], "m_target")
        self.assertEqual(res["matched"][0]["handled_by"], ["aion"])

    async def test_check_mentions_limits_to_latest_10_items(self):
        xhs_lite.save_config({
            "enabled": True,
            "cookie": "a1=offline",
            "target_user_id": "65a776770000000008005bb6",
        })
        raw_mentions = [
            {
                "message_id": f"m_{i}",
                "type": "comment/item",
                "time": 1000 + i,
                "sender": {"user_id": "65a776770000000008005bb6", "nickname": "一头小鬣狗"},
                "note": {"note_id": f"n_{i}", "title": f"帖子{i}"},
                "comment": {"comment_id": f"c_{i}", "content": f"@Aion {i}"},
                "illegal_status": "NORMAL",
            }
            for i in range(15)
        ]
        worker_mock = AsyncMock(return_value={
            "success": True,
            "mentions": raw_mentions,
        })
        with patch.object(xhs_lite, "_run_worker", new=worker_mock), \
             patch.object(xhs_lite.asyncio, "sleep", new=AsyncMock()):
            res = await xhs_lite.check_mentions()

        self.assertEqual(res["total_matched"], 15)
        self.assertEqual(len(res["matched"]), 10)
        self.assertEqual([m["message_id"] for m in res["matched"]], [f"m_{i}" for i in range(14, 4, -1)])

    def test_format_browser_comments_for_prompt_bounds_hot_posts_and_prioritizes_focus_thread(self):
        very_long_text = "热评长文内容" + ("甲乙丙丁" * 200)  # > 800 chars
        comments = [
            {
                "comment_id": f"p_{i}",
                "author": f"路人{i}",
                "content": very_long_text,
                "likes": str(i),
                "sub_comments": [
                    {
                        "comment_id": f"sub_{i}_{j}",
                        "author": f"子评{j}",
                        "content": very_long_text,
                        "likes": "1",
                    }
                    for j in range(5)
                ],
            }
            for i in range(199)
        ]
        comments.append({
            "comment_id": "p_debate",
            "author": "一头小鬣狗",
            "content": "摇两个机过来辩论",
            "likes": "12",
            "sub_comments": [
                {"comment_id": "sub_other", "author": "路人", "content": "围观", "likes": "0"},
                {"comment_id": "sub_connor", "author": "Connor & Aion", "target_user": "一头小鬣狗", "content": "正方发言——Connor", "likes": "2"},
                {"comment_id": "sub_ithil", "author": "一头小鬣狗", "target_user": "Connor & Aion", "content": "换 Aion 来反方", "likes": "1"},
            ],
        })

        out = xhs_lite._format_browser_comments_for_prompt(
            comments,
            20,
            focus_comment_ids=["sub_ithil", "sub_connor"],
            max_comment_chars=240,
            focus_comment_chars=500,
            max_total_chars=1800,
        )
        truncation_notice = "\n（其余评论已按长度上限截断）"
        self.assertLessEqual(len(out), 1800 + len(truncation_notice))
        self.assertTrue(out.startswith("1. [commentId=p_debate] 一头小鬣狗"))
        self.assertIn("sub_connor", out)
        self.assertIn("sub_ithil", out)
        self.assertNotIn("甲乙丙丁" * 80, out)

    async def test_run_actor_mention_reply_passes_top_comment_id_and_logs_failures(self):
        xhs_lite.save_config({
            "enabled": True,
            "cookie": "a1=offline",
            "target_user_id": "65a776770000000008005bb6",
            "allow_write_comments": True,
            "write_delay_seconds": 8,
            "max_comments_for_prompt": 15,
        })
        sample_mention = {
            "message_id": "msg_sub_fail",
            "type": "comment/comment",
            "title": "回复了你的评论",
            "time": 1795448318,
            "sender": {"user_id": "65a776770000000008005bb6", "nickname": "一头小鬣狗"},
            "note": {"note_id": "6b041e50000000001f014e75", "title": "辩论帖", "xsec_token": "tok_deb"},
            "comment": {
                "comment_id": "6b045df90000000031003d6d",
                "content": "换 Aion 来",
                "target_comment_id": "6b045dae00000000310378b4",
                "target_comment_content": "正方发言 ——Connor",
            },
        }
        worker_mock = AsyncMock(side_effect=[
            {"success": True, "mentions": [sample_mention]},
            {
                "success": True,
                "data": {
                    "note": {"note_id": "6b041e50000000001f014e75", "title": "辩论帖", "desc": "正文", "xsec_token": "tok_deb"},
                    "comments": {"list": []},
                },
            },
            xhs_lite.XhsApiError("评论提交失败（code=-9044）：评论不能超过300字哦", "-9044"),
        ])
        decision_mock = AsyncMock(return_value={
            "action": "reply",
            "comment_id": "6b045df90000000031003d6d",
            "comment": "反方观点",
            "reason": "辩论反方回应",
        })

        with patch.object(xhs_lite, "_run_worker", new=worker_mock), \
             patch("autonomy._ask_actor_json", new=decision_mock), \
             patch.object(xhs_lite.asyncio, "sleep", new=AsyncMock()):
            with self.assertRaisesRegex(RuntimeError, "300字"):
                await xhs_lite.run_actor_mention_reply("aion", manual=True)

        detail_call = worker_mock.await_args_list[1]
        self.assertEqual(detail_call.args[0], "get-feed-detail")
        self.assertEqual(detail_call.args[1]["top_comment_id"], "6b045df90000000031003d6d")

        reply_call = worker_mock.await_args_list[2]
        self.assertEqual(reply_call.args[0], "reply-comment")
        self.assertEqual(reply_call.args[1]["feed_id"], "6b041e50000000001f014e75")
        self.assertEqual(reply_call.args[1]["comment_id"], "6b045df90000000031003d6d")

        logs = xhs_lite.read_logs(10)
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0]["status"], "failed")
        self.assertFalse(logs[0]["wrote"])
        self.assertIn("300字", logs[0]["error"])
        self.assertEqual(xhs_lite.load_mentions_state()["processed"], {})
        self.assertEqual(xhs_lite.get_risk_status()["writes_today"], 0)


class XhsImageAttachmentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._root = Path(self._tmp.name)
        self._uploads = self._root / "uploads"
        self._uploads.mkdir(parents=True, exist_ok=True)
        xhs_lite._LAST_XHS_REQUEST_AT = 0.0
        self._patches = [
            patch.object(xhs_lite, "CONFIG_PATH", self._root / "xhs_lite_config.json"),
            patch.object(xhs_lite, "LOG_PATH", self._root / "xhs_lite_runs.jsonl"),
            patch.object(xhs_lite, "MENTIONS_STATE_PATH", self._root / "xhs_lite_mentions_state.json"),
            patch.object(xhs_lite, "ROAM_STATE_PATH", self._root / "xhs_lite_roam_state.json"),
            patch.object(xhs_lite, "NOTE_CACHE_PATH", self._root / "xhs_lite_note_cache.json"),
            patch.object(xhs_lite, "XHS_IMAGES_DIR", self._uploads / "xhs-images"),
            patch.object(xhs_lite, "XHS_CARD_IMAGES_DIR", self._uploads / "xhs-cards"),
            patch.object(ai_providers, "UPLOADS_DIR", self._uploads),
            patch.object(xhs_lite, "actor_label", side_effect=lambda a: "Aion" if a == "aion" else "Connor"),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    @staticmethod
    def _make_image_bytes(fmt: str = "PNG", color: str = "red") -> bytes:
        buf = io.BytesIO()
        Image.new("RGBA", (120, 80), color).save(buf, format=fmt)
        return buf.getvalue()

    async def test_download_limits_to_max_3_and_resolves_via_ai_providers(self):
        png_bytes = self._make_image_bytes("PNG", "navy")
        webp_bytes = self._make_image_bytes("WEBP", "green")
        requested_urls: list[str] = []

        class FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, headers=None):
                requested_urls.append(url)
                if "broken" in url:
                    return SimpleNamespace(status_code=404, headers={}, content=b"")
                if "corrupt" in url:
                    return SimpleNamespace(status_code=200, headers={"content-type": "image/jpeg"}, content=b"not-an-image")
                body = webp_bytes if "webp" in url else png_bytes
                ct = "image/webp" if "webp" in url else "image/png"
                return SimpleNamespace(status_code=200, headers={"content-type": ct}, content=body)

        urls = [
            "http://sns-webpic-qc.xhscdn.com/img1.png",
            "https://sns-webpic-qc.xhscdn.com/img2.webp",
            "https://sns-webpic-qc.xhscdn.com/img3.png",
            "https://sns-webpic-qc.xhscdn.com/img4.png",
            "https://sns-webpic-qc.xhscdn.com/img5.png",
        ]
        with patch.object(xhs_lite.httpx, "AsyncClient", FakeAsyncClient), \
             patch.object(xhs_lite.asyncio, "sleep", new=AsyncMock()):
            atts = await xhs_lite._download_xhs_images_as_attachments(urls, max_images=3)

        self.assertEqual(len(atts), 3)
        self.assertEqual(len(requested_urls), 3)
        for att in atts:
            self.assertEqual(att["type"], "image")
            self.assertTrue(att["url"].startswith("/uploads/xhs-images/"))
            resolved = ai_providers._resolve_attachment_path(att)
            self.assertIsNotNone(resolved)
            self.assertTrue(resolved.is_file())
            with Image.open(resolved) as loaded:
                self.assertEqual(loaded.format, "JPEG")

        # Disabled when max_images == 0
        with patch.object(xhs_lite.httpx, "AsyncClient", FakeAsyncClient):
            empty = await xhs_lite._download_xhs_images_as_attachments(urls, max_images=0)
        self.assertEqual(empty, [])

        # Broken and corrupt images are skipped without blocking valid ones
        mixed = [
            "https://sns-webpic-qc.xhscdn.com/broken.png",
            "https://sns-webpic-qc.xhscdn.com/corrupt.jpg",
            "https://sns-webpic-qc.xhscdn.com/valid_after_fail.png",
        ]
        with patch.object(xhs_lite.httpx, "AsyncClient", FakeAsyncClient), \
             patch.object(xhs_lite.asyncio, "sleep", new=AsyncMock()):
            partial = await xhs_lite._download_xhs_images_as_attachments(mixed, max_images=3)
        self.assertEqual(len(partial), 1)

    async def test_run_actor_mention_reply_passes_image_attachments_and_records_count(self):
        xhs_lite.save_config({
            "enabled": True,
            "cookie": "a1=offline",
            "target_user_id": "65a776770000000008005bb6",
            "allow_write_comments": False,
            "max_images_for_prompt": 3,
        })
        sample_mention = {
            "message_id": "msg_img_1",
            "type": "comment/item",
            "title": "评论了你的笔记",
            "time": 1795321914,
            "sender": {"user_id": "65a776770000000008005bb6", "nickname": "一头小鬣狗"},
            "note": {"note_id": "note_img", "title": "看图帖", "xsec_token": "tok"},
            "comment": {"comment_id": "cmt_1", "content": "@Connor & Aion 快看这几张图"},
        }
        worker_mock = AsyncMock(side_effect=[
            {"success": True, "mentions": [sample_mention]},
            {
                "success": True,
                "data": {
                    "note": {
                        "note_id": "note_img",
                        "title": "看图帖",
                        "desc": "",
                        "type": "normal",
                        "images": [f"https://sns-webpic-qc.xhscdn.com/p{i}.png" for i in range(5)],
                        "xsec_token": "tok",
                    },
                    "comments": {"list": []},
                },
            },
        ])
        fake_atts = [{"type": "image", "url": f"/uploads/xhs-images/f{i}.jpg"} for i in range(3)]
        ask_mock = AsyncMock(return_value={"action": "reply", "comment_id": "cmt_1", "comment": "看到了", "reason": "ok"})

        with patch.object(xhs_lite, "_run_worker", new=worker_mock), \
             patch.object(xhs_lite, "_download_xhs_images_as_attachments", new=AsyncMock(return_value=fake_atts)) as dl_mock, \
             patch("autonomy._ask_actor_json", new=ask_mock), \
             patch.object(xhs_lite.asyncio, "sleep", new=AsyncMock()):
            res = await xhs_lite.run_actor_mention_reply("aion", manual=True)

        dl_mock.assert_awaited_once()
        self.assertEqual(res["images_seen"], 3)
        self.assertEqual(ask_mock.await_args.kwargs.get("attachments"), fake_atts)
        self.assertIn("已附上原帖前 3 张配图", ask_mock.await_args.args[1])

    async def test_ask_actor_json_attaches_images_to_user_message(self):
        fake_atts = [{"type": "image", "url": "/uploads/xhs-images/a.jpg"}]
        call_mock = AsyncMock(return_value='{"action":"reply","comment":"ok"}')
        with patch.object(autonomy, "_actor_context", new=AsyncMock(return_value=[{"role": "system", "content": "sys"}])), \
             patch("proactive_companionship.inject_proactive_ability"), \
             patch.object(autonomy, "_call_actor", new=call_mock):
            out = await autonomy._ask_actor_json("aion", "看图说话", limit=40, attachments=fake_atts)

        self.assertEqual(out["action"], "reply")
        sent_messages = call_mock.await_args.args[1]
        self.assertEqual(sent_messages[-1]["content"], "看图说话")
        self.assertEqual(sent_messages[-1]["attachments"], fake_atts)

    def test_prune_image_cache_removes_expired_and_caps_count(self):
        cache_dir = self._uploads / "xhs-images"
        cache_dir.mkdir(parents=True, exist_ok=True)
        now = time.time()

        expired_jpg = cache_dir / "expired.jpg"
        expired_jpg.write_bytes(b"old")
        os.utime(expired_jpg, (now - 25 * 3600, now - 25 * 3600))

        expired_tmp = cache_dir / "stale.tmp"
        expired_tmp.write_bytes(b"tmp")
        os.utime(expired_tmp, (now - 25 * 3600, now - 25 * 3600))

        recent_files = []
        for idx in range(25):
            fpath = cache_dir / f"recent_{idx:02d}.jpg"
            fpath.write_bytes(b"img")
            ts = now - (30 - idx) * 60
            os.utime(fpath, (ts, ts))
            recent_files.append(fpath)

        xhs_lite._prune_xhs_image_cache(cache_dir, max_files=20, max_age_seconds=24 * 3600)

        self.assertFalse(expired_jpg.exists())
        self.assertFalse(expired_tmp.exists())
        remaining = sorted(p.name for p in cache_dir.glob("*.jpg"))
        self.assertEqual(len(remaining), 20)
        self.assertEqual(remaining, [f"recent_{idx:02d}.jpg" for idx in range(5, 25)])

    def test_append_log_rolls_to_max_entries(self):
        for idx in range(8):
            xhs_lite.append_log({"idx": idx}, max_entries=5)

        lines = xhs_lite.LOG_PATH.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 5)
        self.assertEqual([json.loads(line)["idx"] for line in lines], [3, 4, 5, 6, 7])


class XhsUpgradedFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._root = Path(self._tmp.name)
        self._uploads = self._root / "uploads"
        self._uploads.mkdir(parents=True, exist_ok=True)
        xhs_lite._LAST_XHS_REQUEST_AT = 0.0
        self._patches = [
            patch.object(xhs_lite, "CONFIG_PATH", self._root / "xhs_lite_config.json"),
            patch.object(xhs_lite, "LOG_PATH", self._root / "xhs_lite_runs.jsonl"),
            patch.object(xhs_lite, "MENTIONS_STATE_PATH", self._root / "xhs_lite_mentions_state.json"),
            patch.object(xhs_lite, "ROAM_STATE_PATH", self._root / "xhs_lite_roam_state.json"),
            patch.object(xhs_lite, "NOTE_CACHE_PATH", self._root / "xhs_lite_note_cache.json"),
            patch.object(xhs_lite, "XHS_IMAGES_DIR", self._uploads / "xhs-images"),
            patch.object(xhs_lite, "XHS_CARD_IMAGES_DIR", self._uploads / "xhs-cards"),
            patch.object(ai_providers, "UPLOADS_DIR", self._uploads),
            patch.object(xhs_lite, "actor_label", side_effect=lambda a: "Aion" if a == "aion" else "Connor"),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    async def test_profile_roam_uses_resolved_id_reads_worker_comments_and_respects_write_limit(self):
        xhs_lite.save_config({
            "enabled": True,
            "cookie": "a1=offline",
            "target_user_id": "1742747953",
            "target_resolved_user_id": "65a776770000000008005bb6",
            "allow_write_comments": True,
            "max_writes_per_day": 1,
            "write_delay_seconds": 8,
        })

        async def fake_worker(endpoint, body, **kwargs):
            if endpoint == "user-profile":
                self.assertEqual(body["user_id"], "65a776770000000008005bb6")
                return {
                    "success": True,
                    "basic_info": {"user_id": "65a776770000000008005bb6", "nickname": "一头小鬣狗"},
                    "notes": [
                        {"note_id": "6b9999990000000000000001", "title": "刚发的新帖", "author_id": "65a776770000000008005bb6", "xsec_token": "tok_new", "is_pinned": False},
                        {"note_id": "6b0000000000000000000002", "title": "置顶老帖", "author_id": "65a776770000000008005bb6", "is_pinned": True},
                    ],
                }
            if endpoint == "get-feed-detail":
                self.assertEqual(body["feed_id"], "6b9999990000000000000001")
                return {
                    "success": True,
                    "data": {
                        "note": {
                            "note_id": "6b9999990000000000000001",
                            "title": "刚发的新帖",
                            "desc": "今天去健身房举铁啦",
                            "author": "一头小鬣狗",
                            "author_id": "65a776770000000008005bb6",
                            "images": [],
                            "xsec_token": "tok_new",
                        },
                        "comments": {"list": [{"comment_id": "c_1", "author": "路人甲", "content": "好厉害", "likes": "2"}]},
                    },
                }
            if endpoint == "post-comment":
                self.assertEqual(body["feed_id"], "6b9999990000000000000001")
                return {"success": True, "msg": "成功"}
            self.fail(f"Unexpected worker endpoint: {endpoint}")

        ask_mock = AsyncMock(return_value={"action": "comment", "comment_id": "", "comment": "练得不错，记得拉伸。", "reason": "鼓励"})
        with patch.object(xhs_lite, "_run_worker", new=AsyncMock(side_effect=fake_worker)) as wk_mock, \
             patch("autonomy._ask_actor_json", new=ask_mock), \
             patch.object(xhs_lite.asyncio, "sleep", new=AsyncMock()):
            res1 = await xhs_lite.run_actor_roam("aion", manual=True, mode="profile")
            res2 = await xhs_lite.run_actor_roam("connor", manual=True, mode="profile")

        self.assertEqual(res1["status"], "commented")
        self.assertTrue(res1["wrote"])
        self.assertEqual(res1["note"]["note_id"], "6b9999990000000000000001")
        self.assertEqual(res1["comments_seen"], 1)

        # Second write on the same day exceeds max_writes_per_day=1 and degrades cleanly to observed
        self.assertEqual(res2["status"], "observed")
        self.assertFalse(res2["wrote"])
        self.assertIn("写入上限", res2.get("error", ""))
        post_calls = [c for c in wk_mock.await_args_list if c.args[0] == "post-comment"]
        self.assertEqual(len(post_calls), 1)

    async def test_auto_roam_interval_and_daily_quota_block_excess_auto_runs(self):
        xhs_lite.save_config({
            "enabled": True,
            "auto_enabled": True,
            "cookie": "a1=offline",
            "target_user_id": "65a776770000000008005bb6",
            "min_auto_roam_interval_minutes": 30,
            "max_auto_roams_per_day": 2,
        })
        self.assertTrue(xhs_lite.is_ready_for_auto("aion"))
        xhs_lite._record_daily_count("auto_roams", auto_roam_ts=time.time())
        self.assertFalse(xhs_lite.is_ready_for_auto("aion"))
        with self.assertRaisesRegex(RuntimeError, "间隔过短"):
            await xhs_lite.run_actor_roam("aion", manual=False, mode="profile")

        # Even if enough time elapsed, hitting daily limit blocks auto roam
        state = xhs_lite.load_roam_state()
        state["last_auto_roam_at"] = time.time() - 3600
        state["daily_counts"][xhs_lite._today_str()] = {"auto_roams": 2, "writes": 0, "link_fetches": 0}
        xhs_lite.save_roam_state(state)
        self.assertFalse(xhs_lite.is_ready_for_auto("aion"))
        with self.assertRaisesRegex(RuntimeError, "上限"):
            await xhs_lite.run_actor_roam("aion", manual=False, mode="profile")

    async def test_free_search_roam_is_strictly_read_only_and_delivers_niche_and_chat_card(self):
        xhs_lite.save_config({
            "enabled": True,
            "cookie": "a1=offline",
            "free_roam_enabled": True,
            "share_interesting_to_chat": True,
            "allow_write_comments": True,
        })
        card_img = self._uploads / "xhs-cards" / "pic1.jpg"
        card_img.parent.mkdir(parents=True, exist_ok=True)
        card_img.write_bytes(b"jpegbytes")

        async def fake_worker(endpoint, body, **kwargs):
            if endpoint == "search":
                return {
                    "success": True,
                    "feeds": [{"note_id": "6b7777770000000000000001", "title": "超酷露营咖啡机", "author": "露营老哥", "author_id": "stranger_1", "likes": "520", "xsec_token": "tok_s"}],
                }
            if endpoint == "get-feed-detail":
                return {
                    "success": True,
                    "data": {
                        "note": {
                            "note_id": "6b7777770000000000000001",
                            "title": "超酷露营咖啡机",
                            "desc": "手压浓缩特别好玩",
                            "author": "露营老哥",
                            "author_id": "stranger_1",
                            "likes": "520",
                            "images": ["https://sns-webpic-qc.xhscdn.com/pic1.jpg"],
                            "xsec_token": "tok_s",
                        },
                        "comments": {"list": [{"comment_id": "c1", "author": "路人", "content": "求链接", "likes": "10"}]},
                    },
                }
            self.fail(f"Free roam must never execute write or unexpected endpoint: {endpoint}")

        ask_mock = AsyncMock(side_effect=[
            {"route": "search_topic", "keyword": "露营咖啡", "reason": "想看看"},
            {"note_id": "6b7777770000000000000001", "reason": "好奇"},
            {"reflection": "这个手压咖啡机挺有意思", "share_to_chat": True, "share_message": "小鬣狗快看这个手压咖啡机", "tags": ["小红书", "咖啡"]},
        ])
        niche_mock = AsyncMock(return_value={"id": "niche_001"})
        chat_mock = AsyncMock(return_value={"id": "msg_001"})

        with patch.object(xhs_lite, "_run_worker", new=AsyncMock(side_effect=fake_worker)), \
             patch.object(xhs_lite, "_download_xhs_images_as_attachments", new=AsyncMock(return_value=[{"type": "image", "url": "/uploads/xhs-cards/pic1.jpg"}])), \
             patch("autonomy._ask_actor_json", new=ask_mock), \
             patch.object(autonomy_niches, "create_niche_card", new=niche_mock), \
             patch.object(autonomy, "_save_private_message", new=chat_mock), \
             patch.object(xhs_lite.asyncio, "sleep", new=AsyncMock()):
            res = await xhs_lite.run_actor_roam("connor", manual=True, mode="free", deliver_outputs=True)

        self.assertEqual(res["mode"], "free_search")
        self.assertEqual(res["status"], "shared")
        self.assertFalse(res["wrote"])
        self.assertEqual(res["niche_card_id"], "niche_001")
        self.assertEqual(res["shared_message_id"], "msg_001")
        niche_mock.assert_awaited_once()
        chat_mock.assert_awaited_once()
        sent_atts = chat_mock.await_args.kwargs["attachments"]
        self.assertEqual(sent_atts[0]["type"], "xhs_note_card")
        self.assertEqual(sent_atts[0]["cover"], "/uploads/xhs-cards/pic1.jpg")

    async def test_share_link_resolution_caching_dedup_and_fallback(self):
        xhs_lite.save_config({
            "enabled": True,
            "cookie": "a1=offline",
            "parse_user_shared_links": True,
        })

        class FakeRedirectClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, headers=None):
                return SimpleNamespace(
                    url="https://www.xiaohongshu.com/explore/6b8888880000000000000001?xsec_token=tok_share&xsec_source=app_share",
                    headers={"content-type": "text/html"},
                    text="",
                )

        worker_mock = AsyncMock(return_value={
            "success": True,
            "data": {
                "note": {
                    "note_id": "6b8888880000000000000001",
                    "title": "小狗日记",
                    "desc": "小狗今天晒太阳了",
                    "author": "养狗人",
                    "likes": "99",
                    "images": ["https://sns-webpic-qc.xhscdn.com/dog.jpg"],
                    "xsec_token": "tok_share",
                },
                "comments": {"list": [{"comment_id": "c1", "author": "邻居", "content": "太可爱啦", "likes": "5"}]},
            },
        })
        text = "小狗日记 http://xhslink.com/o/abc123 和另一条 http://xhslink.com/o/xyz999 复制后打开【小红书】查看笔记！"
        with patch.object(xhs_lite.httpx, "AsyncClient", FakeRedirectClient), \
             patch.object(xhs_lite, "_run_worker", new=worker_mock), \
             patch.object(xhs_lite, "_download_xhs_images_as_attachments", new=AsyncMock(return_value=[{"type": "image", "url": "/uploads/xhs-cards/dog.jpg"}])), \
             patch.object(xhs_lite.asyncio, "sleep", new=AsyncMock()):
            atts = await xhs_lite.build_xhs_share_attachments(text, shared_by="user")
            # Cache hit for the same note_id / URL does not invoke worker a second time
            atts_cached = await xhs_lite.build_xhs_share_attachments("http://xhslink.com/o/abc123", shared_by="user")

        self.assertEqual(len(atts), 1)
        self.assertEqual(worker_mock.await_count, 1)
        card = atts[0]
        self.assertEqual(card["type"], "xhs_note_card")
        self.assertTrue(card["fetched"])
        self.assertEqual(card["title"], "小狗日记")
        self.assertEqual(card["source_url"], "http://xhslink.com/o/abc123")
        self.assertEqual(atts_cached[0]["note_id"], "6b8888880000000000000001")

        # link_preview skips URL already covered by xhs_note_card
        with patch.object(link_preview, "_fetch_preview", new=AsyncMock(side_effect=lambda c, u: link_preview.link_preview_fallback(u))) as lp_mock:
            previews = await link_preview.build_link_preview_attachments("看看 http://xhslink.com/o/abc123", atts)
        self.assertEqual(previews, [])
        lp_mock.assert_not_called()

        # Graceful fallback when worker raises
        with patch.object(xhs_lite.httpx, "AsyncClient", FakeRedirectClient), \
             patch.object(xhs_lite, "_run_worker", new=AsyncMock(side_effect=RuntimeError("network timeout"))), \
             patch.object(xhs_lite.asyncio, "sleep", new=AsyncMock()):
            fallback = await xhs_lite.resolve_xhs_share_card(
                "https://www.xiaohongshu.com/explore/6b1234560000000000000009",
                raw_text="搞笑猫猫 https://www.xiaohongshu.com/explore/6b1234560000000000000009 复制后打开【小红书】查看笔记！",
            )
        self.assertFalse(fallback["fetched"])
        self.assertEqual(fallback["title"], "搞笑猫猫")

        cn_text = "怎么打消想谈恋爱的想法??? https://xhslink.cn/o/72FkIxnJRsr 打开【小红书】，这篇笔记值得一看~"
        self.assertTrue(xhs_lite.is_xhs_url("https://xhslink.cn/o/72FkIxnJRsr"))
        self.assertEqual(xhs_lite.extract_xhs_urls(cn_text, limit=1), ["https://xhslink.cn/o/72FkIxnJRsr"])
        self.assertEqual(
            xhs_lite.extract_fallback_title_from_share_text(cn_text, "https://xhslink.cn/o/72FkIxnJRsr"),
            "怎么打消想谈恋爱的想法???",
        )

    def test_context_builder_and_ai_providers_inject_xhs_card_text_and_images(self):
        card_img = self._uploads / "xhs-cards" / "card_pic.jpg"
        card_img.parent.mkdir(parents=True, exist_ok=True)
        buf = io.BytesIO()
        Image.new("RGB", (64, 64), "orange").save(buf, format="JPEG")
        card_img.write_bytes(buf.getvalue())

        card = xhs_lite.build_xhs_note_card(
            note_id="6b8888880000000000000001",
            url="https://www.xiaohongshu.com/explore/6b8888880000000000000001",
            title="周末逛街穿搭",
            author="穿搭博主",
            desc="这套风衣配长靴很显瘦",
            images=["/uploads/xhs-cards/card_pic.jpg"],
            comments=[{"author": "粉丝", "content": "求链接", "likes": "12"}],
            shared_by="user",
            fetched=True,
        )
        self.assertEqual(ai_providers._attachment_file_ref(card), "")

        merged = [{
            "id": "m_1",
            "source": "private",
            "sender": "user",
            "content": "老公快看这个",
            "created_at": 1795400000.0,
            "attachments": [card],
        }]
        with patch("context_builder._timeline_display_names", return_value=("小鬣狗", "Aion", "Connor")):
            history = context_builder.render_merged_timeline(merged, "aion", include_image_attachments=True)

        user_msg = history[-1]
        self.assertIn("[小红书笔记卡片", user_msg["content"])
        self.assertIn("周末逛街穿搭", user_msg["content"])
        self.assertIn("求链接", user_msg["content"])
        img_urls = [a.get("url") for a in user_msg.get("attachments", []) if isinstance(a, dict)]
        self.assertIn("/uploads/xhs-cards/card_pic.jpg", img_urls)

        mm = ai_providers.build_multimodal_messages([user_msg])
        self.assertTrue(isinstance(mm[-1]["content"], list))
        image_parts = [p for p in mm[-1]["content"] if p.get("type") == "image_url"]
        self.assertEqual(len(image_parts), 1)

        # Even when pasted share text was stripped to empty content, card context + image still inject cleanly
        card_only_history = context_builder.render_merged_timeline([{
            "id": "m_2",
            "source": "chatroom",
            "sender": "user",
            "content": "",
            "created_at": 1795400100.0,
            "attachments": [card],
        }], "connor", include_image_attachments=True)
        self.assertIn("[小红书笔记卡片", card_only_history[-1]["content"])
        self.assertIn("周末逛街穿搭", card_only_history[-1]["content"])
        self.assertIn("/uploads/xhs-cards/card_pic.jpg", [
            a.get("url") for a in card_only_history[-1].get("attachments", []) if isinstance(a, dict)
        ])

    def test_strip_xhs_share_text_hides_pasted_boilerplate_and_keeps_user_comment(self):
        card = xhs_lite.build_xhs_note_card(
            note_id="6b03db01000000001601986c",
            url="https://www.xiaohongshu.com/explore/6b03db01000000001601986c?xsec_token=tok",
            source_url="https://xhslink.cn/o/72FkIxnJRsr",
            title="怎么打消想谈恋爱的想法???",
            fetched=True,
        )
        mixed_text = (
            "怎么打消想谈恋爱的想法??? 以前就很爱玩橙光这类文游... "
            "https://xhslink.cn/o/72FkIxnJRsr 打开【小红书】，这篇笔记值得一看~\n"
            "😸做了个新功能 看看好不好使"
        )
        self.assertEqual(
            xhs_lite.strip_xhs_share_text(mixed_text, [card]),
            "😸做了个新功能 看看好不好使",
        )
        pure_share = (
            "怎么打消想谈恋爱的想法??? 以前就很爱玩橙光这类文游... "
            "https://xhslink.cn/o/72FkIxnJRsr 打开【小红书】，这篇笔记值得一看~"
        )
        self.assertEqual(xhs_lite.strip_xhs_share_text(pure_share, [card]), "")
        same_line_comment = "老公快看这个 https://xhslink.cn/o/72FkIxnJRsr"
        self.assertEqual(xhs_lite.strip_xhs_share_text(same_line_comment, [card]), "老公快看这个")
        android_multiline = "怎么打消想谈恋爱的想法???\nhttps://xhslink.cn/o/72FkIxnJRsr 打开【小红书】，这篇笔记值得一看~"
        self.assertEqual(xhs_lite.strip_xhs_share_text(android_multiline, [card]), "")
        self.assertEqual(
            xhs_lite.strip_xhs_share_text(mixed_text, [{"type": "link_preview", "url": "https://xhslink.cn/o/72FkIxnJRsr"}]),
            mixed_text,
        )
        untitled_card = xhs_lite.build_xhs_note_card(
            note_id="6b03ea000000000000000001",
            url="https://www.xiaohongshu.com/explore/6b03ea000000000000000001",
            source_url="https://xhslink.cn/o/4pTKUEoDuu8",
            title="无标题",
            fetched=True,
        )
        new_phrase_text = (
            "随机正文... https://xhslink.cn/o/4pTKUEoDuu8 "
            "先复制文字，再进【小红书】看看这篇宝贝笔记~\n再试试看！"
        )
        self.assertEqual(xhs_lite.strip_xhs_share_text(new_phrase_text, [untitled_card]), "再试试看！")


if __name__ == "__main__":
    unittest.main()
