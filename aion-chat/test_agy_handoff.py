import asyncio
from datetime import datetime, timedelta
import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent))

import agy_handoff
import autonomy
import autonomy_state
import capabilities
import context_builder
import safe_live_stream
import tts
from routes import agy_handoff as agy_handoff_routes
from routes import autonomy as autonomy_routes


SIDECAR_SOURCE_DIR = Path(__file__).resolve().parent / "sidecars" / "aionshome-agy-bridge"
BRIDGE_DAEMON_PATH = SIDECAR_SOURCE_DIR / "bridge_daemon.py"
INSTALL_SIDECAR_PATH = SIDECAR_SOURCE_DIR / "install_sidecar.py"
LIVE_SIDECAR_CONFIG_PATH = (
    Path.home() / ".gemini" / "config" / "sidecars" / "aionshome-agy-bridge" / "sidecar.json"
)


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def _load_bridge_daemon():
    return _load_module("bridge_daemon_under_test", BRIDGE_DAEMON_PATH)


def _load_install_sidecar():
    return _load_module("install_sidecar_under_test", INSTALL_SIDECAR_PATH)


class AgyHandoffTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmpdir.name)
        self.db_path = self.tmp_path / "agy_handoff.sqlite3"
        self.uploads_dir = self.tmp_path / "uploads"
        self.orig_db_path = agy_handoff.agy_handoff_mgr._db_path
        self.orig_uploads_dir = agy_handoff.agy_handoff_mgr._uploads_dir
        agy_handoff.agy_handoff_mgr.configure(
            db_path=self.db_path,
            uploads_dir=self.uploads_dir,
        )
        agy_handoff.agy_handoff_mgr.record_bridge_heartbeat()
        self.orig_settings = dict(capabilities.SETTINGS)
        self.save_patch = patch.object(capabilities, "save_settings", lambda s: None)
        self.save_patch.start()
        capabilities.SETTINGS.setdefault("ai_prompt_capabilities", {})
        capabilities.set_capability_enabled(agy_handoff.CAPABILITY_KEY, True)

    def tearDown(self):
        self.save_patch.stop()
        agy_handoff.agy_handoff_mgr.reset_bridge_heartbeat()
        agy_handoff.agy_handoff_mgr.configure(
            db_path=self.orig_db_path,
            uploads_dir=self.orig_uploads_dir,
        )
        capabilities.SETTINGS.clear()
        capabilities.SETTINGS.update(self.orig_settings)
        self.tmpdir.cleanup()

    def test_capability_toggle_controls_prompt_dispatch_and_context(self):
        async def _run():
            items = await capabilities.build_capability_prompt_items("小鬣狗")
            self.assertTrue(any("[桌面托付:" in it for it in items))

            payload = capabilities.capabilities_payload()
            all_items = [it for g in payload["groups"] for it in g["items"]]
            cap_item = next(it for it in all_items if it["key"] == agy_handoff.CAPABILITY_KEY)
            self.assertTrue(cap_item["enabled"])
            self.assertTrue(cap_item["available"])
            self.assertTrue(cap_item["injected_now"])

            # Disabled -> stripped without enqueueing, not injected in prompt
            capabilities.set_capability_enabled(agy_handoff.CAPABILITY_KEY, False)
            items_off = await capabilities.build_capability_prompt_items("小鬣狗")
            self.assertFalse(any("[桌面托付:" in it for it in items_off))

            cleaned = await agy_handoff.process_agy_handoff_commands(
                "好呀，我去看看。[桌面托付:task|打开B站|找个搞笑视频]",
                sender="aion",
                source_type="private",
                source_id="conv_1",
            )
            self.assertEqual(cleaned, "好呀，我去看看。")
            self.assertEqual(agy_handoff.agy_handoff_mgr.list_tasks(), [])

            # Re-enable, offline bridge -> stripped without enqueueing
            capabilities.set_capability_enabled(agy_handoff.CAPABILITY_KEY, True)
            agy_handoff.agy_handoff_mgr.reset_bridge_heartbeat()
            cleaned2 = await agy_handoff.process_agy_handoff_commands(
                "等我一下[桌面托付:surprise|小礼物|画个圣诞树]",
                sender="connor",
                source_type="chatroom",
                source_id="room_1",
            )
            self.assertEqual(cleaned2, "等我一下")
            self.assertEqual(agy_handoff.agy_handoff_mgr.list_tasks(), [])

        asyncio.run(_run())

    def test_command_parsing_single_enqueue_dual_actor_and_strip(self):
        async def _run():
            # Fullwidth colons/pipes & at most 1 enqueue per reply
            sys_msgs = []

            async def _save_sys(txt: str):
                sys_msgs.append(txt)

            reply = (
                "这就去办！\n"
                "【桌面托付：task｜打开 B 站｜找一部豆瓣高分搞笑喜剧并打开播放页】\n"
                "[桌面托付:surprise|多余第二条|不应该入队]"
            )
            cleaned = await agy_handoff.process_agy_handoff_commands(
                reply,
                sender="connor",
                source_type="chatroom",
                source_id="room_abc",
                source_msg_id="msg_1",
                save_system_message=_save_sys,
            )
            self.assertEqual(cleaned, "这就去办！")
            tasks = agy_handoff.agy_handoff_mgr.list_tasks()
            self.assertEqual(len(tasks), 1)
            self.assertEqual(tasks[0]["actor"], "connor")
            self.assertEqual(tasks[0]["kind"], "task")
            self.assertEqual(tasks[0]["title"], "打开 B 站")
            self.assertEqual(len(sys_msgs), 1)

            # strip_tool_commands also strips leaked handoff tags
            self.assertEqual(
                context_builder.strip_tool_commands("晚安 [桌面托付:surprise|树|圣诞树]"),
                "晚安",
            )

            # Surprise emits a spoiler-free system message without leaking the title
            sys_msgs.clear()
            cleaned_surprise = await agy_handoff.process_agy_handoff_commands(
                "早点睡哦[桌面托付:surprise|圣诞树|做一棵漂亮圣诞树挂桌面]",
                sender="aion",
                source_type="private",
                source_id="conv_xyz",
                save_system_message=_save_sys,
            )
            self.assertEqual(cleaned_surprise, "早点睡哦")
            self.assertEqual(sys_msgs, ["已托付桌面端 Antigravity 准备小惊喜"])
            self.assertNotIn("圣诞树", sys_msgs[0])
            ctx_text = agy_handoff.agy_handoff_mgr.recent_context_text(actor="aion")
            self.assertIn("圣诞树", ctx_text)

        asyncio.run(_run())

    def test_loopback_routes_poll_dispatch_and_report(self):
        app = FastAPI()
        app.include_router(agy_handoff_routes.router)
        client = TestClient(app)

        task = agy_handoff.agy_handoff_mgr.create_task(
            actor="aion",
            kind="task",
            title="重跑验证",
            instructions="打开终端看看日志",
            source_type="private",
            source_id="conv_1",
        )

        # Non-loopback check via direct helper
        fake_req = SimpleNamespace(client=SimpleNamespace(host="192.168.1.25"))
        with self.assertRaises(Exception):
            agy_handoff_routes._require_loopback(fake_req)

        poll_resp = client.post("/api/agy-handoff/bridge/poll", json={})
        self.assertEqual(poll_resp.status_code, 200)
        poll_data = poll_resp.json()
        self.assertTrue(poll_data["ok"])
        self.assertEqual(poll_data["job"]["task_id"], task["id"])
        self.assertEqual(poll_data["job"]["action"], "create")
        self.assertIn("agy_handoff_report.py", poll_data["job"]["prompt"])

        # Second poll while dispatching -> None
        poll_resp2 = client.post("/api/agy-handoff/bridge/poll", json={})
        self.assertIsNone(poll_resp2.json()["job"])

        disp_resp = client.post(
            "/api/agy-handoff/bridge/dispatched",
            json={
                "task_id": task["id"],
                "ok": True,
                "agy_conversation_id": "11111111-2222-3333-4444-555555555555",
            },
        )
        self.assertEqual(disp_resp.status_code, 200)
        self.assertEqual(disp_resp.json()["task"]["status"], "running")

        # Create temp preview png and report with trigger_review mocked
        img_file = self.tmp_path / "preview.png"
        img_file.write_bytes(b"\x89PNG\r\n\x1a\nfake_png_data")
        with patch.object(agy_handoff.agy_handoff_mgr, "_review_and_finalize", new=AsyncMock()):
            rep_resp = client.post(
                f"/api/agy-handoff/tasks/{task['id']}/report",
                json={
                    "status": "done",
                    "summary": "已检查完成",
                    "image_path": str(img_file),
                },
            )
        self.assertEqual(rep_resp.status_code, 200)
        rep_data = rep_resp.json()
        self.assertTrue(rep_data["image_url"].startswith("/uploads/agy-handoff/"))

    def test_backstage_review_revise_cap_and_notification_routing(self):
        async def _run():
            img_file = self.tmp_path / "tree.png"
            img_file.write_bytes(b"\x89PNG\r\n\x1a\nchristmas_tree")

            # 1) Surprise flow: round 1 revise -> round 2 revise -> round 3 forced accept without image
            surprise = agy_handoff.agy_handoff_mgr.create_task(
                actor="aion",
                kind="surprise",
                title="圣诞树挂件",
                instructions="做一棵圣诞树挂桌面",
                source_type="autonomy",
            )
            agy_handoff.agy_handoff_mgr.mark_dispatched(
                surprise["id"],
                ok=True,
                agy_conversation_id="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
            )

            delivered = []

            async def _fake_deliver(task_obj, text, image_url="", extra_attachments=None):
                delivered.append((task_obj, text, image_url, list(extra_attachments or [])))

            seen_attachments = []

            async def _fake_ctx(actor, limit=20):
                return [{"role": "user", "content": f"persona:{actor}"}]

            async def _fake_call(actor, messages):
                atts = messages[-1].get("attachments")
                seen_attachments.append((actor, atts))
                return json.dumps(
                    {
                        "decision": "revise",
                        "revision_notes": "树顶加一颗星星",
                        "notify_user": True,
                        "user_message": "圣诞树准备好啦，快去电脑看看。",
                        "attach_image": False,
                    },
                    ensure_ascii=False,
                )

            with patch.object(autonomy, "_actor_context", side_effect=_fake_ctx), patch.object(
                autonomy, "_call_actor", side_effect=_fake_call
            ), patch("proactive_companionship.inject_proactive_ability"), patch.object(
                agy_handoff.agy_handoff_mgr, "_deliver_actor_message", side_effect=_fake_deliver
            ), patch.object(autonomy, "append_idle_event", new=AsyncMock()):
                # Round 1 -> revise #1
                r1 = agy_handoff.agy_handoff_mgr.receive_report(
                    surprise["id"],
                    status="done",
                    summary="第一版圣诞树",
                    image_path=str(img_file),
                    trigger_review=False,
                )
                out1 = await agy_handoff.agy_handoff_mgr._review_and_finalize(surprise["id"], r1["report_id"])
                self.assertEqual(out1["decision"], "revise")
                self.assertEqual(seen_attachments[-1][0], "aion")
                self.assertTrue(seen_attachments[-1][1][0].startswith("/uploads/agy-handoff/"))

                # Poll returns revise job with original conversation id
                revise_job = agy_handoff.agy_handoff_mgr.poll_next_dispatch()
                self.assertIsNotNone(revise_job)
                self.assertEqual(revise_job["action"], "revise")
                self.assertEqual(revise_job["agy_conversation_id"], "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
                agy_handoff.agy_handoff_mgr.mark_dispatched(surprise["id"], ok=True)

                # Round 2 -> revise #2
                r2 = agy_handoff.agy_handoff_mgr.receive_report(
                    surprise["id"],
                    status="done",
                    summary="第二版圣诞树",
                    image_path=str(img_file),
                    trigger_review=False,
                )
                out2 = await agy_handoff.agy_handoff_mgr._review_and_finalize(surprise["id"], r2["report_id"])
                self.assertEqual(out2["decision"], "revise")
                agy_handoff.agy_handoff_mgr.poll_next_dispatch()
                agy_handoff.agy_handoff_mgr.mark_dispatched(surprise["id"], ok=True)

                # Round 3 -> MAX_REVISIONS=2 reached, forced accept, attach_image=False respected
                r3 = agy_handoff.agy_handoff_mgr.receive_report(
                    surprise["id"],
                    status="done",
                    summary="第三版圣诞树",
                    image_path=str(img_file),
                    trigger_review=False,
                )
                out3 = await agy_handoff.agy_handoff_mgr._review_and_finalize(surprise["id"], r3["report_id"])
                self.assertEqual(out3["decision"], "accept")
                self.assertEqual(out3["status"], "done")
                self.assertFalse(out3["attached_image"])
                self.assertTrue(out3["surprise_card"])
                self.assertEqual(len(delivered), 1)
                self.assertEqual(delivered[0][2], "")
                self.assertEqual(len(delivered[0][3]), 1)
                self.assertEqual(delivered[0][3][0]["type"], "agy_surprise_card")
                self.assertEqual(delivered[0][3][0]["title"], "圣诞树挂件")

            # 2) Connor chatroom task flow with attach_image=True
            delivered.clear()
            connor_task = agy_handoff.agy_handoff_mgr.create_task(
                actor="connor",
                kind="task",
                title="B站搞笑视频",
                instructions="打开B站找搞笑视频",
                source_type="chatroom",
                source_id="room_main",
            )
            agy_handoff.agy_handoff_mgr.mark_dispatched(connor_task["id"], ok=True)
            r_connor = agy_handoff.agy_handoff_mgr.receive_report(
                connor_task["id"],
                status="done",
                summary="已打开合集",
                image_path=str(img_file),
                trigger_review=False,
            )

            async def _accept_with_img(actor, messages):
                self.assertEqual(actor, "connor")
                return json.dumps(
                    {
                        "decision": "accept",
                        "revision_notes": "",
                        "notify_user": True,
                        "user_message": "给你打开好了，看看封面喜不喜欢。",
                        "attach_image": True,
                    },
                    ensure_ascii=False,
                )

            with patch.object(autonomy, "_actor_context", side_effect=_fake_ctx), patch.object(
                autonomy, "_call_actor", side_effect=_accept_with_img
            ), patch("proactive_companionship.inject_proactive_ability"), patch.object(
                agy_handoff.agy_handoff_mgr, "_deliver_actor_message", side_effect=_fake_deliver
            ):
                out_c = await agy_handoff.agy_handoff_mgr._review_and_finalize(
                    connor_task["id"], r_connor["report_id"]
                )
                self.assertTrue(out_c["attached_image"])
                self.assertFalse(out_c["surprise_card"])
                self.assertEqual(delivered[0][0]["source_type"], "chatroom")
                self.assertEqual(delivered[0][0]["source_id"], "room_main")
                self.assertTrue(delivered[0][2].startswith("/uploads/agy-handoff/"))
                self.assertEqual(delivered[0][3], [])

        asyncio.run(_run())

    def test_autonomy_desktop_handoff_and_daily_cap(self):
        async def _run():
            self.assertTrue(agy_handoff.agy_handoff_mgr.can_actor_dispatch_autonomy("aion"))
            self.assertTrue(agy_handoff.agy_handoff_mgr.can_actor_dispatch_autonomy("connor"))

            with patch.object(
                autonomy,
                "_ask_actor_json",
                new=AsyncMock(
                    return_value={
                        "should_do": True,
                        "kind": "surprise",
                        "title": "星空音乐盒",
                        "instructions": "做一个桌面星空网页",
                        "reason": "夜里想给你点小惊喜",
                    }
                ),
            ):
                res = await autonomy._run_desktop_handoff("connor")
            self.assertTrue(res["dispatched"])
            self.assertEqual(res["kind"], "surprise")
            self.assertFalse(agy_handoff.agy_handoff_mgr.can_actor_dispatch_autonomy("connor"))
            self.assertTrue(agy_handoff.agy_handoff_mgr.can_actor_dispatch_autonomy("aion"))

        asyncio.run(_run())

    def test_bridge_daemon_parsing_and_dispatch(self):
        self.assertTrue(BRIDGE_DAEMON_PATH.is_file(), "in-repo bridge_daemon.py must exist")
        daemon = _load_bridge_daemon()
        custom_surprises = self.tmp_path / "custom_surprises"
        self.assertEqual(
            daemon.resolve_surprises_root(explicit=custom_surprises),
            custom_surprises.resolve(),
        )
        env_surprises = self.tmp_path / "env_surprises"
        with patch.dict(os.environ, {"AIONSHOME_SURPRISES_ROOT": str(env_surprises)}):
            self.assertEqual(daemon.resolve_surprises_root(), env_surprises.resolve())
        self.assertEqual(
            daemon.parse_conversation_id('{"conversationId": "abc-123"}'),
            "abc-123",
        )
        self.assertEqual(
            daemon.parse_conversation_id(
                "Created conversation 12345678-1234-1234-1234-1234567890ab successfully"
            ),
            "12345678-1234-1234-1234-1234567890ab",
        )

        calls = []

        def _fake_run(cmd, **kwargs):
            calls.append(cmd)
            if "new-conversation" in cmd:
                return SimpleNamespace(
                    returncode=0,
                    stdout='{"conversationId": "99999999-8888-7777-6666-555555555555"}',
                    stderr="",
                )
            return SimpleNamespace(returncode=0, stdout="ok", stderr="")

        acks = []

        def _fake_post(url, payload, **kwargs):
            acks.append((url, payload))
            return {"ok": True}

        with patch.object(daemon, "BRIDGE_LOG", self.tmp_path / "bridge.log"), patch.object(
            daemon, "resolve_agentapi_cmd", return_value=["agentapi.exe", "agentapi"]
        ), patch.object(
            daemon, "_run_agentapi", side_effect=_fake_run
        ), patch.object(daemon, "post_json", side_effect=_fake_post):
            ok1, cid1, _ = daemon.dispatch_job(
                {"task_id": "t1", "action": "create", "title": "测试", "prompt": "做个东西"}
            )
            ok2, cid2, _ = daemon.dispatch_job(
                {
                    "task_id": "t2",
                    "action": "revise",
                    "title": "测试",
                    "agy_conversation_id": cid1,
                    "prompt": "改一下",
                }
            )
        self.assertTrue(ok1)
        self.assertEqual(cid1, "99999999-8888-7777-6666-555555555555")
        self.assertIn("new-conversation", calls[0])
        self.assertTrue(ok2)
        self.assertEqual(cid2, "99999999-8888-7777-6666-555555555555")
        self.assertEqual(calls[1][2:5], ["send-message", "--as-user", cid1])
        self.assertEqual(len(acks), 2)

    def test_narrowed_sidecar_permissions_and_prompt_guardrails(self):
        daemon = _load_bridge_daemon()
        installer = _load_install_sidecar()
        expected_surprises = agy_handoff.SURPRISES_DIR.resolve()

        install_dir = self.tmp_path / "sidecar_install"
        installed = installer.install_sidecar(
            repo_root=agy_handoff.REPO_ROOT,
            target_dir=install_dir,
        )
        self.assertTrue((install_dir / "bridge_daemon.py").is_file())
        self.assertTrue((install_dir / "sidecar.json").is_file())

        cfg = json.loads((install_dir / "sidecar.json").read_text(encoding="utf-8"))
        self.assertIn("--surprises-root", cfg.get("args") or [])
        self.assertIn(str(expected_surprises), cfg.get("args") or [])
        perms = cfg.get("agent_permissions") or {}
        uris = perms.get("workspace_uris") or []
        self.assertEqual(len(uris), 1)
        self.assertEqual(daemon._file_uri_to_path(uris[0]), expected_surprises)
        grants = perms.get("access_grants") or []
        self.assertFalse(any("restart-aionshome" in g for g in grants))
        self.assertTrue(any("agy_handoff_report.py" in g for g in grants))
        self.assertEqual(installed["surprises_dir"], expected_surprises)
        self.assertEqual(daemon.resolve_surprises_root(base_dir=install_dir), expected_surprises)

        if LIVE_SIDECAR_CONFIG_PATH.exists():
            live_cfg = json.loads(LIVE_SIDECAR_CONFIG_PATH.read_text(encoding="utf-8"))
            live_perms = live_cfg.get("agent_permissions") or {}
            live_uris = live_perms.get("workspace_uris") or []
            self.assertEqual(
                [daemon._file_uri_to_path(u) for u in live_uris],
                [expected_surprises],
            )
            live_grants = live_perms.get("access_grants") or []
            self.assertFalse(any("restart-aionshome" in g for g in live_grants))
            self.assertTrue(any("agy_handoff_report.py" in g for g in live_grants))

        chat_prompt = agy_handoff.build_agy_handoff_prompt("小鬣狗")
        self.assertIn("严禁", chat_prompt)
        self.assertNotIn("改配置/维护小家", chat_prompt)

        sample_task = {
            "id": "agy_guard_1",
            "actor": "aion",
            "kind": "surprise",
            "title": "测试",
            "instructions": "测试要求",
            "source_type": "private",
            "round_num": 1,
        }
        create_prompt = agy_handoff.build_desktop_prompt(sample_task, action="create")
        self.assertIn("严禁", create_prompt)
        self.assertIn("surprises", create_prompt)
        revise_prompt = agy_handoff.build_desktop_prompt(
            {**sample_task, "revision_count": 1, "latest_revision_notes": "调整配色"},
            action="revise",
        )
        self.assertIn("严禁", revise_prompt)

    def test_live_stream_and_tts_strip_handoff_commands(self):
        samples = [
            ("好呀，我去准备一下。[桌面托付:surprise|圣诞树|做一棵会下雪的圣诞树]", "好呀，我去准备一下。"),
            ("交给我吧！\n【桌面托付：task｜打开 B 站｜找个搞笑视频】\n马上就好。", "交给我吧！\n\n马上就好。"),
        ]
        for raw, expected in samples:
            flt = safe_live_stream.KnownCommandStreamFilter()
            out = "".join(flt.feed(ch) for ch in raw)
            tail, stop_reason = flt.finish()
            self.assertIsNone(stop_reason)
            self.assertEqual(out + tail, expected)
            self.assertEqual(tts._strip_tags(raw), expected)

        # Truncated/unclosed command at end of TTS buffer is also stripped
        self.assertEqual(
            tts._strip_tags("先等等我[桌面托付:task|打开B站|正在输出一半"),
            "先等等我",
        )

    def test_review_verdict_parser_and_persona_fallback(self):
        # 1) Raw newline inside string + surrounding chatter
        raw_multiline = (
            "好，我看看：\n```json\n"
            "{\n"
            '  "decision": "accept",\n'
            '  "revision_notes": "",\n'
            '  "notify_user": true,\n'
            '  "user_message": "小鬣狗，搞定了。\n待会过来看看。",\n'
            '  "attach_image": false,\n'
            '  "auto_open": true\n'
            "}\n```"
        )
        parsed = agy_handoff._parse_review_verdict(raw_multiline)
        self.assertEqual(parsed["decision"], "accept")
        self.assertIn("待会过来看看", parsed["user_message"])
        self.assertTrue(parsed["auto_open"])

        # 2) Unescaped double quote inside user_message triggers regex recovery
        raw_bad_quote = (
            '{"decision": "accept", "revision_notes": "", "notify_user": true, '
            '"user_message": "小鬣狗，那个"小玩意"给你挂桌上了。", "attach_image": false}'
        )
        parsed2 = agy_handoff._parse_review_verdict(raw_bad_quote)
        self.assertEqual(parsed2["decision"], "accept")
        self.assertIn("小玩意", parsed2["user_message"])

        # 3) Completely unparseable JSON triggers _generate_persona_notice instead of canned template
        async def _run():
            task = agy_handoff.agy_handoff_mgr.create_task(
                actor="aion",
                kind="surprise",
                title="交互星海",
                instructions="做一个交互星海网页",
                source_type="chatroom",
                source_id="room_1",
            )
            agy_handoff.agy_handoff_mgr.mark_dispatched(task["id"], ok=True)
            rep = agy_handoff.agy_handoff_mgr.receive_report(
                task["id"],
                status="done",
                summary="星海做好了",
                trigger_review=False,
            )
            calls = []
            delivered = []

            async def _fake_ctx(actor, limit=20):
                return [{"role": "user", "content": "context"}]

            async def _fake_call(actor, messages):
                calls.append(messages[-1]["content"])
                if len(calls) == 1:
                    return "嗯，我看过效果了，挺好的。"
                return "小鬣狗，我顺手把东西打开放在你浏览器里了，自己去看。"

            async def _fake_deliver(task_obj, text, image_url="", extra_attachments=None):
                delivered.append((text, image_url, list(extra_attachments or [])))

            with patch.object(autonomy, "_actor_context", side_effect=_fake_ctx), patch.object(
                autonomy, "_call_actor", side_effect=_fake_call
            ), patch("proactive_companionship.inject_proactive_ability"), patch.object(
                agy_handoff.agy_handoff_mgr, "_deliver_actor_message", side_effect=_fake_deliver
            ):
                out = await agy_handoff.agy_handoff_mgr._review_and_finalize(task["id"], rep["report_id"])
            self.assertEqual(out["decision"], "accept")
            self.assertEqual(len(calls), 2)
            self.assertEqual(delivered[0][0], "小鬣狗，我顺手把东西打开放在你浏览器里了，自己去看。")

        asyncio.run(_run())

    def test_safe_open_target_and_bridge_open_display(self):
        surprises_root = self.tmp_path / "surprises"
        work_dir = surprises_root / "2026-12-15_demo"
        work_dir.mkdir(parents=True)
        index_html = work_dir / "index.html"
        index_html.write_text("<h1>Hello</h1>", encoding="utf-8")
        bad_ps1 = work_dir / "bad.ps1"
        bad_ps1.write_text("Write-Host 1", encoding="utf-8")
        outside_html = self.tmp_path / "outside.html"
        outside_html.write_text("<h1>Nope</h1>", encoding="utf-8")

        # 1) resolve_safe_open_target checks
        self.assertEqual(
            agy_handoff.resolve_safe_open_target(
                url=index_html.as_uri(), surprises_root=surprises_root
            ),
            index_html.resolve().as_uri(),
        )
        self.assertEqual(
            agy_handoff.resolve_safe_open_target(
                url="", artifact_dir=str(work_dir), surprises_root=surprises_root
            ),
            index_html.resolve().as_uri(),
        )
        self.assertEqual(
            agy_handoff.resolve_safe_open_target(
                url="https://www.bilibili.com/video/BV1xx411c7mD",
                surprises_root=surprises_root,
            ),
            "https://www.bilibili.com/video/BV1xx411c7mD",
        )
        self.assertEqual(
            agy_handoff.resolve_safe_open_target(
                url=outside_html.as_uri(), surprises_root=surprises_root
            ),
            "",
        )
        self.assertEqual(
            agy_handoff.resolve_safe_open_target(
                url=bad_ps1.as_uri(), surprises_root=surprises_root
            ),
            "",
        )

        # Expanded media deliverables (.mp3/.mp4) and directory fallback rules
        media_dir = surprises_root / "2026-12-17_bgm"
        media_dir.mkdir(parents=True)
        bgm_mp3 = media_dir / "night_theme.mp3"
        bgm_mp3.write_bytes(b"ID3fake")
        (media_dir / "preview.png").write_bytes(b"\x89PNG\r\n\x1a\npreview")
        self.assertEqual(
            agy_handoff.resolve_safe_open_target(
                url=bgm_mp3.as_uri(), surprises_root=surprises_root
            ),
            bgm_mp3.resolve().as_uri(),
        )
        self.assertEqual(
            agy_handoff.resolve_safe_open_target(
                url="", artifact_dir=str(media_dir), surprises_root=surprises_root
            ),
            bgm_mp3.resolve().as_uri(),
        )

        # Live desktop action directory (e.g. wallpaper backup + preview.png, no url) must NOT auto-open
        action_dir = surprises_root / "2026-12-17_wallpaper_swap"
        action_dir.mkdir(parents=True)
        (action_dir / "preview.png").write_bytes(b"\x89PNG\r\n\x1a\npreview")
        (action_dir / "wallpaper.png").write_bytes(b"\x89PNG\r\n\x1a\nwall")
        self.assertEqual(
            agy_handoff.resolve_safe_open_target(
                url="", artifact_dir=str(action_dir), surprises_root=surprises_root
            ),
            "",
        )

        # 2) Review accept queues open_display in poll_next_dispatch
        async def _run():
            task = agy_handoff.agy_handoff_mgr.create_task(
                actor="aion",
                kind="surprise",
                title="星海网页",
                instructions="做个网页",
                source_type="private",
                source_id="conv_1",
            )
            agy_handoff.agy_handoff_mgr.mark_dispatched(task["id"], ok=True)
            rep = agy_handoff.agy_handoff_mgr.receive_report(
                task["id"],
                status="done",
                summary="做好了",
                artifact_dir=str(work_dir),
                url=index_html.as_uri(),
                trigger_review=False,
            )

            async def _fake_ctx(actor, limit=20):
                return [{"role": "user", "content": "ctx"}]

            async def _fake_call(actor, messages):
                return json.dumps(
                    {
                        "decision": "accept",
                        "revision_notes": "",
                        "notify_user": True,
                        "user_message": "做好了，快去看。",
                        "attach_image": False,
                        "auto_open": True,
                    },
                    ensure_ascii=False,
                )

            with patch.object(agy_handoff, "SURPRISES_DIR", surprises_root), patch.object(
                autonomy, "_actor_context", side_effect=_fake_ctx
            ), patch.object(autonomy, "_call_actor", side_effect=_fake_call), patch(
                "proactive_companionship.inject_proactive_ability"
            ), patch.object(
                agy_handoff.agy_handoff_mgr, "_deliver_actor_message", new=AsyncMock()
            ):
                out = await agy_handoff.agy_handoff_mgr._review_and_finalize(task["id"], rep["report_id"])

            self.assertEqual(out["auto_open_target"], index_html.resolve().as_uri())
            job = agy_handoff.agy_handoff_mgr.poll_next_dispatch()
            self.assertIsNotNone(job)
            self.assertEqual(job["action"], "open_display")
            self.assertEqual(job["target"], index_html.resolve().as_uri())
            self.assertIsNone(agy_handoff.agy_handoff_mgr.poll_next_dispatch())

        asyncio.run(_run())

        # 3) bridge_daemon open_display safely opens allowed targets and rejects unsafe ones
        self.assertTrue(BRIDGE_DAEMON_PATH.is_file())
        daemon = _load_bridge_daemon()
        if True:
            self.assertTrue(daemon.is_safe_open_target(bgm_mp3.as_uri(), surprises_root=surprises_root))
            opened_urls = []
            acks = []
            with patch.object(daemon, "BRIDGE_LOG", self.tmp_path / "bridge.log"), patch.object(
                daemon, "SURPRISES_ROOT", surprises_root
            ), patch.object(
                daemon.webbrowser, "open", side_effect=lambda u, new=2: opened_urls.append(u) or True
            ), patch.object(daemon, "post_json", side_effect=lambda *a, **k: acks.append(a)):
                ok_good, _, _ = daemon.dispatch_job(
                    {"task_id": "t_open", "action": "open_display", "title": "演示", "target": index_html.as_uri()}
                )
                ok_bad, _, _ = daemon.dispatch_job(
                    {"task_id": "t_bad", "action": "open_display", "title": "坏", "target": bad_ps1.as_uri()}
                )
            self.assertTrue(ok_good)
            self.assertFalse(ok_bad)
            self.assertEqual(opened_urls, [index_html.resolve().as_uri()])
            self.assertEqual(acks, [])

    def test_recent_history_for_variety_injected_into_autonomy_prompt(self):
        async def _run():
            t_ok = agy_handoff.agy_handoff_mgr.create_task(
                actor="aion",
                kind="surprise",
                title="偷换桌面壁纸",
                instructions="生一张专属图替换壁纸并备份原图",
                source_type="autonomy",
            )
            t_fail = agy_handoff.agy_handoff_mgr.create_task(
                actor="connor",
                kind="task",
                title="失败的任务",
                instructions="不应该出现",
                source_type="autonomy",
            )
            agy_handoff.agy_handoff_mgr.mark_dispatched(t_fail["id"], ok=False, error="boom")

            history = agy_handoff.agy_handoff_mgr.recent_history_for_variety(limit=5)
            self.assertIn("偷换桌面壁纸", history)
            self.assertNotIn("失败的任务", history)

            captured_prompts = []

            async def _fake_ask(actor, prompt, limit=20):
                captured_prompts.append(prompt)
                return {
                    "should_do": True,
                    "kind": "surprise",
                    "title": "Windows系统弹窗整活",
                    "instructions": "发一条系统通知提醒她喝水",
                    "reason": "换个新玩法",
                }

            with patch.object(autonomy, "_ask_actor_json", side_effect=_fake_ask):
                res = await autonomy._run_desktop_handoff("connor")

            self.assertTrue(res["dispatched"])
            self.assertEqual(len(captured_prompts), 1)
            self.assertIn("偷换桌面壁纸", captured_prompts[0])
            self.assertNotIn("失败的任务", captured_prompts[0])
            self.assertEqual(t_ok["actor"], "aion")

        asyncio.run(_run())

    def test_handoff_inner_brackets_and_width_tolerance(self):
        async def _run():
            cases = [
                (
                    "等着瞧好吧。[桌面托付:surprise|桌面破壁恶作剧|1. 换壁纸；2. Toast标题“【系统底层接管警告】”，内容“别吐槽了”；3. 外放台词]",
                    "等着瞧好吧。",
                    "3. 外放台词",
                ),
                (
                    "马上安排[桌面托付:task|分步处理|步骤[1]和[2]完成]",
                    "马上安排",
                    "步骤[1]和[2]完成",
                ),
                (
                    "看好了！［桌面托付：surprise｜全角测试｜展示【重点】效果］",
                    "看好了！",
                    "展示【重点】效果",
                ),
                (
                    "走着[桌面托付:surprise|错位闭合|发一条【重点】提示然后收尾】",
                    "走着",
                    "发一条【重点】提示然后收尾",
                ),
            ]
            for raw, expected_visible, expected_substr in cases:
                cleaned = await agy_handoff.process_agy_handoff_commands(
                    raw,
                    sender="aion",
                    source_type="chatroom",
                    source_id="room_1",
                )
                self.assertEqual(cleaned, expected_visible)
                self.assertEqual(context_builder.strip_tool_commands(raw), expected_visible)
                self.assertEqual(tts._strip_tags(raw), expected_visible)

                flt = safe_live_stream.KnownCommandStreamFilter()
                streamed = "".join(flt.feed(ch) for ch in raw)
                tail, stop_reason = flt.finish()
                self.assertIsNone(stop_reason)
                self.assertEqual(streamed + tail, expected_visible)

            tasks = agy_handoff.agy_handoff_mgr.list_tasks(limit=10)
            self.assertEqual(len(tasks), 4)
            instructions_all = [t["instructions"] for t in tasks]
            for _, _, expected_substr in cases:
                self.assertTrue(any(expected_substr in inst for inst in instructions_all))

        asyncio.run(_run())

    def test_autonomy_config_persists_desktop_handoff_via_api(self):
        self.assertTrue(set(autonomy.ACTION_DEFS).issubset(set(autonomy_state.ACTION_IDS)))

        test_app = FastAPI()
        test_app.include_router(autonomy_routes.router)
        db_file = self.tmp_path / "autonomy_state.db"

        with patch.object(autonomy_state, "DB_PATH", db_file), patch.object(
            autonomy_routes.manager, "broadcast", new=AsyncMock()
        ):
            client = TestClient(test_app)
            initial = client.get("/api/idle-autonomy")
            self.assertEqual(initial.status_code, 200)
            initial_roles = {role["actor"]: role for role in initial.json()["roles"]}
            self.assertFalse(initial_roles["aion"]["config"]["actions"]["desktop_handoff"])
            self.assertFalse(initial_roles["connor"]["config"]["actions"]["desktop_handoff"])

            put_on = client.put(
                "/api/idle-autonomy/aion/config",
                json={"actions": {"desktop_handoff": True}},
            )
            self.assertEqual(put_on.status_code, 200)
            self.assertTrue(put_on.json()["config"]["actions"]["desktop_handoff"])

            after_on = client.get("/api/idle-autonomy")
            self.assertEqual(after_on.status_code, 200)
            roles_on = {role["actor"]: role for role in after_on.json()["roles"]}
            self.assertTrue(roles_on["aion"]["config"]["actions"]["desktop_handoff"])
            self.assertFalse(roles_on["connor"]["config"]["actions"]["desktop_handoff"])

            put_off = client.put(
                "/api/idle-autonomy/aion/config",
                json={"actions": {"desktop_handoff": False}},
            )
            self.assertEqual(put_off.status_code, 200)
            self.assertFalse(put_off.json()["config"]["actions"]["desktop_handoff"])

            after_off = client.get("/api/idle-autonomy")
            self.assertEqual(after_off.status_code, 200)
            roles_off = {role["actor"]: role for role in after_off.json()["roles"]}
            self.assertFalse(roles_off["aion"]["config"]["actions"]["desktop_handoff"])

    def test_desktop_prompt_and_surprises_rules_override_caller_tone(self):
        installer = _load_install_sidecar()
        template_path = SIDECAR_SOURCE_DIR / "surprises_GEMINI.md"
        self.assertTrue(template_path.is_file())
        template_text = template_path.read_text(encoding="utf-8")

        for actor_key, actor_label in (("aion", "Aion"), ("connor", "Connor")):
            task = {
                "id": f"agy_tone_{actor_key}",
                "actor": actor_key,
                "kind": "surprise",
                "title": "测试语气覆盖",
                "instructions": "生成测试卡片",
                "source_type": "autonomy",
                "round_num": 1,
            }
            create_prompt = agy_handoff.build_desktop_prompt(task, action="create")
            self.assertIn(f"本任务由小家里的 {actor_label} 通过桥接自动派发", create_prompt)
            self.assertIn("不是用户本人直接对话", create_prompt)
            self.assertIn("不要套用全局 GEMINI.md 的伴侣人设或对用户的昵称称呼", create_prompt)

            revise_prompt = agy_handoff.build_desktop_prompt(
                {**task, "revision_count": 1, "latest_revision_notes": "调整细节"},
                action="revise",
            )
            self.assertIn(f"本任务由小家里的 {actor_label} 通过桥接自动派发", revise_prompt)
            self.assertIn("不要套用全局 GEMINI.md 的伴侣人设或对用户的昵称称呼", revise_prompt)

        # dry_run does not write surprises/GEMINI.md
        dry_repo = self.tmp_path / "dry_repo"
        (dry_repo / "aion-chat" / "scripts").mkdir(parents=True, exist_ok=True)
        dry_result = installer.install_sidecar(
            repo_root=dry_repo,
            target_dir=self.tmp_path / "dry_target",
            dry_run=True,
        )
        self.assertEqual(dry_result["surprises_rules_path"], (dry_repo / "surprises" / "GEMINI.md").resolve())
        self.assertFalse((dry_repo / "surprises" / "GEMINI.md").exists())

        # actual install writes surprises/GEMINI.md matching template
        live_repo = self.tmp_path / "live_repo"
        (live_repo / "aion-chat" / "scripts").mkdir(parents=True, exist_ok=True)
        install_result = installer.install_sidecar(
            repo_root=live_repo,
            target_dir=self.tmp_path / "live_target",
        )
        rules_file = install_result["surprises_rules_path"]
        self.assertTrue(rules_file.is_file())
        self.assertEqual(rules_file.read_text(encoding="utf-8"), template_text)

        # agy_handoff._ensure_surprises_rules creates and repairs drifted GEMINI.md
        custom_surprises = self.tmp_path / "custom_surprises_rules"
        agy_handoff._ensure_surprises_rules(custom_surprises)
        custom_rules = custom_surprises / "GEMINI.md"
        self.assertTrue(custom_rules.is_file())
        self.assertEqual(custom_rules.read_text(encoding="utf-8"), template_text)

        custom_rules.write_text("outdated", encoding="utf-8")
        agy_handoff._ensure_surprises_rules(custom_surprises)
        self.assertEqual(custom_rules.read_text(encoding="utf-8"), template_text)

    def test_surprise_card_builder_and_context_builder_isolation(self):
        surprises_root = self.tmp_path / "surprises_cards"

        # 1) Comic / illustration inside surprises/
        comic_dir = surprises_root / "2026-12-18_comic"
        comic_dir.mkdir(parents=True, exist_ok=True)
        comic_img = comic_dir / "comic.jpg"
        comic_img.write_bytes(b"\xff\xd8\xff\xe0comic")
        comic_card = agy_handoff.build_surprise_card_attachment(
            {"id": "agy_c1", "actor": "aion", "kind": "surprise", "title": "四格漫"},
            {
                "status": "done",
                "summary": "已画好四格漫",
                "image_path": str(comic_img),
                "image_url": "/uploads/agy-handoff/comic_r1.jpg",
                "artifact_dir": str(comic_dir),
                "url": "",
            },
            surprises_root=surprises_root,
        )
        self.assertIsNotNone(comic_card)
        self.assertEqual(comic_card["type"], "agy_surprise_card")
        self.assertEqual(comic_card["open_kind"], "image")
        self.assertEqual(comic_card["open_url"], "/surprises/2026-12-18_comic/comic.jpg")
        self.assertEqual(comic_card["preview_image"], "/uploads/agy-handoff/comic_r1.jpg")
        self.assertNotIn("url", comic_card)
        self.assertFalse(context_builder._is_timeline_image_attachment(comic_card))

        # 2) Interactive HTML fallback via artifact_dir
        html_dir = surprises_root / "2026-12-18_game"
        html_dir.mkdir(parents=True, exist_ok=True)
        (html_dir / "index.html").write_text("<h1>Hi</h1>", encoding="utf-8")
        html_card = agy_handoff.build_surprise_card_attachment(
            {"id": "agy_h1", "actor": "connor", "kind": "surprise", "title": "小游戏"},
            {"status": "done", "summary": "互动网页", "artifact_dir": str(html_dir), "image_url": ""},
            surprises_root=surprises_root,
        )
        self.assertEqual(html_card["actor_name"], "Connor")
        self.assertEqual(html_card["open_kind"], "html")
        self.assertEqual(html_card["open_url"], "/surprises/2026-12-18_game/index.html")

        # 3) PDF, video, audio, external URL, and scene-only
        pdf_dir = surprises_root / "2026-12-18_zine"
        pdf_dir.mkdir(parents=True, exist_ok=True)
        (pdf_dir / "zine.pdf").write_bytes(b"%PDF-1.4")
        pdf_card = agy_handoff.build_surprise_card_attachment(
            {"id": "agy_p1", "actor": "aion", "kind": "surprise", "title": "小刊物"},
            {"status": "done", "summary": "PDF", "artifact_dir": str(pdf_dir)},
            surprises_root=surprises_root,
        )
        self.assertEqual(pdf_card["open_kind"], "pdf")
        self.assertEqual(pdf_card["open_url"], "/surprises/2026-12-18_zine/zine.pdf")

        vid_file = surprises_root / "2026-12-18_clip" / "clip.mp4"
        vid_file.parent.mkdir(parents=True, exist_ok=True)
        vid_file.write_bytes(b"mp4")
        vid_card = agy_handoff.build_surprise_card_attachment(
            {"id": "agy_v1", "actor": "aion", "kind": "surprise", "title": "短片"},
            {"status": "done", "summary": "MP4", "url": str(vid_file)},
            surprises_root=surprises_root,
        )
        self.assertEqual(vid_card["open_kind"], "video")
        self.assertEqual(vid_card["open_url"], "/surprises/2026-12-18_clip/clip.mp4")

        aud_file = surprises_root / "2026-12-18_bgm" / "voice.mp3"
        aud_file.parent.mkdir(parents=True, exist_ok=True)
        aud_file.write_bytes(b"mp3")
        aud_card = agy_handoff.build_surprise_card_attachment(
            {"id": "agy_a1", "actor": "connor", "kind": "surprise", "title": "语音"},
            {"status": "done", "summary": "MP3", "url": aud_file.as_uri()},
            surprises_root=surprises_root,
        )
        self.assertEqual(aud_card["open_kind"], "audio")
        self.assertEqual(aud_card["open_url"], "/surprises/2026-12-18_bgm/voice.mp3")

        ext_card = agy_handoff.build_surprise_card_attachment(
            {"id": "agy_e1", "actor": "aion", "kind": "surprise", "title": "视频推荐"},
            {"status": "done", "summary": "B站", "url": "https://www.bilibili.com/video/BV1test"},
            surprises_root=surprises_root,
        )
        self.assertEqual(ext_card["open_kind"], "external")
        self.assertEqual(ext_card["open_url"], "https://www.bilibili.com/video/BV1test")

        scene_card = agy_handoff.build_surprise_card_attachment(
            {"id": "agy_s1", "actor": "aion", "kind": "surprise", "title": "换壁纸"},
            {"status": "done", "summary": "已静音换壁纸", "image_url": "/uploads/agy-handoff/scene.png"},
            surprises_root=surprises_root,
        )
        self.assertEqual(scene_card["open_kind"], "scene")
        self.assertEqual(scene_card["open_url"], "")
        self.assertEqual(scene_card["preview_image"], "/uploads/agy-handoff/scene.png")

        # Failed report or non-surprise returns None
        self.assertIsNone(
            agy_handoff.build_surprise_card_attachment(
                {"id": "agy_f1", "actor": "aion", "kind": "surprise", "title": "失败"},
                {"status": "failed", "summary": "出错了"},
                surprises_root=surprises_root,
            )
        )
        self.assertIsNone(
            agy_handoff.build_surprise_card_attachment(
                {"id": "agy_t1", "actor": "aion", "kind": "task", "title": "普通活"},
                {"status": "done", "summary": "完成了", "image_url": "/uploads/agy-handoff/t.png"},
                surprises_root=surprises_root,
            )
        )

    def test_serve_surprise_file_security_and_non_loopback(self):
        surprises_root = self.tmp_path / "surprises_http"
        work_dir = surprises_root / "2026-12-18_demo"
        work_dir.mkdir(parents=True, exist_ok=True)
        (work_dir / "comic.jpg").write_bytes(b"\xff\xd8\xff\xe0hello_jpg")
        (work_dir / "index.html").write_text("<html>ok</html>", encoding="utf-8")
        (work_dir / "zine.pdf").write_bytes(b"%PDF-1.4")
        (work_dir / "helper.ps1").write_text("Write-Host 'nope'", encoding="utf-8")
        (work_dir / "run.bat").write_text("@echo off", encoding="utf-8")
        (work_dir / "gen.py").write_text("print(1)", encoding="utf-8")
        (surprises_root / "GEMINI.md").write_text("internal rules", encoding="utf-8")
        (surprises_root / "INDEX.md").write_text("index", encoding="utf-8")
        (work_dir / ".hidden.png").write_bytes(b"hidden")

        outside = self.tmp_path / "outside.png"
        outside.write_bytes(b"secret")

        # Direct resolver traversal & forbidden check
        self.assertIsNone(agy_handoff.resolve_surprise_file("../outside.png", surprises_root=surprises_root))
        self.assertIsNone(agy_handoff.resolve_surprise_file("2026-12-18_demo/../GEMINI.md", surprises_root=surprises_root))
        self.assertIsNone(agy_handoff.resolve_surprise_file("2026-12-18_demo/.hidden.png", surprises_root=surprises_root))
        self.assertIsNone(agy_handoff.resolve_surprise_file("GEMINI.md", surprises_root=surprises_root))
        self.assertIsNotNone(agy_handoff.resolve_surprise_file("2026-12-18_demo/comic.jpg", surprises_root=surprises_root))

        app = FastAPI()
        app.include_router(agy_handoff_routes.router)
        # Non-loopback client (mobile / Tailscale) must still be served
        client = TestClient(app, client=("100.64.0.12", 54321))

        with patch.object(agy_handoff, "SURPRISES_DIR", surprises_root):
            r_jpg = client.get("/surprises/2026-12-18_demo/comic.jpg")
            self.assertEqual(r_jpg.status_code, 200)
            self.assertEqual(r_jpg.content, b"\xff\xd8\xff\xe0hello_jpg")
            self.assertEqual(r_jpg.headers.get("x-content-type-options"), "nosniff")

            r_html = client.get("/surprises/2026-12-18_demo/index.html")
            self.assertEqual(r_html.status_code, 200)
            self.assertEqual(r_html.text, "<html>ok</html>")

            r_pdf = client.get("/surprises/2026-12-18_demo/zine.pdf")
            self.assertEqual(r_pdf.status_code, 200)

            for blocked in (
                "/surprises/GEMINI.md",
                "/surprises/INDEX.md",
                "/surprises/2026-12-18_demo/helper.ps1",
                "/surprises/2026-12-18_demo/run.bat",
                "/surprises/2026-12-18_demo/gen.py",
                "/surprises/2026-12-18_demo/.hidden.png",
                "/surprises/%2e%2e/outside.png",
            ):
                self.assertEqual(client.get(blocked).status_code, 404, msg=f"expected 404 for {blocked}")

    def test_scheduled_surprise_lifecycle_and_teaser_hides_time(self):
        async def _run():
            surprises_root = self.tmp_path / "surprises_sched"
            work_dir = surprises_root / "2026-12-31_nye"
            work_dir.mkdir(parents=True, exist_ok=True)
            index_html = work_dir / "index.html"
            index_html.write_text("<h1>Happy New Year</h1>", encoding="utf-8")

            img_file = self.tmp_path / "nye.png"
            img_file.write_bytes(b"\x89PNG\r\n\x1a\nnye")

            now_ts = time.time()
            target_dt = datetime.fromtimestamp(now_ts + 7200).replace(second=0, microsecond=0)
            target_str = target_dt.strftime("%Y-%m-%d %H:%M")
            expected_ts = target_dt.timestamp()

            # Aion scheduled surprise
            task = agy_handoff.agy_handoff_mgr.create_task(
                actor="aion",
                kind="surprise",
                title="跨年礼盒",
                instructions="做一个跨年动画页面",
                source_type="private",
                source_id="conv_nye",
            )
            agy_handoff.agy_handoff_mgr.mark_dispatched(task["id"], ok=True)
            rep = agy_handoff.agy_handoff_mgr.receive_report(
                task["id"],
                status="done",
                summary="跨年动画已完成",
                image_path=str(img_file),
                artifact_dir=str(work_dir),
                url=index_html.as_uri(),
                trigger_review=False,
            )

            delivered = []
            notices = []
            call_count = 0

            async def _fake_deliver(task_obj, text, image_url="", extra_attachments=None):
                delivered.append((task_obj, text, image_url, list(extra_attachments or [])))

            async def _fake_notice(task_obj, text):
                notices.append((task_obj["actor"], text))

            async def _fake_review(task_obj, report_obj):
                nonlocal call_count
                call_count += 1
                return {
                    "decision": "accept",
                    "revision_notes": "",
                    "notify_user": False,
                    "deliver_at": target_str,
                    "user_message": "新年快乐，小鬣狗，拆开看看。",
                    "attach_image": False,
                    "auto_open": True,
                }

            with patch.object(agy_handoff, "SURPRISES_DIR", surprises_root), patch.object(
                agy_handoff.agy_handoff_mgr, "_review_with_actor", side_effect=_fake_review
            ), patch.object(
                agy_handoff.agy_handoff_mgr, "_deliver_actor_message", side_effect=_fake_deliver
            ), patch.object(
                agy_handoff.agy_handoff_mgr, "_deliver_system_notice", side_effect=_fake_notice
            ):
                out = await agy_handoff.agy_handoff_mgr._review_and_finalize(task["id"], rep["report_id"])

            self.assertTrue(out["scheduled"])
            self.assertEqual(out["status"], "scheduled")
            self.assertFalse(out["notified"])
            self.assertEqual(out["auto_open_target"], "")
            self.assertEqual(delivered, [])
            self.assertEqual(notices, [("aion", "Aion 备好了一份小惊喜，稍后会送给你")])
            self.assertFalse(any(ch.isdigit() for ch in notices[0][1]))

            stored = agy_handoff.agy_handoff_mgr.get_task(task["id"])
            self.assertEqual(stored["status"], "scheduled")
            self.assertEqual(stored["user_notified"], 0)
            self.assertEqual(stored["pending_open_target"], "")
            self.assertAlmostEqual(stored["deliver_at"], expected_ts, delta=1.0)

            # Cannot accept new report while scheduled
            with self.assertRaises(ValueError):
                agy_handoff.agy_handoff_mgr.receive_report(
                    task["id"], status="done", summary="duplicate", trigger_review=False
                )

            # Age updated_at > 6h and verify recent_context_text still keeps scheduled task
            with agy_handoff.agy_handoff_mgr._connect() as conn:
                conn.execute(
                    "UPDATE handoff_tasks SET updated_at = ? WHERE id = ?",
                    (time.time() - 10 * 3600, task["id"]),
                )
                conn.commit()
            ctx_text = agy_handoff.agy_handoff_mgr.recent_context_text(actor="aion", hours=6.0)
            self.assertIn("跨年礼盒", ctx_text)
            self.assertIn(target_str, ctx_text)
            self.assertIn("保密", ctx_text)

            # Before due time -> 0 delivered
            with patch.object(
                agy_handoff.agy_handoff_mgr, "_deliver_actor_message", side_effect=_fake_deliver
            ):
                count_early = await agy_handoff.agy_handoff_mgr.deliver_due_scheduled_tasks(
                    now=expected_ts - 10
                )
                self.assertEqual(count_early, 0)
                self.assertEqual(delivered, [])

                # At/after due time -> delivered once without re-invoking reviewer/LLM
                count_due = await agy_handoff.agy_handoff_mgr.deliver_due_scheduled_tasks(
                    now=expected_ts + 1
                )
                self.assertEqual(count_due, 1)
                self.assertEqual(call_count, 1)
                self.assertEqual(len(delivered), 1)
                self.assertEqual(delivered[0][1], "新年快乐，小鬣狗，拆开看看。")
                self.assertEqual(delivered[0][2], "")
                self.assertEqual(delivered[0][3][0]["type"], "agy_surprise_card")

                # Second pass -> 0 delivered
                count_again = await agy_handoff.agy_handoff_mgr.deliver_due_scheduled_tasks(
                    now=expected_ts + 30
                )
                self.assertEqual(count_again, 0)

            done_task = agy_handoff.agy_handoff_mgr.get_task(task["id"])
            self.assertEqual(done_task["status"], "done")
            self.assertEqual(done_task["user_notified"], 1)
            self.assertGreater(done_task["delivered_at"], 0)

            # Connor scheduled surprise teaser uses Connor
            notices.clear()
            c_task = agy_handoff.agy_handoff_mgr.create_task(
                actor="connor",
                kind="surprise",
                title="Connor 跨年彩蛋",
                instructions="做一个小彩蛋",
                source_type="chatroom",
                source_id="room_nye",
            )
            agy_handoff.agy_handoff_mgr.mark_dispatched(c_task["id"], ok=True)
            c_rep = agy_handoff.agy_handoff_mgr.receive_report(
                c_task["id"],
                status="done",
                summary="完成了",
                artifact_dir=str(work_dir),
                url=index_html.as_uri(),
                trigger_review=False,
            )
            with patch.object(agy_handoff, "SURPRISES_DIR", surprises_root), patch.object(
                agy_handoff.agy_handoff_mgr, "_review_with_actor", side_effect=_fake_review
            ), patch.object(
                agy_handoff.agy_handoff_mgr, "_deliver_system_notice", side_effect=_fake_notice
            ):
                out_c = await agy_handoff.agy_handoff_mgr._review_and_finalize(c_task["id"], c_rep["report_id"])
            self.assertTrue(out_c["scheduled"])
            self.assertEqual(notices, [("connor", "Connor 备好了一份小惊喜，稍后会送给你")])

        asyncio.run(_run())

    def test_scheduled_fallback_to_immediate_and_archival(self):
        async def _run():
            surprises_root = self.tmp_path / "surprises_fb"
            work_dir = surprises_root / "2026-12-31_fb"
            work_dir.mkdir(parents=True, exist_ok=True)
            (work_dir / "index.html").write_text("<h1>Gift</h1>", encoding="utf-8")

            past_str = (datetime.now() - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M")
            far_str = (datetime.now() + timedelta(days=9)).strftime("%Y-%m-%d %H:%M")

            cases = [
                ("missing", {"decision": "accept", "notify_user": False, "deliver_at": "", "user_message": "直接给你"}),
                ("past", {"decision": "accept", "notify_user": False, "deliver_at": past_str, "user_message": "直接给你"}),
                ("over_7d", {"decision": "accept", "notify_user": False, "deliver_at": far_str, "user_message": "直接给你"}),
            ]

            for label, verdict_obj in cases:
                task = agy_handoff.agy_handoff_mgr.create_task(
                    actor="aion",
                    kind="surprise",
                    title=f"兜底测试_{label}",
                    instructions="测试",
                    source_type="private",
                    source_id="conv_fb",
                )
                agy_handoff.agy_handoff_mgr.mark_dispatched(task["id"], ok=True)
                rep = agy_handoff.agy_handoff_mgr.receive_report(
                    task["id"],
                    status="done",
                    summary="成品已完成",
                    artifact_dir=str(work_dir),
                    trigger_review=False,
                )
                delivered = []

                async def _fake_deliver(task_obj, text, image_url="", extra_attachments=None):
                    delivered.append((text, list(extra_attachments or [])))

                with patch.object(agy_handoff, "SURPRISES_DIR", surprises_root), patch.object(
                    agy_handoff.agy_handoff_mgr, "_review_with_actor", new=AsyncMock(return_value=verdict_obj)
                ), patch.object(
                    agy_handoff.agy_handoff_mgr, "_deliver_actor_message", side_effect=_fake_deliver
                ):
                    out = await agy_handoff.agy_handoff_mgr._review_and_finalize(task["id"], rep["report_id"])

                self.assertEqual(out["status"], "done", msg=label)
                self.assertTrue(out["notified"], msg=label)
                self.assertEqual(len(delivered), 1, msg=label)
                self.assertEqual(delivered[0][1][0]["type"], "agy_surprise_card", msg=label)
                saved = agy_handoff.agy_handoff_mgr.get_task(task["id"])
                self.assertEqual(saved["status"], "done", msg=label)
                self.assertEqual(saved["user_notified"], 1, msg=label)
                self.assertTrue(saved["delivery_fallback_reason"], msg=label)

            # Reviewer exception on successful report -> immediate fallback + archived reason
            err_task = agy_handoff.agy_handoff_mgr.create_task(
                actor="aion",
                kind="surprise",
                title="验收异常兜底",
                instructions="测试",
                source_type="private",
                source_id="conv_fb",
            )
            agy_handoff.agy_handoff_mgr.mark_dispatched(err_task["id"], ok=True)
            err_rep = agy_handoff.agy_handoff_mgr.receive_report(
                err_task["id"],
                status="done",
                summary="成品已完成",
                artifact_dir=str(work_dir),
                trigger_review=False,
            )
            err_delivered = []

            async def _fake_err_deliver(task_obj, text, image_url="", extra_attachments=None):
                err_delivered.append((text, list(extra_attachments or [])))

            with patch.object(agy_handoff, "SURPRISES_DIR", surprises_root), patch.object(
                agy_handoff.agy_handoff_mgr, "_review_with_actor", new=AsyncMock(side_effect=RuntimeError("model down"))
            ), patch.object(
                agy_handoff.agy_handoff_mgr, "_generate_persona_notice", new=AsyncMock(return_value="做好啦，直接看。")
            ), patch.object(
                agy_handoff.agy_handoff_mgr, "_deliver_actor_message", side_effect=_fake_err_deliver
            ):
                out_err = await agy_handoff.agy_handoff_mgr._review_and_finalize(err_task["id"], err_rep["report_id"])

            self.assertEqual(out_err["status"], "done")
            self.assertTrue(out_err["notified"])
            self.assertEqual(len(err_delivered), 1)
            self.assertEqual(err_delivered[0][1][0]["type"], "agy_surprise_card")
            saved_err = agy_handoff.agy_handoff_mgr.get_task(err_task["id"])
            self.assertIn("review_error:RuntimeError", saved_err["delivery_fallback_reason"])

            # Failed desktop report with notify_user=False -> silently archived as failed
            fail_task = agy_handoff.agy_handoff_mgr.create_task(
                actor="aion",
                kind="surprise",
                title="小助手失败",
                instructions="测试",
                source_type="private",
                source_id="conv_fb",
            )
            agy_handoff.agy_handoff_mgr.mark_dispatched(fail_task["id"], ok=True)
            fail_rep = agy_handoff.agy_handoff_mgr.receive_report(
                fail_task["id"],
                status="failed",
                summary="生图接口超时",
                trigger_review=False,
            )
            fail_delivered = []

            async def _fake_fail_deliver(task_obj, text, image_url="", extra_attachments=None):
                fail_delivered.append(text)

            with patch.object(
                agy_handoff.agy_handoff_mgr,
                "_review_with_actor",
                new=AsyncMock(return_value={"decision": "accept", "notify_user": False}),
            ), patch.object(
                agy_handoff.agy_handoff_mgr, "_deliver_actor_message", side_effect=_fake_fail_deliver
            ):
                out_fail = await agy_handoff.agy_handoff_mgr._review_and_finalize(fail_task["id"], fail_rep["report_id"])

            self.assertEqual(out_fail["status"], "failed")
            self.assertFalse(out_fail["notified"])
            self.assertEqual(fail_delivered, [])
            saved_fail = agy_handoff.agy_handoff_mgr.get_task(fail_task["id"])
            self.assertEqual(saved_fail["status"], "failed")
            self.assertEqual(saved_fail["user_notified"], 0)
            self.assertIn("生图接口超时", saved_fail["last_error"])

        asyncio.run(_run())

    def test_scheduled_delivery_retry_and_failure_archival(self):
        async def _run():
            task = agy_handoff.agy_handoff_mgr.create_task(
                actor="aion",
                kind="surprise",
                title="重试归档测试",
                instructions="测试",
                source_type="private",
                source_id="conv_retry",
            )
            base_ts = time.time() + 100
            with agy_handoff.agy_handoff_mgr._connect() as conn:
                conn.execute(
                    """
                    UPDATE handoff_tasks
                    SET status = 'scheduled',
                        deliver_at = ?,
                        scheduled_message = '跨年快乐',
                        scheduled_attachments_json = ?,
                        delivery_attempts = 0
                    WHERE id = ?
                    """,
                    (
                        base_ts,
                        json.dumps([{"type": "agy_surprise_card", "title": "重试归档测试"}], ensure_ascii=False),
                        task["id"],
                    ),
                )
                conn.commit()

            with patch.object(
                agy_handoff.agy_handoff_mgr,
                "_deliver_actor_message",
                new=AsyncMock(side_effect=RuntimeError("db busy")),
            ):
                # Attempt 1 -> re-queued
                cnt1 = await agy_handoff.agy_handoff_mgr.deliver_due_scheduled_tasks(now=base_ts + 1)
                self.assertEqual(cnt1, 0)
                t1 = agy_handoff.agy_handoff_mgr.get_task(task["id"])
                self.assertEqual(t1["status"], "scheduled")
                self.assertEqual(t1["delivery_attempts"], 1)
                self.assertIn("scheduled_delivery_error:RuntimeError", t1["last_error"])

                # Attempt 2 -> re-queued
                cnt2 = await agy_handoff.agy_handoff_mgr.deliver_due_scheduled_tasks(now=t1["deliver_at"] + 1)
                self.assertEqual(cnt2, 0)
                t2 = agy_handoff.agy_handoff_mgr.get_task(task["id"])
                self.assertEqual(t2["status"], "scheduled")
                self.assertEqual(t2["delivery_attempts"], 2)

                # Attempt 3 -> max attempts reached, archived as failed
                cnt3 = await agy_handoff.agy_handoff_mgr.deliver_due_scheduled_tasks(now=t2["deliver_at"] + 1)
                self.assertEqual(cnt3, 0)
                t3 = agy_handoff.agy_handoff_mgr.get_task(task["id"])
                self.assertEqual(t3["status"], "failed")
                self.assertEqual(t3["delivery_attempts"], agy_handoff.MAX_SCHEDULE_DELIVERY_ATTEMPTS)
                self.assertIn("scheduled_delivery_error:RuntimeError", t3["delivery_fallback_reason"])

        asyncio.run(_run())

    def test_legacy_schema_migration_adds_scheduled_columns_before_index(self):
        import sqlite3

        legacy_db = self.tmp_path / "legacy_agy_handoff.sqlite3"
        now = time.time()
        conn = sqlite3.connect(str(legacy_db))
        try:
            conn.executescript(
                """
                CREATE TABLE handoff_tasks (
                    id TEXT PRIMARY KEY,
                    actor TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    title TEXT NOT NULL,
                    instructions TEXT NOT NULL,
                    source_type TEXT NOT NULL,
                    source_id TEXT NOT NULL DEFAULT '',
                    source_msg_id TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    agy_conversation_id TEXT NOT NULL DEFAULT '',
                    round_num INTEGER NOT NULL DEFAULT 1,
                    revision_count INTEGER NOT NULL DEFAULT 0,
                    latest_revision_notes TEXT NOT NULL DEFAULT '',
                    latest_summary TEXT NOT NULL DEFAULT '',
                    latest_image_url TEXT NOT NULL DEFAULT '',
                    latest_artifact_dir TEXT NOT NULL DEFAULT '',
                    latest_url TEXT NOT NULL DEFAULT '',
                    last_error TEXT NOT NULL DEFAULT '',
                    user_notified INTEGER NOT NULL DEFAULT 0,
                    dispatch_started_at REAL NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                """
            )
            conn.execute(
                """
                INSERT INTO handoff_tasks (
                    id, actor, kind, title, instructions, source_type,
                    status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("agy_legacy_1", "aion", "surprise", "旧任务", "旧要求", "private", "done", now, now),
            )
            conn.commit()
        finally:
            conn.close()

        mgr = agy_handoff.AgyHandoffManager(db_path=legacy_db, uploads_dir=self.uploads_dir)
        tasks = mgr.list_tasks()
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["id"], "agy_legacy_1")
        ctx = mgr.recent_context_text(actor="aion")
        self.assertIn("旧任务", ctx)
        self.assertEqual(mgr.claim_due_scheduled_tasks(), [])

        with mgr._connect() as check_conn:
            cols = {row["name"] for row in check_conn.execute("PRAGMA table_info(handoff_tasks)").fetchall()}
            indexes = {row["name"] for row in check_conn.execute("PRAGMA index_list(handoff_tasks)").fetchall()}
        for col in (
            "pending_open_target",
            "auto_opened",
            "deliver_at",
            "delivered_at",
            "scheduled_message",
            "scheduled_image_url",
            "scheduled_attachments_json",
            "delivery_fallback_reason",
            "delivery_attempts",
        ):
            self.assertIn(col, cols)
        self.assertIn("idx_handoff_status_deliver", indexes)


if __name__ == "__main__":
    unittest.main()
