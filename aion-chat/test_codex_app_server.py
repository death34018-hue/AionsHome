import asyncio
import json
import subprocess
import unittest

from codex_app_server import (
    CodexAppServerError,
    build_codex_app_server_command,
    stream_codex_app_server,
)


class _FakeStdin:
    def __init__(self, process):
        self.process = process
        self.messages = []
        self.closed = False

    def write(self, raw):
        self.messages.append(json.loads(raw.decode("utf-8")))

    async def drain(self):
        return None

    def close(self):
        self.closed = True
        self.process.returncode = 0

    async def wait_closed(self):
        return None


class _FakeReader:
    def __init__(self, messages):
        self.lines = [
            json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n"
            for message in messages
        ]

    async def readline(self):
        if self.lines:
            return self.lines.pop(0)
        return b""

    async def read(self, _size=-1):
        return b""


class _FakeProcess:
    def __init__(self, messages):
        self.returncode = None
        self.stdout = _FakeReader(messages)
        self.stderr = _FakeReader([])
        self.stdin = _FakeStdin(self)
        self.terminated = False
        self.killed = False

    async def wait(self):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def kill(self):
        self.killed = True
        self.returncode = -9


def _happy_messages(final_text="你好，宝宝。"):
    return [
        {"id": 1, "result": {"userAgent": "test"}},
        {"id": 2, "result": {"thread": {"id": "thr_1"}}},
        {"id": 3, "result": {"turn": {"id": "turn_1"}}},
        {
            "method": "item/reasoning/summaryTextDelta",
            "params": {"itemId": "reason_1", "summaryIndex": 0, "delta": "先理解问题"},
        },
        {
            "method": "item/reasoning/summaryPartAdded",
            "params": {"itemId": "reason_1", "summaryIndex": 1},
        },
        {
            "method": "item/reasoning/summaryTextDelta",
            "params": {"itemId": "reason_1", "summaryIndex": 1, "delta": "再组织回答"},
        },
        {
            "method": "item/agentMessage/delta",
            "params": {"itemId": "msg_1", "delta": "你好，"},
        },
        {"method": "warning", "params": {"message": "non-fatal"}},
        {
            "method": "item/agentMessage/delta",
            "params": {"itemId": "msg_1", "delta": "宝宝。"},
        },
        {
            "method": "thread/tokenUsage/updated",
            "params": {
                "tokenUsage": {
                    "total": {
                        "inputTokens": 12,
                        "cachedInputTokens": 3,
                        "outputTokens": 8,
                        "reasoningOutputTokens": 4,
                        "totalTokens": 20,
                    }
                }
            },
        },
        {
            "method": "item/completed",
            "params": {"item": {"type": "agentMessage", "id": "msg_1", "text": final_text}},
        },
        {
            "method": "turn/completed",
            "params": {"turn": {"id": "turn_1", "status": "completed", "items": []}},
        },
    ]


class CodexAppServerCommandTests(unittest.TestCase):
    def test_command_is_stdio_app_server_with_overrides(self):
        command = build_codex_app_server_command(
            "node", "codex.js", ['model_verbosity="high"']
        )

        self.assertEqual(command[:2], ["node", "codex.js"])
        self.assertEqual(command[-2:], ["app-server", "--stdio"])
        self.assertIn('-c', command)
        self.assertIn('model_verbosity="high"', command)
        self.assertNotIn("exec", command)


class CodexAppServerStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_streams_text_reasoning_usage_and_sends_safe_params(self):
        process = _FakeProcess(_happy_messages())

        async def spawn(*_args, **kwargs):
            self.assertEqual(kwargs.get("creationflags", 0), getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return process

        events = [
            event
            async for event in stream_codex_app_server(
                ["node", "codex.js", "app-server", "--stdio"],
                env={"CODEX_HOME": "isolated"},
                cwd="workspace",
                model="gpt-5.6-sol",
                prompt="完整提示词",
                image_paths=[r"C:\images\one.png"],
                reasoning_summary="auto",
                spawn=spawn,
            )
        ]

        text_events = [event.text for event in events if event.kind == "text_delta"]
        self.assertEqual("".join(text_events), "你好，宝宝。")
        self.assertLess(len(text_events), 2)
        self.assertEqual(
            "".join(event.text for event in events if event.kind == "reasoning_delta"),
            "先理解问题\n\n再组织回答",
        )
        usage = [event.usage for event in events if event.kind == "usage"][-1]
        self.assertEqual(usage["inputTokens"], 12)
        self.assertTrue(any(event.kind == "activity" for event in events))

        sent = process.stdin.messages
        self.assertEqual([message.get("method") for message in sent[:4]], [
            "initialize", "initialized", "thread/start", "turn/start",
        ])
        thread_params = sent[2]["params"]
        self.assertEqual(thread_params["model"], "gpt-5.6-sol")
        self.assertEqual(thread_params["cwd"], "workspace")
        self.assertEqual(thread_params["approvalPolicy"], "never")
        self.assertEqual(thread_params["sandbox"], "read-only")
        self.assertTrue(thread_params["ephemeral"])
        self.assertNotIn("developerInstructions", thread_params)
        turn_params = sent[3]["params"]
        self.assertEqual(turn_params["summary"], "auto")
        self.assertEqual(turn_params["input"][0], {"type": "text", "text": "完整提示词"})
        self.assertEqual(
            turn_params["input"][1],
            {"type": "localImage", "path": r"C:\images\one.png"},
        )
        self.assertTrue(process.stdin.closed)

    async def test_sends_developer_instructions_on_thread_start_when_provided(self):
        process = _FakeProcess(_happy_messages())

        async def spawn(*_args, **_kwargs):
            return process

        events = [
            event
            async for event in stream_codex_app_server(
                ["node", "codex.js", "app-server", "--stdio"],
                env={},
                cwd="workspace",
                model="gpt-5.6-sol",
                prompt="完整提示词",
                image_paths=[],
                reasoning_summary="auto",
                developer_instructions="[你的角色设定]\n测试角色",
                spawn=spawn,
            )
        ]

        self.assertTrue(any(event.kind == "completed" for event in events))
        sent = process.stdin.messages
        thread_params = sent[2]["params"]
        self.assertEqual(thread_params["developerInstructions"], "[你的角色设定]\n测试角色")

    async def test_completed_snapshot_only_yields_missing_suffix(self):
        process = _FakeProcess(_happy_messages("你好，宝宝。尾巴"))

        async def spawn(*_args, **_kwargs):
            return process

        events = [
            event
            async for event in stream_codex_app_server(
                ["codex", "app-server"],
                env={},
                cwd="workspace",
                model="model",
                prompt="prompt",
                image_paths=[],
                reasoning_summary="auto",
                spawn=spawn,
            )
        ]

        text_events = [event.text for event in events if event.kind == "text_delta"]
        self.assertEqual("".join(text_events), "你好，宝宝。尾巴")
        self.assertLess(len(text_events), 3)

    async def test_failed_turn_raises_protocol_error_and_closes_process(self):
        messages = _happy_messages()[:3] + [
            {
                "method": "turn/completed",
                "params": {
                    "turn": {
                        "id": "turn_1",
                        "status": "failed",
                        "error": {"message": "quota exhausted"},
                    }
                },
            }
        ]
        process = _FakeProcess(messages)

        async def spawn(*_args, **_kwargs):
            return process

        with self.assertRaisesRegex(CodexAppServerError, "quota exhausted"):
            async for _ in stream_codex_app_server(
                ["codex", "app-server"],
                env={}, cwd="workspace", model="model", prompt="prompt",
                image_paths=[], reasoning_summary="auto", spawn=spawn,
            ):
                pass

        methods = [message.get("method") for message in process.stdin.messages]
        self.assertIn("turn/interrupt", methods)
        self.assertTrue(process.stdin.closed)

    async def test_sends_local_audio_inputs_only_when_audio_paths_provided(self):
        for audio_paths, expected_tail in (
            ([r"C:\audio\voice.wav"], [{"type": "localAudio", "path": r"C:\audio\voice.wav"}]),
            ([], []),
        ):
            with self.subTest(audio_paths=audio_paths):
                process = _FakeProcess(_happy_messages())

                async def spawn(*_args, **_kwargs):
                    return process

                events = [
                    event
                    async for event in stream_codex_app_server(
                        ["node", "codex.js", "app-server", "--stdio"],
                        env={},
                        cwd="workspace",
                        model="gpt-6.3-astra",
                        prompt="完整提示词",
                        image_paths=[],
                        audio_paths=audio_paths,
                        reasoning_summary="auto",
                        spawn=spawn,
                    )
                ]
                self.assertTrue(any(event.kind == "completed" for event in events))
                turn_params = process.stdin.messages[3]["params"]
                self.assertEqual(
                    turn_params["input"],
                    [{"type": "text", "text": "完整提示词"}, *expected_tail],
                )

    async def test_persist_thread_cold_start_enables_experimental_api_and_reverts(self):
        messages = _happy_messages() + [
            {"id": 4, "result": {"thread": {"id": "thr_1"}}},
        ]
        process = _FakeProcess(messages)
        clean_ids = []
        broken_ids = []

        async def spawn(*_args, **_kwargs):
            return process

        events = [
            event
            async for event in stream_codex_app_server(
                ["node", "codex.js", "app-server", "--stdio"],
                env={},
                cwd="codex-home",
                model="gpt-6.3-astra",
                prompt="prompt",
                image_paths=[],
                reasoning_summary="detailed",
                developer_instructions="dev",
                persist_thread=True,
                on_thread_clean=clean_ids.append,
                on_thread_broken=broken_ids.append,
                spawn=spawn,
            )
        ]

        self.assertTrue(any(event.kind == "completed" for event in events))
        sent = process.stdin.messages
        self.assertEqual(
            [m.get("method") for m in sent],
            ["initialize", "initialized", "thread/start", "turn/start", "thread/revert"],
        )
        self.assertEqual(sent[0]["params"]["capabilities"], {"experimentalApi": True})
        self.assertFalse(sent[2]["params"]["ephemeral"])
        self.assertEqual(sent[4]["params"], {"threadId": "thr_1", "beforeTurnId": "turn_1"})
        self.assertEqual(clean_ids, ["thr_1"])
        self.assertEqual(broken_ids, [])

    async def test_persist_thread_warm_resume_reuses_thread_and_reverts(self):
        messages = [
            {"id": 1, "result": {"userAgent": "test"}},
            {"id": 2, "result": {"thread": {"id": "thr_cached"}}},
            {"id": 3, "result": {"turn": {"id": "turn_2"}}},
            {"method": "item/agentMessage/delta", "params": {"itemId": "msg_1", "delta": "hi"}},
            {"method": "turn/completed", "params": {"turn": {"id": "turn_2", "status": "completed"}}},
            {"id": 4, "result": {"thread": {"id": "thr_cached"}}},
        ]
        process = _FakeProcess(messages)
        clean_ids = []

        async def spawn(*_args, **_kwargs):
            return process

        events = [
            event
            async for event in stream_codex_app_server(
                ["node", "codex.js", "app-server", "--stdio"],
                env={},
                cwd="codex-home",
                model="gpt-6.3-astra",
                prompt="prompt",
                image_paths=[],
                reasoning_summary="detailed",
                developer_instructions="dev",
                persist_thread=True,
                resume_thread_id="thr_cached",
                on_thread_clean=clean_ids.append,
                spawn=spawn,
            )
        ]

        self.assertTrue(any(event.kind == "completed" for event in events))
        sent = process.stdin.messages
        self.assertEqual(sent[2]["method"], "thread/resume")
        self.assertEqual(sent[2]["params"]["threadId"], "thr_cached")
        self.assertNotIn("ephemeral", sent[2]["params"])
        self.assertEqual(sent[4]["method"], "thread/revert")
        self.assertEqual(sent[4]["params"], {"threadId": "thr_cached", "beforeTurnId": "turn_2"})
        self.assertEqual(clean_ids, ["thr_cached"])

    async def test_resume_failure_marks_old_thread_broken_and_falls_back_to_start(self):
        messages = [
            {"id": 1, "result": {"userAgent": "test"}},
            {"id": 2, "error": {"message": "thread not found"}},
            {"id": 3, "result": {"thread": {"id": "thr_new"}}},
            {"id": 4, "result": {"turn": {"id": "turn_new"}}},
            {"method": "item/agentMessage/delta", "params": {"itemId": "msg_1", "delta": "ok"}},
            {"method": "turn/completed", "params": {"turn": {"id": "turn_new", "status": "completed"}}},
            {"id": 5, "result": {"thread": {"id": "thr_new"}}},
        ]
        process = _FakeProcess(messages)
        clean_ids = []
        broken_ids = []

        async def spawn(*_args, **_kwargs):
            return process

        events = [
            event
            async for event in stream_codex_app_server(
                ["node", "codex.js", "app-server", "--stdio"],
                env={},
                cwd="codex-home",
                model="gpt-6.3-astra",
                prompt="prompt",
                image_paths=[],
                reasoning_summary="detailed",
                persist_thread=True,
                resume_thread_id="thr_stale",
                on_thread_clean=clean_ids.append,
                on_thread_broken=broken_ids.append,
                spawn=spawn,
            )
        ]

        self.assertTrue(any(event.kind == "completed" for event in events))
        sent = process.stdin.messages
        self.assertEqual(
            [m.get("method") for m in sent],
            ["initialize", "initialized", "thread/resume", "thread/start", "turn/start", "thread/revert"],
        )
        self.assertFalse(sent[3]["params"]["ephemeral"])
        self.assertEqual(broken_ids, ["thr_stale"])
        self.assertEqual(clean_ids, ["thr_new"])

    async def test_revert_failure_keeps_completed_reply_deletes_and_marks_broken(self):
        messages = _happy_messages() + [
            {"id": 4, "error": {"message": "revert unsupported"}},
            {"id": 5, "result": {}},
        ]
        process = _FakeProcess(messages)
        clean_ids = []
        broken_ids = []

        async def spawn(*_args, **_kwargs):
            return process

        events = [
            event
            async for event in stream_codex_app_server(
                ["node", "codex.js", "app-server", "--stdio"],
                env={},
                cwd="codex-home",
                model="gpt-6.3-astra",
                prompt="prompt",
                image_paths=[],
                reasoning_summary="detailed",
                persist_thread=True,
                on_thread_clean=clean_ids.append,
                on_thread_broken=broken_ids.append,
                spawn=spawn,
            )
        ]

        self.assertEqual("".join(e.text for e in events if e.kind == "text_delta"), "你好，宝宝。")
        self.assertTrue(any(e.kind == "completed" for e in events))
        sent = process.stdin.messages
        self.assertEqual(sent[4]["method"], "thread/revert")
        self.assertEqual(sent[5]["method"], "thread/delete")
        self.assertEqual(sent[5]["params"], {"threadId": "thr_1"})
        self.assertEqual(clean_ids, [])
        self.assertEqual(broken_ids, ["thr_1"])

    async def test_failed_turn_with_persist_thread_marks_broken_not_clean(self):
        messages = _happy_messages()[:3] + [
            {
                "method": "turn/completed",
                "params": {"turn": {"id": "turn_1", "status": "failed", "error": {"message": "boom"}}},
            }
        ]
        process = _FakeProcess(messages)
        clean_ids = []
        broken_ids = []

        async def spawn(*_args, **_kwargs):
            return process

        with self.assertRaisesRegex(CodexAppServerError, "boom"):
            async for _ in stream_codex_app_server(
                ["node", "codex.js", "app-server", "--stdio"],
                env={},
                cwd="codex-home",
                model="gpt-6.3-astra",
                prompt="prompt",
                image_paths=[],
                reasoning_summary="detailed",
                persist_thread=True,
                on_thread_clean=clean_ids.append,
                on_thread_broken=broken_ids.append,
                spawn=spawn,
            ):
                pass

        self.assertEqual(clean_ids, [])
        self.assertEqual(broken_ids, ["thr_1"])

    async def test_chat_turn_ignores_retryable_reconnect_errors_before_emitted_text(self):
        messages = [
            {"id": 1, "result": {"userAgent": "test"}},
            {"id": 2, "result": {"thread": {"id": "thr_1"}}},
            {"id": 3, "result": {"turn": {"id": "turn_1"}}},
            {
                "method": "item/agentMessage/delta",
                "params": {"itemId": "msg_old", "delta": "旧碎片"},
            },
            {
                "method": "error",
                "params": {
                    "willRetry": True,
                    "error": {"message": "Reconnecting... 1/5"},
                },
            },
            {
                "method": "error",
                "params": {
                    "willRetry": True,
                    "error": {
                        "message": "Falling back from WebSockets to HTTPS transport. Reconnecting... 2/5"
                    },
                },
            },
            {
                "method": "item/agentMessage/delta",
                "params": {"itemId": "msg_new", "delta": "你好，小鬣狗。"},
            },
            {
                "method": "item/completed",
                "params": {
                    "item": {"type": "agentMessage", "id": "msg_new", "text": "你好，小鬣狗。"}
                },
            },
            {
                "method": "turn/completed",
                "params": {"turn": {"id": "turn_1", "status": "completed", "items": []}},
            },
            {"id": 4, "result": {"thread": {"id": "thr_1"}}},
        ]
        process = _FakeProcess(messages)
        clean_ids = []
        broken_ids = []

        async def spawn(*_args, **_kwargs):
            return process

        events = [
            event
            async for event in stream_codex_app_server(
                ["node", "codex.js", "app-server", "--stdio"],
                env={},
                cwd="codex-home",
                model="gpt-6.3-astra",
                prompt="prompt",
                image_paths=[],
                reasoning_summary="detailed",
                persist_thread=True,
                on_thread_clean=clean_ids.append,
                on_thread_broken=broken_ids.append,
                spawn=spawn,
            )
        ]

        text = "".join(event.text for event in events if event.kind == "text_delta")
        self.assertEqual(text, "你好，小鬣狗。")
        self.assertNotIn("旧碎片", text)
        self.assertNotIn("Reconnecting", text)
        self.assertTrue(any(event.kind == "activity" for event in events))
        self.assertEqual(clean_ids, ["thr_1"])
        self.assertEqual(broken_ids, [])

    async def test_chat_turn_aborts_cleanly_without_reconnecting_text_if_disconnect_happens_after_emitted_text(self):
        messages = _happy_messages()[:3] + [
            {
                "method": "item/agentMessage/delta",
                "params": {
                    "itemId": "msg_1",
                    "delta": "这是一段已经超过二十四个字符并成功推送给前端气泡的正文内容。",
                },
            },
            {
                "method": "error",
                "params": {
                    "willRetry": True,
                    "error": {"message": "Reconnecting... 1/5"},
                },
            },
        ]
        process = _FakeProcess(messages)

        async def spawn(*_args, **_kwargs):
            return process

        with self.assertRaises(CodexAppServerError) as ctx:
            async for _ in stream_codex_app_server(
                ["node", "codex.js", "app-server", "--stdio"],
                env={},
                cwd="codex-home",
                model="gpt-6.3-astra",
                prompt="prompt",
                image_paths=[],
                reasoning_summary="detailed",
                image_results=False,
                spawn=spawn,
            ):
                pass

        self.assertIn("连接中断", str(ctx.exception))
        self.assertNotIn("Reconnecting", str(ctx.exception))

    async def test_terminal_reconnecting_error_message_is_normalized(self):
        messages = _happy_messages()[:3] + [
            {
                "method": "error",
                "params": {
                    "willRetry": False,
                    "error": {"message": "Reconnecting... 5/5"},
                },
            }
        ]
        process = _FakeProcess(messages)

        async def spawn(*_args, **_kwargs):
            return process

        with self.assertRaises(CodexAppServerError) as ctx:
            async for _ in stream_codex_app_server(
                ["node", "codex.js", "app-server", "--stdio"],
                env={},
                cwd="codex-home",
                model="gpt-6.3-astra",
                prompt="prompt",
                image_paths=[],
                reasoning_summary="detailed",
                spawn=spawn,
            ):
                pass

        self.assertEqual(str(ctx.exception), "连接中断，自动重连未成功")


if __name__ == "__main__":
    unittest.main()
