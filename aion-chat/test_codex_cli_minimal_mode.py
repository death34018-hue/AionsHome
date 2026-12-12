import json
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch


ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import ai_providers
from codex_app_server import CodexAppServerEvent
from stream_safety import StreamActivity


def _config_overrides(command):
    return [
        command[index + 1]
        for index, value in enumerate(command[:-1])
        if value == "-c"
    ]


class CodexCliMinimalModeTests(unittest.TestCase):
    def test_many_skills_stay_disabled_without_exceeding_windows_command_limit(self):
        skill_files = tuple(
            str(Path(f"C:/profiles/plugins/cache/example-plugin-{index}/skills/example/SKILL.md").resolve())
            for index in range(600)
        )
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            patch.object(ai_providers, "_CODEX_HOME", str(Path(tmpdir) / "desktop")),
            patch.object(ai_providers, "_CODEX_CHAT_HOME", tmpdir),
            patch.object(ai_providers, "_discover_codex_skill_files", return_value=skill_files),
            patch.object(ai_providers, "prepare_chat_model_catalog"),
        ):
            env = ai_providers._build_codex_chat_environment()
            commands = [
                ai_providers._build_codex_chat_command("node", "codex.js", "workspace", "gpt-6.1-sol"),
                ai_providers._build_codex_sentinel_command("node", "codex.js"),
            ]
            for command in commands:
                self.assertLess(len(subprocess.list2cmdline(command)), 32767)
            config = tomllib.loads((Path(env["CODEX_HOME"]) / "config.toml").read_text(encoding="utf-8"))
            self.assertEqual({item["path"] for item in config["skills"]["config"]}, set(skill_files))
            self.assertTrue(all(not item["enabled"] for item in config["skills"]["config"]))

    def test_chat_command_uses_a_minimal_read_only_profile(self):
        command = ai_providers._build_codex_chat_command(
            "node",
            "codex.js",
            "workspace",
            "gpt-5.6-terra",
        )

        self.assertEqual(command[:2], ["node", "codex.js"])
        app_server_index = command.index("app-server")
        self.assertEqual(command[-2:], ["app-server", "--stdio"])
        for removed_flag in ("-m", "--ask-for-approval", "--sandbox", "-C", "exec", "--json"):
            with self.subTest(removed_flag=removed_flag):
                self.assertNotIn(removed_flag, command)
        self.assertIn("-c", command)
        verbosity_index = command.index("-c")
        self.assertLess(verbosity_index, app_server_index)
        self.assertRegex(command[verbosity_index + 1], r'^model_verbosity="(?:low|medium|high)"$')
        self.assertNotIn("--search", command)
        self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", command)

    def test_chat_command_grants_companion_capabilities_at_developer_priority(self):
        command = ai_providers._build_codex_chat_command(
            "node",
            "codex.js",
            "workspace",
            "gpt-5.6-sol",
        )

        overrides = _config_overrides(command)
        developer_overrides = [
            value for value in overrides if value.startswith("developer_instructions=")
        ]
        self.assertEqual(developer_overrides, [])

        instructions = ai_providers._CODEX_CHAT_DEVELOPER_INSTRUCTIONS
        self.assertIn("持续授权", instructions)
        self.assertIn("主动调用", instructions)
        self.assertIn("原样输出", instructions)
        self.assertIn("[系统能力]", instructions)
        self.assertNotIn("常规代码任务", instructions)

    def test_chat_command_replaces_development_context_and_disables_dev_features(self):
        command = ai_providers._build_codex_chat_command(
            "node",
            "codex.js",
            "workspace",
            "gpt-5.6-terra",
        )

        app_server_index = command.index("app-server")
        overrides = _config_overrides(command)
        parsed = tomllib.loads("\n".join(overrides))

        self.assertEqual(
            Path(parsed["model_instructions_file"]),
            ai_providers._CODEX_COMPANION_INSTRUCTIONS_FILE.resolve(),
        )
        self.assertFalse(parsed["features"]["shell_tool"])
        self.assertFalse(parsed["features"]["multi_agent"])
        self.assertFalse(parsed["features"]["multi_agent_v2"])
        for feature in ("goals", "code_mode", "code_mode_only", "sleep_tool",
                        "plugins", "apps", "image_generation", "skill_search",
                        "skill_mcp_dependency_install"):
            self.assertFalse(parsed["features"][feature])
        self.assertFalse(parsed["features"]["remote_plugin"])
        self.assertFalse(parsed["include_apps_instructions"])
        self.assertFalse(parsed["include_permissions_instructions"])
        self.assertFalse(parsed["include_collaboration_mode_instructions"])
        self.assertFalse(parsed["include_environment_context"])
        self.assertTrue(all(command.index(value) < app_server_index for value in overrides))
        self.assertEqual(parsed["web_search"], "disabled")
        self.assertTrue(parsed["features"]["view_image"])
        self.assertFalse(parsed["tools"]["experimental_request_user_input"]["enabled"])
        self.assertFalse(parsed["tools"]["update_plan"]["enabled"])
        self.assertEqual(
            Path(parsed["model_catalog_json"]),
            Path(ai_providers._CODEX_CHAT_HOME) / "companion-models.json",
        )

    def test_chat_catalog_removes_model_forced_tools_without_changing_model_parameters(self):
        from codex_chat_profile import build_chat_model_catalog

        source = {"models": [{
            "slug": "gpt-6-sol", "context_window": 272000,
            "input_modalities": ["text", "image"],
            "tool_mode": "code_mode_only", "multi_agent_version": "v2",
            "experimental_supported_tools": ["clock", "send_user_message_async"],
            "apply_patch_tool_type": "freeform", "supports_search_tool": True,
        }]}
        original = json.dumps(source)
        model = build_chat_model_catalog(source)["models"][0]
        self.assertEqual(model["slug"], "gpt-6-sol")
        self.assertEqual(model["context_window"], 272000)
        self.assertEqual(model["input_modalities"], ["text", "image"])
        self.assertEqual(model["tool_mode"], "disabled")
        self.assertIsNone(model["multi_agent_version"])
        self.assertIsNone(model["apply_patch_tool_type"])
        self.assertEqual(model["experimental_supported_tools"], [])
        self.assertFalse(model["supports_search_tool"])
        self.assertEqual(json.dumps(source), original)

    def test_real_cli_prompt_omits_multi_agent_guidance(self):
        script = ai_providers._CODEX_SCRIPT
        if not script or not Path(script).is_file():
            self.skipTest("bundled Codex CLI is unavailable")

        with tempfile.TemporaryDirectory() as tmpdir:
            from codex_chat_profile import prepare_chat_model_catalog
            prepare_chat_model_catalog(Path(tmpdir), "node", script)
            with patch.object(ai_providers, "_CODEX_CHAT_HOME", tmpdir):
                command = ai_providers._build_codex_chat_command(
                    "node", script, ai_providers._CODEX_WORKSPACE, "",
                )
                ai_providers._build_codex_chat_environment()
            command = command[:-2] + ["debug", "prompt-input", "hello"]
            env = {
                **os.environ,
                "CODEX_HOME": tmpdir,
                "HOME": tmpdir,
                "USERPROFILE": tmpdir,
                "NO_COLOR": "1",
            }
            completed = subprocess.run(
                command,
                cwd=ai_providers._CODEX_WORKSPACE,
                env=env,
                capture_output=True,
                check=True,
            )

        items = json.loads(completed.stdout.decode("utf-8"))
        prompt_text = "\n".join(
            part.get("text", "")
            for item in items
            for part in item.get("content", [])
            if part.get("type") == "input_text"
        )
        self.assertNotIn("primary agent in a team of agents", prompt_text)
        self.assertNotIn("Do not spawn sub-agents unless", prompt_text)

    def test_companion_base_prompt_is_short_generic_and_non_coding(self):
        text = ai_providers._CODEX_COMPANION_INSTRUCTIONS_FILE.read_text(
            encoding="utf-8"
        )

        self.assertLess(len(text), 1000)
        for hardcoded_name in ("Aion", "Ithil", "Connor"):
            with self.subTest(hardcoded_name=hardcoded_name):
                self.assertNotIn(hardcoded_name.casefold(), text.casefold())
        self.assertIn("Do not inspect the workspace", text)
        self.assertIn("Never invent", text)

    def test_skill_discovery_finds_exact_skill_files_once_in_stable_order(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            alpha = root / "z-root" / "alpha" / "SKILL.md"
            beta = root / "a-root" / "beta" / "SKILL.md"
            alpha.parent.mkdir(parents=True)
            beta.parent.mkdir(parents=True)
            alpha.write_text("alpha", encoding="utf-8")
            beta.write_text("beta", encoding="utf-8")

            actual = ai_providers._find_codex_skill_files(
                [root / "z-root", root / "missing", root / "a-root", root / "z-root"]
            )
            expected = tuple(
                sorted({str(alpha.resolve()), str(beta.resolve())}, key=os.path.normcase)
            )

        self.assertEqual(actual, expected)

    def test_chat_environment_syncs_auth_to_an_isolated_home(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            desktop_home = Path(tmpdir) / "desktop-codex"
            chat_home = Path(tmpdir) / "chat-codex"
            desktop_home.mkdir()
            (desktop_home / "auth.json").write_text('{"token":"test"}', encoding="utf-8")
            desktop_config = desktop_home / "config.toml"
            desktop_config.write_text('model = "desktop-model"', encoding="utf-8")

            with (
                patch.object(ai_providers, "_CODEX_HOME", str(desktop_home)),
                patch.object(ai_providers, "_CODEX_CHAT_HOME", str(chat_home)),
                patch.object(ai_providers, "prepare_chat_model_catalog", create=True),
                patch.object(ai_providers, "_discover_codex_skill_files", return_value=()),
            ):
                env = ai_providers._build_codex_chat_environment({
                    "PATH": "test", "CODEX_APP_TOOLS_PIPE_PATH": "desktop-pipe",
                    "CODEX_PERMISSION_PROFILE": "desktop-profile",
                    "CODEX_THREAD_ID": "desktop-thread",
                })

            self.assertEqual((chat_home / "auth.json").read_text(encoding="utf-8"), '{"token":"test"}')
            self.assertEqual(env["CODEX_HOME"], str(chat_home))
            self.assertEqual(env["HOME"], str(chat_home.parent))
            self.assertEqual(env["USERPROFILE"], str(chat_home.parent))
            self.assertEqual(env["NO_COLOR"], "1")
            self.assertNotIn("CODEX_APP_TOOLS_PIPE_PATH", env)
            self.assertNotIn("CODEX_PERMISSION_PROFILE", env)
            self.assertNotIn("CODEX_THREAD_ID", env)
            self.assertEqual(
                desktop_config.read_text(encoding="utf-8"),
                'model = "desktop-model"',
            )
            self.assertEqual(
                tomllib.loads((chat_home / "config.toml").read_text(encoding="utf-8")),
                {"skills": {"config": []}},
            )
            self.assertFalse((chat_home / "models_cache.json").exists())
            self.assertFalse((chat_home / "skills").exists())


class CodexCliMinimalModeAsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_companion_prompt_does_not_spawn_codex(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            missing_prompt = Path(tmpdir) / "missing.md"
            with (
                patch.object(ai_providers, "_CODEX_SCRIPT", "codex.js"),
                patch.object(
                    ai_providers,
                    "_CODEX_COMPANION_INSTRUCTIONS_FILE",
                    missing_prompt,
                ),
            ):
                chunks = [
                    chunk
                    async for chunk in ai_providers.call_codex_cli(
                        [{"role": "user", "content": "hello"}],
                        "gpt-5.6-terra",
                    )
                ]

        self.assertEqual(len(chunks), 1)
        self.assertIn("陪伴模式基础指令文件缺失", chunks[0])

    async def test_app_server_events_map_to_existing_stream_contract(self):
        async def fake_stream(*_args, **_kwargs):
            yield CodexAppServerEvent("activity")
            yield CodexAppServerEvent("reasoning_delta", text="检查上下文")
            yield CodexAppServerEvent("text_delta", text="你")
            yield CodexAppServerEvent("text_delta", text="好")
            yield CodexAppServerEvent(
                "usage",
                usage={
                    "inputTokens": 10,
                    "cachedInputTokens": 2,
                    "outputTokens": 7,
                    "reasoningOutputTokens": 3,
                    "totalTokens": 17,
                },
            )
            yield CodexAppServerEvent("completed")

        meta = {}
        with (
            patch.object(ai_providers, "_CODEX_SCRIPT", "codex.js"),
            patch.object(
                ai_providers,
                "_CODEX_COMPANION_INSTRUCTIONS_FILE",
                Path(__file__),
            ),
            patch.object(ai_providers, "stream_codex_app_server", fake_stream),
            patch.object(ai_providers, "_build_codex_chat_environment", return_value={}),
        ):
            chunks = [
                chunk
                async for chunk in ai_providers.call_codex_cli(
                    [{"role": "user", "content": "hello"}],
                    "gpt-5.6-sol",
                    meta,
                )
            ]

        self.assertIsInstance(chunks[0], StreamActivity)
        self.assertIsInstance(chunks[1], StreamActivity)
        self.assertEqual(chunks[2:], ["你", "好", StreamActivity()])
        self.assertEqual(meta["reasoning_content"], "检查上下文")
        self.assertEqual(meta["prompt_tokens"], 10)
        self.assertEqual(meta["completion_tokens"], 7)
        self.assertEqual(meta["raw"]["completion_tokens_details"]["reasoning_tokens"], 3)

    async def test_call_codex_cli_lifts_leading_system_messages_to_developer_instructions(self):
        captured = {}
        recorded = {}

        async def fake_stream(*_args, **kwargs):
            captured.update(kwargs)
            yield CodexAppServerEvent("text_delta", text="收到")
            yield CodexAppServerEvent("completed")

        async def fake_record_cli_prompt(prompt, **kwargs):
            recorded["prompt"] = prompt
            recorded.update(kwargs)

        messages = [
            {"role": "system", "content": "[你的角色设定]\nConnor 设定"},
            {"role": "system", "content": "[用户信息]\n用户资料"},
            {"role": "user", "content": "[系统能力]\n能力列表"},
            {"role": "assistant", "content": "好的，需要时我会使用这些指令。"},
            {"role": "user", "content": "晚上好"},
        ]

        with (
            patch.object(ai_providers, "_CODEX_SCRIPT", "codex.js"),
            patch.object(ai_providers, "_CODEX_COMPANION_INSTRUCTIONS_FILE", Path(__file__)),
            patch.object(ai_providers, "stream_codex_app_server", fake_stream),
            patch.object(ai_providers, "_build_codex_chat_environment", return_value={}),
            patch.object(ai_providers, "record_cli_prompt", fake_record_cli_prompt),
        ):
            chunks = [
                chunk
                async for chunk in ai_providers.call_codex_cli(messages, "gpt-5.6-sol")
            ]

        self.assertEqual(chunks, ["收到"])
        expected_dev = (
            "[你的角色设定]\nConnor 设定\n\n"
            "[用户信息]\n用户资料\n\n"
            f"{ai_providers._CODEX_CHAT_DEVELOPER_INSTRUCTIONS}"
        )
        self.assertEqual(captured["developer_instructions"], expected_dev)
        self.assertNotIn("Connor 设定", captured["prompt"])
        self.assertNotIn("用户资料", captured["prompt"])
        self.assertIn("[系统能力]\n能力列表", captured["prompt"])
        self.assertNotIn("好的，需要时我会使用这些指令。", captured["prompt"])
        self.assertIn("[User]\n晚上好", captured["prompt"])
        self.assertEqual(recorded["prompt"], captured["prompt"])
        self.assertEqual(recorded["developer"], expected_dev)

    async def test_call_codex_cli_keeps_developer_rules_when_no_leading_system_messages(self):
        captured = {}

        async def fake_stream(*_args, **kwargs):
            captured.update(kwargs)
            yield CodexAppServerEvent("text_delta", text="好")
            yield CodexAppServerEvent("completed")

        with (
            patch.object(ai_providers, "_CODEX_SCRIPT", "codex.js"),
            patch.object(ai_providers, "_CODEX_COMPANION_INSTRUCTIONS_FILE", Path(__file__)),
            patch.object(ai_providers, "stream_codex_app_server", fake_stream),
            patch.object(ai_providers, "_build_codex_chat_environment", return_value={}),
            patch.object(ai_providers, "record_cli_prompt", AsyncMock()),
        ):
            chunks = [
                chunk
                async for chunk in ai_providers.call_codex_cli(
                    [{"role": "user", "content": "你好"}],
                    "gpt-5.6-sol",
                )
            ]

        self.assertEqual(chunks, ["好"])
        self.assertEqual(
            captured["developer_instructions"],
            ai_providers._CODEX_CHAT_DEVELOPER_INSTRUCTIONS,
        )
        self.assertIn("[User]\n你好", captured["prompt"])


    async def test_stream_ai_forwards_audio_only_for_audio_enabled_codex_models(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            voice_file = Path(tmpdir) / "voice.wav"
            voice_file.write_bytes(b"RIFF-unit")
            calls = []

            async def fake_stream(*_args, **kwargs):
                calls.append(kwargs)
                yield CodexAppServerEvent("text_delta", text="听到了")
                yield CodexAppServerEvent("completed")

            history = [{
                "role": "user",
                "content": "听一下",
                "attachments": [{"type": "voice", "url": "/uploads/voice.wav"}],
            }]
            with (
                patch.object(ai_providers, "_CODEX_SCRIPT", "codex.js"),
                patch.object(ai_providers, "_CODEX_COMPANION_INSTRUCTIONS_FILE", Path(__file__)),
                patch.object(ai_providers, "stream_codex_app_server", fake_stream),
                patch.object(ai_providers, "_build_codex_chat_environment", return_value={}),
                patch.object(ai_providers, "_resolve_attachment_path", return_value=voice_file),
                patch.object(ai_providers, "record_cli_prompt", AsyncMock()),
            ):
                _ = [
                    chunk
                    async for chunk in ai_providers.stream_ai(
                        history, "Codex-6.3-Astra", include_device_context=False
                    )
                ]
                _ = [
                    chunk
                    async for chunk in ai_providers.stream_ai(
                        history, "Codex-6.2-Sol", include_device_context=False
                    )
                ]

        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["audio_paths"], [str(voice_file.resolve())])
        self.assertNotIn("@", calls[0]["prompt"])
        self.assertEqual(calls[1]["audio_paths"], [])


class CodexRuntimeConfigTests(unittest.TestCase):
    def test_reasoning_summary_is_configurable_with_safe_auto_fallback(self):
        self.assertEqual(ai_providers._codex_reasoning_summary({}), "auto")
        for value in ("auto", "concise", "detailed", "none"):
            with self.subTest(value=value):
                self.assertEqual(
                    ai_providers._codex_reasoning_summary(
                        {"codex_reasoning_summary": value}
                    ),
                    value,
                )
        self.assertEqual(
            ai_providers._codex_reasoning_summary(
                {"codex_reasoning_summary": "unexpected"}
            ),
            "auto",
        )

    def test_concurrency_is_configurable_and_bounded(self):
        self.assertEqual(ai_providers._codex_max_concurrency({}), 2)
        self.assertEqual(
            ai_providers._codex_max_concurrency(
                {"codex_max_concurrent_requests": 1}
            ),
            1,
        )
        self.assertEqual(
            ai_providers._codex_max_concurrency(
                {"codex_max_concurrent_requests": 99}
            ),
            8,
        )

    def test_stream_activity_is_safe_for_legacy_string_collectors(self):
        activity = StreamActivity()
        self.assertIsInstance(activity, str)
        self.assertEqual("prefix" + activity, "prefix")


if __name__ == "__main__":
    unittest.main()
