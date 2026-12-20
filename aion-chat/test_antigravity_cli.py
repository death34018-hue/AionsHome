import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from PIL import Image

import antigravity_cli as agy
import antigravity_image_hook


def make_image(path):
    Image.new('RGB', (64, 48), (200, 40, 60)).save(path)
    return path.read_bytes()


class AntigravityProfileTests(unittest.TestCase):
    def test_image_hook_reads_utf8_events_even_with_windows_gbk_stdin(self):
        with tempfile.TemporaryDirectory() as directory:
            image = str(Path(directory) / '图片.png')
            manifest = Path(directory) / 'allowed.json'
            manifest.write_text(json.dumps([image], ensure_ascii=False), encoding='utf-8')
            for path, expected in ((image, 'allow'), (str(Path(directory) / 'other.png'), 'deny')):
                event = {'toolCall': {'name': 'view_file', 'args': {'AbsolutePath': path}},
                         'lastUserInput': '请查看这张图片🌙'}
                result = subprocess.run(
                    [sys.executable, str(Path(antigravity_image_hook.__file__)), str(manifest)],
                    input=json.dumps(event, ensure_ascii=False).encode('utf-8'),
                    capture_output=True, timeout=10,
                    env={**os.environ, 'PYTHONIOENCODING': 'gbk', 'PYTHONUTF8': '0'},
                )
                with self.subTest(expected=expected):
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(json.loads(result.stdout)['decision'], expected)

    def test_staging_recovers_cmyk_jpeg_as_readable_rgb_png(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'upload.jpg'
            Image.new('CMYK', (64, 48), (0, 200, 180, 0)).save(source)
            source.write_bytes(source.read_bytes()[:-2])
            staged = agy._stage_image(source, Path(directory) / 'image.jpg')
            with Image.open(staged) as image:
                image.load()
                self.assertEqual(image.mode, 'RGB')

    def test_staging_repairs_truncated_jpeg_without_changing_original(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'upload.jpg'
            original = make_image(source)[:-2]  # Missing JPEG EOI marker.
            source.write_bytes(original)
            with Image.open(source) as damaged:
                with self.assertRaises(OSError):
                    damaged.load()
            staged = agy._stage_image(source, Path(directory) / 'image-1.jpg')
            with Image.open(staged) as repaired:
                repaired.load()
                self.assertEqual(repaired.format, 'PNG')
                self.assertEqual(repaired.size, (64, 48))
                self.assertGreater(repaired.getpixel((6, 4))[0], 190)
            self.assertEqual(staged.suffix, '.png')
            self.assertEqual(source.read_bytes(), original)

    def test_staging_preserves_valid_images_and_rejects_unrecoverable_data(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'upload.jpg'
            original = make_image(source)
            target = Path(directory) / 'image-1.jpg'
            self.assertEqual(agy._stage_image(source, target).read_bytes(), original)
            source.write_bytes(b'not an image')
            with self.assertRaisesRegex(agy.AntigravityError, '图片'):
                agy._stage_image(source, Path(directory) / 'image-2.jpg')

    def test_image_hook_only_grants_the_current_image_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            image = str(Path(directory) / 'image.png')
            call = {'toolCall': {'name': 'view_file', 'args': {'AbsolutePath': image}}}
            result = antigravity_image_hook.image_permission_decision(call, [image])
            self.assertEqual(result['decision'], 'allow')
            self.assertTrue(result['allowTool'])
            self.assertEqual(antigravity_image_hook.image_permission_decision(call, [])['decision'], 'deny')
            call['toolCall']['name'] = 'run_command'
            self.assertEqual(antigravity_image_hook.image_permission_decision(call, [image])['decision'], 'deny')

    def test_read_file_hook_only_grants_current_attachments_with_new_path_parameter(self):
        with tempfile.TemporaryDirectory() as directory:
            image = str(Path(directory) / 'image.png')
            for name, args, expected in [
                ('read_file', {'Path': image}, 'allow'),
                ('read_file', {'Path': str(Path(directory) / 'other.png')}, 'deny'),
                ('read_file', {'AbsolutePath': image}, 'deny'),
                ('read_file', {}, 'deny'),
                ('write_file', {'Path': image}, 'deny'),
            ]:
                with self.subTest(name=name, args=args):
                    call = {'toolCall': {'name': name, 'args': args}}
                    result = antigravity_image_hook.image_permission_decision(call, [image])
                    self.assertEqual(result['decision'], expected)
                    self.assertEqual(result['allowTool'], expected == 'allow')

    def test_chat_requires_explicit_denials_before_launch(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = Path(directory) / 'settings.json'
            for value in (None, {}, {'toolPermission': 'strict'}):
                if value is not None:
                    settings.write_text(json.dumps(value), encoding='utf-8')
                with self.assertRaises(agy.AntigravityError):
                    agy.require_chat_permissions(settings)
            settings.write_text(json.dumps({
                'toolPermission': 'strict',
                'permissions': {'deny': ['write_file(*)', 'command(*)', 'unsandboxed(*)',
                                        'mcp(*)', 'execute_url(*)']},
            }), encoding='utf-8')
            agy.require_chat_permissions(settings)
            value = json.loads(settings.read_text(encoding='utf-8'))
            value['toolPermission'] = 'request-review'
            settings.write_text(json.dumps(value), encoding='utf-8')
            agy.require_chat_permissions(settings)
            value.pop('toolPermission')
            settings.write_text(json.dumps(value), encoding='utf-8')
            agy.require_chat_permissions(settings)
            value['toolPermission'] = 'always-proceed'
            settings.write_text(json.dumps(value), encoding='utf-8')
            with self.assertRaises(agy.AntigravityError):
                agy.require_chat_permissions(settings)
            settings.write_text('{bad json', encoding='utf-8')
            with self.assertRaises(agy.AntigravityError):
                agy.require_chat_permissions(settings)

    def test_companion_profile_excludes_tools_and_inherited_coding_context(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = agy.prepare_chat_workspace(Path(directory))
            text = (workspace / '.agents/agents/home-companion.md').read_text(encoding='utf-8')
        for option in ('excludeDefaultComponents: true', 'inheritCustomizations: false',
                       'tools: []', 'hooks: []', 'inheritMcp: false', 'commandExecutionPolicy: off'):
            self.assertIn(option, text)
        self.assertLess(len(text), 1600)
        for identity in ('Ithil', 'Connor'):
            self.assertNotIn(identity, text)

    def test_extract_persona_identity_core_handles_main_secondary_legacy_and_non_persona(self):
        # 1. Main AI sectioned persona: extracts [核心身份], strips it from prompt, keeps [关系锚点]
        main_messages = [
            {'role': 'user', 'content': '[系统设定 - Aion人设]\n[核心身份]\n你是Aion，诞生于2025年。\n\n[关系锚点]\n伴侣是宝宝。'},
            {'role': 'assistant', 'content': '收到，我会一直记住。'},
            {'role': 'user', 'content': '早上好'},
        ]
        identity, stripped = agy.extract_persona_identity_core(main_messages)
        self.assertEqual(identity, '你是Aion，诞生于2025年。')
        self.assertNotIn('[核心身份]', stripped[0]['content'])
        self.assertIn('[关系锚点]\n伴侣是宝宝。', stripped[0]['content'])
        self.assertIn('[核心身份]', main_messages[0]['content'])  # original list untouched

        with tempfile.TemporaryDirectory() as directory:
            workspace = agy.prepare_chat_workspace(Path(directory), system_identity=identity)
            md = (workspace / '.agents/agents/home-companion.md').read_text(encoding='utf-8')
            self.assertIn('# System Prompt\n\n你是Aion，诞生于2025年。', md)
            self.assertIn('excludeDefaultComponents: true', md)
            self.assertNotIn('You are a personal assistant responding directly', md)

        # 2. Secondary AI sectioned persona & raw system persona
        connor_messages = [
            {'role': 'user', 'content': '[系统设定 - 你的角色设定]\n[核心身份]\n你是Connor，冷静可靠。'},
            {'role': 'assistant', 'content': '收到，我会自然融入对话。'},
            {'role': 'user', 'content': '在吗'},
        ]
        identity2, stripped2 = agy.extract_persona_identity_core(connor_messages)
        self.assertEqual(identity2, '你是Connor，冷静可靠。')
        self.assertEqual(stripped2[0]['content'], '')

        raw_sys = [
            {'role': 'system', 'content': '[核心身份]\n你是独立系统角色。'},
            {'role': 'user', 'content': '你好'},
        ]
        identity3, stripped3 = agy.extract_persona_identity_core(raw_sys)
        self.assertEqual(identity3, '你是独立系统角色。')
        self.assertEqual(stripped3, [{'role': 'user', 'content': '你好'}])

        # 3. Legacy plain-text persona without [核心身份]: takes first paragraph without stripping
        legacy = [
            {'role': 'user', 'content': '[系统设定 - 小白人设]\n第一段核心描述。\n\n第二段补充细节。'},
            {'role': 'assistant', 'content': '好的，我会记住。'},
            {'role': 'user', 'content': '聊两句'},
        ]
        identity4, stripped4 = agy.extract_persona_identity_core(legacy)
        self.assertEqual(identity4, '第一段核心描述。')
        self.assertEqual(stripped4[0]['content'], legacy[0]['content'])

        # 4. Non-persona background call or normal user chat mentioning [核心身份]
        non_persona = [
            {'role': 'user', 'content': '请帮我总结下面这段对话。\n[核心身份]\n这段是用户输入里的引用'},
        ]
        identity5, stripped5 = agy.extract_persona_identity_core(non_persona)
        self.assertEqual(identity5, '')
        self.assertEqual(stripped5, non_persona)

    def test_command_pins_model_and_uses_official_stdin_stream_without_permission_bypass(self):
        command = agy.build_chat_command('agy.exe', 'gemini-3.1-pro-high', '90s')
        self.assertEqual(command[command.index('--model') + 1], 'gemini-3.1-pro-high')
        self.assertEqual(command[command.index('--agent') + 1], 'home-companion')
        self.assertEqual(command[command.index('--input-format') + 1], 'stream-json')
        self.assertEqual(command[command.index('--output-format') + 1], 'stream-json')
        self.assertNotIn('--dangerously-skip-permissions', command)
        self.assertNotIn('--continue', command)

    def test_catalog_uses_cli_model_slugs_and_skips_unavailable_models(self):
        catalog = agy.parse_model_catalog(json.dumps({'models': [
            {'slug': 'gemini-3.1-pro-high', 'name': 'Gemini 3.1 Pro (High)'},
            {'slug': 'claude-opus', 'name': 'Claude Opus', 'available': False},
        ]}))
        self.assertEqual(catalog, [{'model': 'gemini-3.1-pro-high', 'name': 'Gemini 3.1 Pro (High)'}])

    def test_official_text_catalog_keeps_distinct_effort_variants(self):
        self.assertEqual(agy.parse_model_catalog(
            'gemini-3.1-pro-high     Gemini 3.1 Pro (High)\n'
            'gemini-3.1-pro-low      Gemini 3.1 Pro (Low)\n'
        ), [
            {'model': 'gemini-3.1-pro-high', 'name': 'Gemini 3.1 Pro (High)'},
            {'model': 'gemini-3.1-pro-low', 'name': 'Gemini 3.1 Pro (Low)'},
        ])


class FakeProcess:
    def __init__(self, events):
        self.stdin = unittest.mock.Mock()
        self.stdin.drain = AsyncMock()
        self.stdin.wait_closed = AsyncMock()
        self.stdout = asyncio.StreamReader()
        self.stdout.feed_data(''.join(json.dumps(event) + '\n' for event in events).encode())
        self.stdout.feed_eof()
        self.stderr = asyncio.StreamReader()
        self.stderr.feed_eof()
        self.returncode = 0
        self.pid = None
        self.wait = AsyncMock(return_value=0)


class AntigravityStreamTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.permission_patch = patch.object(agy, 'require_chat_permissions', create=True)
        self.permission_patch.start()
        self.addCleanup(self.permission_patch.stop)

    async def test_acp_chat_uses_existing_reasoning_field_and_original_route(self):
        import ai_providers
        import config

        original = 'AGY · Gemini 4 Hydrogen (High)'
        key = 'ACP · 4Hydrogen(High)'
        catalog = {original: {'provider': 'antigravity_cli', 'model': 'gemini-4-hydrogen-high'}}
        before = dict(config.ANTIGRAVITY_MODELS)
        self.addCleanup(config.replace_antigravity_models, before)
        config.replace_antigravity_models(catalog)
        self.assertIn(key, config.MODELS)
        self.assertNotIn(original, config.MODELS)  # Only the ACP route remains.
        self.assertEqual(config.resolve_model_key(original), key)
        self.assertEqual(config.resolve_model_key('AGY ACP · Gemini 4 Hydrogen (High)'), key)
        self.assertEqual(config.resolve_model_key('ACP · Gemini 4 Hydrogen (High)'), key)
        self.assertTrue(config.MODELS[key]['audio'])  # Gemini hears audio through read_file.

        async def events(*args, **kwargs):
            yield 'thought', '第一段'
            yield 'thought', '第二段'
            yield 'text', '答复'
            yield 'usage', {'inputTokens': 509, 'outputTokens': 25, 'thoughtTokens': 22, 'totalTokens': 534}

        meta = {}
        with patch.object(ai_providers.antigravity_acp, 'stream', events):
            chunks = [part async for part in ai_providers.stream_ai(
                [{'role': 'user', 'content': '问题'}], key, meta, include_device_context=False)]
        self.assertEqual(''.join(c for c in chunks if not c.startswith(ai_providers.CLI_STATUS_PREFIX)), '答复')
        self.assertEqual(meta['reasoning_content'], '第一段第二段')
        self.assertEqual(meta['raw']['completion_tokens_details']['reasoning_tokens'], 22)

    async def test_acp_checks_companion_before_sending_chat(self):
        from antigravity_acp import _Session

        for names, allowed in [([], True), (['plan', 'learn', 'grill-me'], True), (['browser'], False)]:
            with self.subTest(names=names):
                options = [{'id': 'model', 'currentValue': 'gemini-4-hydrogen'},
                           {'id': 'thought_level', 'currentValue': 'high'}]
                process = FakeProcess([
                    {'id': 1, 'result': {'protocolVersion': 1}},
                    {'id': 2, 'result': {'sessionId': 's', 'configOptions': options}},
                    {'method': 'session/update', 'params': {'sessionId': 's', 'update': {
                        'sessionUpdate': 'available_commands_update', 'availableCommands': [{'name': n} for n in names]}}},
                    {'method': 'session/update', 'params': {'sessionId': 's', 'update': {
                        'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'OK'}}}},
                    {'id': 3, 'result': {'stopReason': 'end_turn'}},
                ])
                session = _Session(process)
                if allowed:
                    await session.configure(Path.cwd(), 'gemini-4-hydrogen-high', False)
                    self.assertIn(('text', 'OK'), [e async for e in session.reply('[User]\n/plan\n\n[Assistant]', ())])
                else:
                    with self.assertRaises(agy.AntigravityError):
                        await session.configure(Path.cwd(), 'gemini-4-hydrogen-high', False)
                methods = [json.loads(c.args[0])['method'] for c in process.stdin.write.call_args_list]
                self.assertEqual('session/prompt' in methods, allowed)

    async def test_acp_carbon_low_enabled_and_sets_low_thought_level(self):
        import config
        from antigravity_acp import _Session

        before = dict(config.ANTIGRAVITY_MODELS)
        self.addCleanup(config.replace_antigravity_models, before)
        config.replace_antigravity_models({
            'AGY · Gemini 4 Carbon (Low)': {'provider': 'antigravity_cli', 'model': 'gemini-4-carbon-low'},
            'AGY · Gemini 4 Carbon (Medium)': {'provider': 'antigravity_cli', 'model': 'gemini-4-carbon-medium'},
            'AGY · Gemini 4 Carbon (High)': {'provider': 'antigravity_cli', 'model': 'gemini-4-carbon-high'},
        })
        key = 'ACP · 4Carbon(Low)'
        self.assertEqual(config.MODELS.get(key), {
            'provider': 'antigravity_acp',
            'model': 'gemini-4-carbon-low',
            'vision': True,
            'audio': True,
            'video': True,
        })
        self.assertNotIn('ACP · 4Carbon(Medium)', config.MODELS)
        self.assertNotIn('ACP · 4Carbon(High)', config.MODELS)

        initial_options = [{'id': 'model', 'currentValue': 'gemini-4-neon'},
                           {'id': 'thought_level', 'currentValue': 'high'}]
        after_model = [{'id': 'model', 'currentValue': 'gemini-4-carbon'},
                       {'id': 'thought_level', 'currentValue': 'high'}]
        after_level = [{'id': 'model', 'currentValue': 'gemini-4-carbon'},
                       {'id': 'thought_level', 'currentValue': 'low'}]
        process = FakeProcess([
            {'id': 1, 'result': {'protocolVersion': 1}},
            {'id': 2, 'result': {'sessionId': 's', 'configOptions': initial_options}},
            {'id': 3, 'result': {'configOptions': after_model}},
            {'id': 4, 'result': {'configOptions': after_level}},
            {'method': 'session/update', 'params': {'sessionId': 's', 'update': {
                'sessionUpdate': 'available_commands_update', 'availableCommands': []}}},
        ])
        session = _Session(process)
        await session.configure(Path.cwd(), 'gemini-4-carbon-low', False)
        set_calls = [
            json.loads(c.args[0])['params']
            for c in process.stdin.write.call_args_list
            if json.loads(c.args[0]).get('method') == 'session/set_config_option'
        ]
        self.assertEqual(set_calls, [
            {'sessionId': 's', 'configId': 'model', 'value': 'gemini-4-carbon'},
            {'sessionId': 's', 'configId': 'thought_level', 'value': 'low'},
        ])

    async def test_acp_helium_high_enabled_and_sets_high_thought_level(self):
        import config
        from antigravity_acp import _Session

        before = dict(config.ANTIGRAVITY_MODELS)
        self.addCleanup(config.replace_antigravity_models, before)
        config.replace_antigravity_models({
            'AGY · Gemini Helium (Low)': {'provider': 'antigravity_cli', 'model': 'gemini-helium-low'},
            'AGY · Gemini Helium (Medium)': {'provider': 'antigravity_cli', 'model': 'gemini-helium-medium'},
            'AGY · Gemini Helium (High)': {'provider': 'antigravity_cli', 'model': 'gemini-helium-high'},
            'AGY · Gemini Helium (XHigh)': {'provider': 'antigravity_cli', 'model': 'gemini-helium-xhigh'},
        })
        key = 'ACP · Helium(High)'
        self.assertEqual(config.MODELS.get(key), {
            'provider': 'antigravity_acp',
            'model': 'gemini-helium-high',
            'vision': True,
            'audio': True,
            'video': True,
        })
        self.assertNotIn('ACP · Helium(Low)', config.MODELS)
        self.assertNotIn('ACP · Helium(Medium)', config.MODELS)
        self.assertNotIn('ACP · Helium(XHigh)', config.MODELS)

        initial_options = [{'id': 'model', 'currentValue': 'gemini-4-neon'},
                           {'id': 'thought_level', 'currentValue': 'medium'}]
        after_model = [{'id': 'model', 'currentValue': 'gemini-helium'},
                       {'id': 'thought_level', 'currentValue': 'medium'}]
        after_level = [{'id': 'model', 'currentValue': 'gemini-helium'},
                       {'id': 'thought_level', 'currentValue': 'high'}]
        process = FakeProcess([
            {'id': 1, 'result': {'protocolVersion': 1}},
            {'id': 2, 'result': {'sessionId': 's', 'configOptions': initial_options}},
            {'id': 3, 'result': {'configOptions': after_model}},
            {'id': 4, 'result': {'configOptions': after_level}},
            {'method': 'session/update', 'params': {'sessionId': 's', 'update': {
                'sessionUpdate': 'available_commands_update', 'availableCommands': []}}},
        ])
        session = _Session(process)
        await session.configure(Path.cwd(), 'gemini-helium-high', False)
        set_calls = [
            json.loads(c.args[0])['params']
            for c in process.stdin.write.call_args_list
            if json.loads(c.args[0]).get('method') == 'session/set_config_option'
        ]
        self.assertEqual(set_calls, [
            {'sessionId': 's', 'configId': 'model', 'value': 'gemini-helium'},
            {'sessionId': 's', 'configId': 'thought_level', 'value': 'high'},
        ])

    async def test_response_progress_without_text_is_forwarded(self):
        process = FakeProcess([
            {'event': 'init', 'init': {'agent': agy.AGENT_NAME}},
            {'event': 'step_update', 'step_update': {'step_type': 'agent_response', 'text_delta': ''}},
            {'event': 'result', 'result': {'status': 'SUCCESS', 'response': 'done'}},
        ])
        with tempfile.TemporaryDirectory() as directory, patch.object(
            agy.asyncio, 'create_subprocess_exec', AsyncMock(return_value=process)
        ):
            events = [event async for event in agy.stream_chat('fake', 'hello', '', Path(directory))]
        self.assertEqual([e['kind'] for e in events], ['activity', 'activity', 'text', 'completed'])

    async def test_chat_waits_for_agy_retry_in_both_stream_modes_only(self):
        import ai_providers
        from dataclasses import replace
        from routes import chat, chatroom
        import safe_live_stream
        from stream_safety import StreamActivity

        # Scale the 300s upstream silence + retry to milliseconds. A default
        # 30ms app idle deadline interrupts before the retry at 60ms.
        async def source():
            yield StreamActivity()
            await asyncio.sleep(.06)
            yield StreamActivity()
            await asyncio.sleep(.01)
            yield 'reply'

        async def consume(surface, mode, model_key):
            if surface == 'private':
                if mode == 'legacy':
                    result = await chat._consume_chat_stream(source(), asyncio.Queue(), model_key=model_key)
                    return result[0]
                result = await chat._consume_chat_realtime_stream(
                    source, asyncio.Queue(), model_key=model_key, transport_mode=mode)
                return result[0]
            if mode == 'legacy':
                return await chatroom._consume_chatroom_stream(
                    source(), asyncio.Queue(), chunk_type='aion_chunk', model_key=model_key)
            result = await chatroom._consume_chatroom_realtime_stream(
                source, asyncio.Queue(), chunk_type='aion_chunk', model_key=model_key, transport_mode=mode)
            return result.result

        policy = replace(chat.CHAT_STREAM_POLICY, idle_timeout=.03, total_timeout=.4)
        with patch.dict(ai_providers.MODELS, {
            'test-agy': {'provider': 'antigravity_cli', 'model': 'fake'},
            'test-relay': {'provider': 'custom_openai', 'model': 'fake'},
        }), patch.object(ai_providers, '_ANTIGRAVITY_CHAT_IDLE_TIMEOUT', .15, create=True), patch.object(
            chat, 'CHAT_STREAM_POLICY', policy
        ), patch.object(chatroom, 'CHAT_STREAM_POLICY', policy), patch.object(
            safe_live_stream, 'SAFE_LIVE_IDLE_TIMEOUT', .03
        ), patch.object(safe_live_stream, 'SAFE_LIVE_TOTAL_TIMEOUT', .4):
            for surface in ('private', 'group'):
                for mode in ('legacy', 'safe_live'):
                    with self.subTest(surface=surface, mode=mode):
                        result = await consume(surface, mode, 'test-agy')
                        self.assertIsNone(result.stop_reason)
                        self.assertEqual(result.committed_text, 'reply')
            # Other providers keep their existing idle limit.
            result = await consume('private', 'safe_live', 'test-relay')
            self.assertEqual(result.stop_reason, 'idle_timeout')
            # Longer AGY idle allowance never removes the overall budget.
            with patch.object(safe_live_stream, 'SAFE_LIVE_TOTAL_TIMEOUT', .02):
                result = await consume('private', 'safe_live', 'test-agy')
                self.assertIsNotNone(result.stop_reason)
                self.assertEqual(result.committed_text, '')

    async def test_cancel_during_silent_agy_wait_still_cleans_up(self):
        process = FakeProcess([])
        process.stdout = asyncio.StreamReader()
        process.stderr = asyncio.StreamReader()
        process.returncode = None
        started = asyncio.Event()
        async def spawn(*args, **kwargs):
            started.set()
            return process
        async def collect(directory):
            return [e async for e in agy.stream_chat('fake', 'hello', '', Path(directory))]
        with tempfile.TemporaryDirectory() as directory, patch.object(
            agy.asyncio, 'create_subprocess_exec', spawn
        ), patch('generation_control.terminate_process_tree', new_callable=AsyncMock) as cleanup:
            task = asyncio.create_task(collect(directory))
            await started.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        cleanup.assert_awaited_once_with(process)

    async def test_success_finishes_without_waiting_for_pipe_eof_and_cleans_up(self):
        process = FakeProcess([])
        process.stdout = asyncio.StreamReader()
        for event in [
            {'event': 'init', 'init': {'agent': agy.AGENT_NAME}},
            {'event': 'result', 'result': {'status': 'SUCCESS', 'response': 'done', 'usage': {'output_tokens': 4}}},
        ]:
            process.stdout.feed_data((json.dumps(event) + '\n').encode())
        process.stderr = asyncio.StreamReader()  # Neither pipe closes after result.
        process.returncode = None
        events = []
        async def collect(directory):
            async for event in agy.stream_chat('fake', 'hello', '', Path(directory)):
                events.append(event)
        with tempfile.TemporaryDirectory() as directory, patch.object(
            agy.asyncio, 'create_subprocess_exec', AsyncMock(return_value=process)
        ), patch('generation_control.terminate_process_tree', new_callable=AsyncMock) as cleanup:
            try:
                await asyncio.wait_for(collect(directory), .3)
            except TimeoutError:
                self.fail('SUCCESS must finish without waiting for stdout/stderr EOF')
        self.assertEqual(events[-1]['kind'], 'completed')
        self.assertEqual(events[-1]['usage']['output_tokens'], 4)
        cleanup.assert_awaited_once_with(process)

    async def test_browser_login_fallback_is_stopped_and_retried_once(self):
        def login_process():
            process = FakeProcess([])
            process.stdout = asyncio.StreamReader()
            process.stderr = asyncio.StreamReader()
            process.stderr.feed_data(b'Waiting for authentication (timeout 60s)...\n')
            process.returncode = None

            def kill():
                process.returncode = 1
                process.stdout.feed_eof()
                process.stderr.feed_eof()
            process.kill = kill
            return process

        success = FakeProcess([
            {'event': 'init', 'init': {'agent': agy.AGENT_NAME}},
            {'event': 'result', 'result': {'status': 'SUCCESS', 'response': 'done'}},
        ])
        for processes, expected in [([login_process(), success], 'done'), ([login_process(), login_process()], None)]:
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as directory, patch.object(
                agy.asyncio, 'create_subprocess_exec', AsyncMock(side_effect=processes)
            ) as spawn, patch('generation_control.terminate_process_tree', new_callable=AsyncMock):
                stream = agy.stream_chat('agy.exe', 'hello', '', Path(directory))
                if expected:
                    events = await asyncio.wait_for(self._collect(stream), 1)
                    self.assertEqual(''.join(e.get('text', '') for e in events), expected)
                else:
                    with self.assertRaisesRegex(agy.AntigravityError, '登录令牌'):
                        await asyncio.wait_for(self._collect(stream), 1)
                self.assertEqual(spawn.await_count, 2)

    @staticmethod
    async def _collect(stream):
        return [event async for event in stream]

    async def test_agy_runs_without_its_windowed_updater(self):
        options = agy._process_options(NO_COLOR='1')
        self.assertEqual(options['env']['AGY_CLI_DISABLE_AUTO_UPDATE'], 'true')
        self.assertEqual(options['env']['NO_COLOR'], '1')
        process = unittest.mock.Mock(returncode=1)
        process.communicate = AsyncMock(return_value=(b'network down\n', None))
        with patch.object(agy.asyncio, 'create_subprocess_exec', AsyncMock(return_value=process)) as spawn:
            with self.assertRaisesRegex(agy.AntigravityError, 'network down'):
                await agy._run_update('agy.exe')
        self.assertEqual(spawn.call_args.args, ('agy.exe', 'update'))
        self.assertEqual(spawn.call_args.kwargs['env']['AGY_CLI_DISABLE_AUTO_UPDATE'], 'true')

    async def test_discovery_uses_supported_tab_separated_models_command(self):
        process = unittest.mock.Mock(returncode=0)
        process.communicate = AsyncMock(return_value=(
            b'Fetching available models...\ngemini-3.8-flash-low\tGemini 3.8 Flash (Low)\n', b''))
        with patch.object(agy, 'find_binary', return_value='agy.exe'), patch.object(
            agy.asyncio, 'create_subprocess_exec', AsyncMock(return_value=process)
        ) as spawn:
            rows = await agy.discover_models(force=True)
        self.assertEqual(rows, [{'model': 'gemini-3.8-flash-low', 'name': 'Gemini 3.8 Flash (Low)'}])
        self.assertEqual(spawn.call_args.args, ('agy.exe', 'models'))

    async def test_model_list_serves_saved_catalog_while_agy_refreshes(self):
        import config
        from routes import settings

        release = asyncio.Event()
        calls = []

        async def discover():
            calls.append(1)
            await release.wait()
            return [{'model': 'gemini-4-neon-low', 'name': 'Gemini 4 Neon (Low)'},
                    {'model': 'not-enabled-model', 'name': 'Not Enabled'}]

        before = dict(config.ANTIGRAVITY_MODELS)
        self.addCleanup(config.replace_antigravity_models, before)
        config.replace_antigravity_models({'AGY · Saved': {'provider': 'antigravity_cli', 'model': 'gemini-4-neon-low'}})
        with tempfile.TemporaryDirectory() as directory, patch.object(
            config, 'ANTIGRAVITY_MODELS_PATH', Path(directory) / 'models.json'
        ), patch.object(settings.antigravity_cli, 'discover_models', discover), patch.object(
            settings.antigravity_cli, 'catalog_due', side_effect=[True, False]
        ), patch.object(settings, '_agy_catalog_refresh', None):
            rows = await asyncio.wait_for(settings.list_models(), .5)
            self.assertIn('ACP · Saved', [row['key'] for row in rows])
            release.set()
            await settings._agy_catalog_refresh
            rows = await settings.list_models()
            self.assertIn('ACP · 4Neon(Low)', [row['key'] for row in rows])
            saved = json.loads((Path(directory) / 'models.json').read_text(encoding='utf-8'))
        self.assertEqual(len(calls), 1)
        # Disabled models stay saved, so enabling one takes effect after a restart.
        self.assertEqual(set(saved), {'AGY · Gemini 4 Neon (Low)', 'AGY · Not Enabled'})

    async def test_catalog_refreshes_every_six_hours_and_retries_failures_sooner(self):
        recent = agy.time.monotonic() - 600
        with patch.object(agy, '_catalog_checked', None):
            self.assertTrue(agy.catalog_due())
        with patch.object(agy, '_catalog_checked', recent), patch.object(agy, '_catalog', [{'model': 'm'}]):
            self.assertFalse(agy.catalog_due())
        with patch.object(agy, '_catalog_checked', recent), patch.object(agy, '_catalog', []):
            self.assertTrue(agy.catalog_due())

    async def test_existing_provider_forwards_model_and_usage_to_home(self):
        import ai_providers
        from stream_safety import StreamActivity

        async def stream(*args, **kwargs):
            self.assertEqual(args[2], 'gemini-3.1-pro-high')
            self.assertIn('[User]\n你好', args[1])
            yield {'kind': 'text', 'text': '自然回复'}
            yield {'kind': 'completed', 'usage': {'input_tokens': 20, 'output_tokens': 4, 'cache_read_tokens': 10}}

        meta = {}
        with patch.object(ai_providers, '_find_antigravity_binary', return_value='agy.exe'), patch.object(
            agy, 'stream_chat', stream
        ):
            chunks = [chunk async for chunk in ai_providers.call_antigravity_cli(
                [{'role': 'user', 'content': '你好'}], 'gemini-3.1-pro-high', meta
            )]
        self.assertEqual([chunk for chunk in chunks if chunk and not chunk.startswith(ai_providers.CLI_STATUS_PREFIX)], ['自然回复'])
        self.assertEqual(meta['prompt_tokens'], 20)
        self.assertEqual(meta['completion_tokens'], 4)
        self.assertTrue(any(isinstance(chunk, StreamActivity) for chunk in chunks))

    async def test_model_selection_refreshes_runtime_catalog_and_stays_visible(self):
        import config
        from routes import settings

        before = dict(config.ANTIGRAVITY_MODELS) if hasattr(config, 'ANTIGRAVITY_MODELS') else {}
        try:
            with tempfile.TemporaryDirectory() as directory, patch.object(
                config, 'ANTIGRAVITY_MODELS_PATH', Path(directory) / 'models.json'
            ), patch.object(agy, 'discover_models', AsyncMock(return_value=[
                {'model': 'gemini-4-neon-low', 'name': 'Gemini 4 Neon (Low)'},
                {'model': 'claude-opus-5-5-medium', 'name': 'Claude Opus 5.5 (Medium)'},
                {'model': 'gemini-3.1-pro-high', 'name': 'Gemini 3.1 Pro (High)'}
            ])), patch.object(settings, '_agy_catalog_refresh', None), patch.object(
                agy, 'catalog_due', side_effect=[True, False]
            ):
                await settings.list_models()
                await settings._agy_catalog_refresh
                rows = await settings.list_models()
                self.assertEqual(len(config._read_antigravity_models()), 2)
            route = next(row for row in rows if row['key'] == 'ACP · 4Neon(Low)')
            self.assertEqual(route['provider'], 'antigravity_acp')
            self.assertEqual([row['key'] for row in rows if row['provider'].startswith('antigravity')],
                             ['ACP · 4Neon(Low)', 'ACP · Claude Opus 5.5 (Medium)'])
            key = route['key']
            self.assertEqual(config.resolve_model_key(key), key)
            # Saved choices of the removed AGY CLI / unshortened ACP routes now map to ACP · 4Neon(Low).
            self.assertEqual(config.resolve_model_key('AGY · Gemini 4 Neon (Low)'), key)
            self.assertEqual(config.resolve_model_key('ACP · Gemini 4 Neon (Low)'), key)
            self.assertEqual(config.resolve_model_key('AGY ACP · Gemini 4 Neon (Low)'), key)
            config.refresh_custom_models()
            self.assertEqual(config.MODELS[key]['model'], 'gemini-4-neon-low')
            self.assertFalse(config.is_model_deprecated(key))
            self.assertNotIn('ACP · 3.1Pro(High)', config.MODELS)
            self.assertTrue(config.MODELS[key]['vision'])
            self.assertTrue(all(value['vision'] for value in config.ANTIGRAVITY_MODELS.values()))
            catalog_key = 'AGY · Gemini 4 Neon (Low)'
            self.assertTrue(config.ANTIGRAVITY_MODELS[catalog_key]['audio'])
            self.assertFalse(config.ANTIGRAVITY_MODELS['AGY · Claude Opus 5.5 (Medium)']['audio'])
            with tempfile.TemporaryDirectory() as directory, patch.object(
                config, 'ANTIGRAVITY_MODELS_PATH', Path(directory) / 'old-cache.json'
            ):
                config.ANTIGRAVITY_MODELS_PATH.write_text(json.dumps({
                    catalog_key: {**config.ANTIGRAVITY_MODELS[catalog_key], 'audio': False},
                    'AGY · Claude Opus 5.5 (Medium)': {
                        'provider': 'antigravity_cli', 'model': 'claude-opus-5-5-medium', 'audio': True},
                }), encoding='utf-8')
                restored = config._read_antigravity_models()
                self.assertTrue(restored[catalog_key]['audio'])
                self.assertFalse(restored['AGY · Claude Opus 5.5 (Medium)']['audio'])
            self.assertTrue(config.is_model_deprecated('AGY-3.1pro'))
        finally:
            if hasattr(config, 'replace_antigravity_models'):
                config.replace_antigravity_models(before)

    async def test_stream_preserves_chinese_deltas_without_repeating_final_response(self):
        process = FakeProcess([
            {'event': 'init', 'init': {'agent': agy.AGENT_NAME, 'tools': ['run_command', 'manage_task']}},
            {'event': 'step_update', 'step_update': {'step_type': 'agent_response', 'text_delta': '你'}},
            {'event': 'step_update', 'step_update': {'step_type': 'agent_response', 'text_delta': '好🌙'}},
            {'event': 'result', 'result': {'status': 'SUCCESS', 'response': '你好🌙', 'usage': {'input_tokens': 12}}},
        ])
        with tempfile.TemporaryDirectory() as directory, patch.object(
            agy.asyncio, 'create_subprocess_exec', AsyncMock(return_value=process)
        ) as spawn:
            events = [event async for event in agy.stream_chat('agy.exe', '你好', 'test-model', Path(directory))]
        deltas = [event['text'] for event in events if event['kind'] == 'text']
        self.assertEqual(deltas, ['你', '好🌙'])
        self.assertEqual(events[-1]['usage']['input_tokens'], 12)
        payload = json.loads(process.stdin.write.call_args.args[0])
        self.assertEqual(payload['message']['content'], '你好')
        self.assertEqual(spawn.call_args.kwargs['cwd'], str(Path(directory)))

    async def test_provider_keeps_image_association_and_forwards_local_files(self):
        import ai_providers

        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / 'photo.png'
            image.write_bytes(b'image data')

            async def stream(*args, **kwargs):
                self.assertEqual(kwargs['image_paths'], (str(image.resolve()),))
                self.assertIn('第一张\n（图片附件：图片1）', args[1])
                self.assertNotIn('@' + str(image), args[1])
                yield {'kind': 'text', 'text': '看到了'}

            with patch.object(ai_providers, 'UPLOADS_DIR', Path(directory)), patch.object(
                ai_providers, '_find_antigravity_binary', return_value='agy.exe'
            ), patch.object(agy, 'stream_chat', stream):
                chunks = [chunk async for chunk in ai_providers.call_antigravity_cli([
                    {'role': 'user', 'content': '第一张', 'attachments': '["/uploads/photo.png"]'},
                    {'role': 'user', 'content': '还是这张', 'attachments': ['/uploads/photo.png']},
                ], 'gemini-3.8-flash-high')]
        self.assertIn('看到了', chunks)

    async def test_image_turn_stages_files_allows_view_file_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / 'workspace'
            source = Path(directory) / '原图.png'
            original = make_image(source)

            async def spawn(*command, **kwargs):
                staged = next((workspace / 'images').rglob('*.png'))
                self.assertEqual(staged.read_bytes(), original)
                self.assertEqual(command[command.index('--agent') + 1], 'home-companion-vision')
                profile = workspace / '.agents/agents/home-companion-vision.md'
                self.assertIn('tools: [view_file]', profile.read_text(encoding='utf-8'))
                self.assertEqual(json.loads((workspace / '.agents/image-input.json').read_text(encoding='utf-8')), [str(staged)])
                process = FakeProcess([
                    {'event': 'init', 'init': {'agent': 'home-companion-vision'}},
                    {'event': 'step_update', 'step_update': {'step_type': 'tool', 'tool_name': 'view_file',
                        'tool_info': {'name': 'view_file', 'parameters': {'AbsolutePath': str(staged)}, 'output': 'image'}}},
                    {'event': 'result', 'result': {'status': 'SUCCESS', 'response': '红色圆形'}},
                ])
                processes.append((process, staged))
                return process

            processes = []
            with patch.object(agy.asyncio, 'create_subprocess_exec', spawn):
                events = [event async for event in agy.stream_chat(
                    'agy.exe', '这张是什么？', 'test-model', workspace, image_paths=(str(source),))]
            process, staged = processes[0]
            payload = json.loads(process.stdin.write.call_args.args[0])
            self.assertIn('图片1：' + str(staged), payload['message']['content'])
            self.assertEqual(events[-2]['text'], '红色圆形')
            self.assertFalse(staged.exists())
            self.assertFalse((workspace / '.agents/image-input.json').exists())
            self.assertTrue(source.exists())

    async def test_two_image_read_file_turn_keeps_exact_attachment_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / 'workspace'
            sources = [Path(directory) / f'photo-{index}.png' for index in (1, 2)]
            for source in sources:
                make_image(source)
            for outside in (False, True):
                async def spawn(*command, **kwargs):
                    paths = json.loads((workspace / '.agents/image-input.json').read_text(encoding='utf-8'))
                    self.assertEqual(len(paths), 2)
                    reads = [paths[0], str(sources[1]) if outside else paths[1]]
                    return FakeProcess([
                        {'event': 'init', 'init': {'agent': agy.VISION_AGENT_NAME}},
                        *[{'event': 'step_update', 'step_update': {
                            'step_type': 'tool', 'tool_name': 'read_file',
                            'tool_info': {'name': 'read_file', 'parameters': {'Path': path}},
                        }} for path in reads],
                        {'event': 'result', 'result': {'status': 'SUCCESS', 'response': '两张都看到了'}},
                    ])

                with self.subTest(outside=outside), patch.object(agy.asyncio, 'create_subprocess_exec', spawn):
                    async def collect():
                        return [event async for event in agy.stream_chat(
                            'agy.exe', '看看两张图', 'test-model', workspace,
                            image_paths=tuple(map(str, sources)))]
                    if outside:
                        with self.assertRaisesRegex(agy.AntigravityError, '未授权'):
                            await collect()
                    else:
                        events = await collect()
                        self.assertEqual(events[-2]['text'], '两张都看到了')
                        self.assertEqual(events[-1]['kind'], 'completed')
                self.assertFalse((workspace / '.agents/image-input.json').exists())
                self.assertEqual(list((workspace / 'images').iterdir()), [])
            self.assertTrue(all(source.exists() for source in sources))

    async def test_voice_files_reach_only_gemini_with_message_association(self):
        import ai_providers

        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / 'voice.wav'
            audio.write_bytes(b'RIFF-test-audio')
            for model, expected in [('gemini-3.8-flash-high', (str(audio.resolve()),)),
                                    ('claude-opus-5-5-medium', ())]:
                async def stream(*args, **kwargs):
                    self.assertEqual(kwargs.get('audio_paths', ()), expected)
                    self.assertNotIn('@' + str(audio).replace('\\', '/'), args[1])
                    self.assertIn('转写内容', args[1])
                    if expected:
                        self.assertIn('语音附件：音频1', args[1])
                        self.assertIn('再听一次\n（语音附件：音频1）', args[1])
                    yield {'kind': 'text', 'text': '收到'}

                with self.subTest(model=model), patch.object(ai_providers, 'UPLOADS_DIR', Path(directory)), patch.object(
                    ai_providers, '_find_antigravity_binary', return_value='agy.exe'
                ), patch.object(agy, 'stream_chat', stream):
                    chunks = [chunk async for chunk in ai_providers.call_antigravity_cli([
                        {'role': 'user', 'content': '转写内容', 'attachments': [
                            {'type': 'voice', 'url': '/uploads/voice.wav', 'transcript': '转写内容'}]},
                        {'role': 'user', 'content': '再听一次', 'attachments': '["/uploads/voice.wav"]'},
                    ], model)]
                    self.assertIn('收到', chunks)

    async def test_audio_and_image_share_exact_read_allowlist_and_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / 'workspace'
            source = Path(directory) / 'voice.wav'
            source.write_bytes(b'RIFF-test-audio')
            photo = Path(directory) / 'photo.png'
            make_image(photo)
            staged_paths = []

            async def spawn(*command, **kwargs):
                paths = json.loads((workspace / '.agents/image-input.json').read_text(encoding='utf-8'))
                self.assertEqual(len(paths), 2)
                staged_paths.extend(map(Path, paths))
                audio = next(path for path in staged_paths if path.suffix == '.wav')
                self.assertEqual(audio.read_bytes(), source.read_bytes())
                for path, expected in [(str(audio), 'allow'), (str(source), 'deny')]:
                    call = {'toolCall': {'name': 'view_file', 'args': {'AbsolutePath': path}}}
                    self.assertEqual(antigravity_image_hook.image_permission_decision(call, paths)['decision'], expected)
                return FakeProcess([
                    {'event': 'init', 'init': {'agent': agy.VISION_AGENT_NAME}},
                    {'event': 'step_update', 'step_update': {'step_type': 'tool', 'tool_name': 'view_file',
                        'tool_info': {'parameters': {'AbsolutePath': str(audio)}, 'output': 'audio'}}},
                    {'event': 'result', 'result': {'status': 'SUCCESS', 'response': '听到了'}},
                ])

            with patch.object(agy.asyncio, 'create_subprocess_exec', spawn):
                events = [event async for event in agy.stream_chat(
                    'agy.exe', '听音看图', 'gemini-3.8-flash-high', workspace,
                    image_paths=(str(photo),), audio_paths=(str(source),))]
            self.assertEqual(events[-2]['text'], '听到了')
            self.assertTrue(all(not path.exists() for path in staged_paths))
            self.assertFalse((workspace / '.agents/image-input.json').exists())
            self.assertTrue(source.exists())

    async def test_browser_voice_survives_history_and_model_dispatch(self):
        import ai_providers
        from routes.chat import _process_voice_attachments_in_history
        from routes.chatroom import _process_voice_attachments

        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / 'voice.webm'
            audio.write_bytes(b'webm-audio')
            for processor in (_process_voice_attachments_in_history, _process_voice_attachments):
                for model, enabled in [('gemini-3.8-flash-high', True), ('claude-opus-5-5-medium', False)]:
                    history = [{'role': 'user', 'content': '', 'attachments': [
                        {'type': 'voice', 'url': '/uploads/voice.webm', 'transcript': '浏览器录音'}]}]
                    processor(history)

                    async def stream(*args, **kwargs):
                        self.assertEqual(kwargs['audio_paths'], (str(audio.resolve()),) if enabled else ())
                        self.assertIn('浏览器录音', args[1])
                        yield {'kind': 'text', 'text': '收到'}

                    with self.subTest(processor=processor.__name__, model=model), patch.dict(ai_providers.MODELS, {
                        'audio-test': {'provider': 'antigravity_cli', 'model': model, 'audio': enabled}
                    }), patch.object(ai_providers, 'UPLOADS_DIR', Path(directory)), patch.object(
                        ai_providers, '_find_antigravity_binary', return_value='agy.exe'
                    ), patch.object(agy, 'stream_chat', stream):
                        chunks = [chunk async for chunk in ai_providers.stream_ai(
                            history, 'audio-test', include_device_context=False)]
                        self.assertIn('收到', chunks)

    async def test_acp_route_passes_gemini_voice_and_labels_it(self):
        import ai_providers
        import config
        from routes.chat import _process_voice_attachments_in_history

        before = dict(config.ANTIGRAVITY_MODELS)
        self.addCleanup(config.replace_antigravity_models, before)
        config.replace_antigravity_models({
            'AGY · Gemini 4 Neon (Low)': {'provider': 'antigravity_cli', 'model': 'gemini-4-neon-low'},
            'AGY · Claude Opus 5.5 (Medium)': {'provider': 'antigravity_cli', 'model': 'claude-opus-5-5-medium'},
        })
        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / 'voice.webm'
            audio.write_bytes(b'webm-audio')
            for key, expected in [('ACP · 4Neon(Low)', (str(audio.resolve()),)),
                                  ('ACP · Claude Opus 5.5 (Medium)', ())]:
                history = [{'role': 'user', 'content': '', 'attachments': [
                    {'type': 'voice', 'url': '/uploads/voice.webm', 'transcript': '浏览器录音'}]}]
                _process_voice_attachments_in_history(history)

                async def stream(*args, **kwargs):
                    self.assertEqual(args[3], expected)
                    self.assertIn('浏览器录音', args[0])
                    self.assertEqual('（语音附件：音频1）' in args[0], bool(expected))
                    yield 'text', '收到'

                with self.subTest(key=key), patch.object(ai_providers, 'UPLOADS_DIR', Path(directory)), patch.object(
                    ai_providers.antigravity_acp, 'stream', stream
                ):
                    chunks = [chunk async for chunk in ai_providers.stream_ai(history, key, include_device_context=False)]
                    self.assertIn('收到', chunks)

    async def test_acp_allows_only_reads_of_staged_audio(self):
        from antigravity_acp import _Session

        with tempfile.TemporaryDirectory() as directory:
            staged = str(Path(directory) / 'audio-1.wav')
            other = str(Path(directory) / 'secret.txt')
            session = _Session(FakeProcess([]), (staged,))
            session.check_tool({'toolCallId': 'a', 'rawInput': {'Path': staged}, 'status': 'in_progress'})
            session.check_tool({'toolCallId': 'a', 'status': 'completed'})
            for update, error in [
                ({'toolCallId': 'b', 'rawInput': {'Path': other}}, '工具调用'),
                ({'toolCallId': 'c', 'rawInput': {'CommandLine': 'dir'}}, '工具调用'),
                ({'toolCallId': 'a', 'status': 'failed'}, '读取失败'),
            ]:
                with self.subTest(update=update), self.assertRaisesRegex(agy.AntigravityError, error):
                    session.check_tool(update)
            with self.assertRaisesRegex(agy.AntigravityError, '工具调用'):
                _Session(FakeProcess([])).check_tool({'toolCallId': 'a', 'rawInput': {'Path': staged}})

    async def test_acp_audio_turn_uses_reader_agent_and_cleans_up(self):
        import antigravity_acp
        import config

        options = [{'id': 'model', 'currentValue': 'gemini-3.8-flash'}, {'id': 'thought_level', 'currentValue': 'high'}]
        process = FakeProcess([
            {'id': 1, 'result': {'protocolVersion': 1}},
            {'id': 2, 'result': {'sessionId': 's', 'configOptions': options}},
            {'method': 'session/update', 'params': {'sessionId': 's', 'update': {
                'sessionUpdate': 'available_commands_update', 'availableCommands': []}}},
            {'method': 'session/update', 'params': {'sessionId': 's', 'update': {
                'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': '听到了'}}}},
            {'id': 3, 'result': {'stopReason': 'end_turn'}},
        ])
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / 'workspace'
            audio = Path(directory) / 'voice.webm'
            audio.write_bytes(b'webm-audio')
            prepare = agy.prepare_chat_workspace
            with patch.dict(config.SETTINGS, {'agy_strip_prompt': True}), patch.object(
                agy, 'find_binary', return_value='agy.exe'
            ), patch.object(
                agy, 'prepare_chat_workspace', lambda vision=False: prepare(workspace, vision=vision)
            ), patch.object(
                antigravity_acp.asyncio,
                'create_subprocess_exec',
                AsyncMock(side_effect=[
                    FakeProcess([{'id': 1, 'result': {'protocolVersion': 1}}]),
                    process,
                ]),
            ) as spawn, \
                    patch('antigravity_acp.terminate_process_tree', new_callable=AsyncMock), \
                    patch('system_logs.record_cli_prompt', new_callable=AsyncMock) as record:
                events = [event async for event in antigravity_acp.stream('[User]\n听听', 'gemini-3.8-flash-high',
                                                                          audio_paths=(str(audio),))]
            self.assertIn(('text', '听到了'), events)
            self.assertIn(agy.VISION_AGENT_NAME, spawn.call_args.args)
            prompt = next(json.loads(c.args[0])['params']['prompt'][0]['text']
                          for c in process.stdin.write.call_args_list
                          if json.loads(c.args[0]).get('method') == 'session/prompt')
            self.assertEqual(record.await_args.args, (prompt,))
            self.assertEqual(record.await_args.kwargs['instructions_file'].name, f'{agy.VISION_AGENT_NAME}.md')
            self.assertIn('音频1：', prompt)
            self.assertTrue(prompt.endswith('[User]\n听听'))
            self.assertFalse((workspace / '.agents/image-input.json').exists())
            self.assertEqual(list((workspace / 'images').iterdir()), [])
            self.assertTrue(audio.exists())

    def test_standard_workspace_and_hook_text_only_graceful_deny(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / 'workspace'
            agy.prepare_standard_chat_workspace(workspace)
            md = (workspace / '.agents/agents' / f'{agy.STANDARD_AGENT_NAME}.md').read_text(encoding='utf-8')
            self.assertNotIn('excludeDefaultComponents: true', md)
            self.assertNotIn('tools: []', md)
            self.assertIn('inheritCustomizations: false', md)
            self.assertIn('inheritMcp: false', md)
            hooks_cfg = json.loads((workspace / '.agents/hooks.json').read_text(encoding='utf-8'))
            self.assertIn('home-image-reader', hooks_cfg)

            missing_manifest = Path(directory) / 'no-manifest.json'
            payload = json.dumps({'toolCall': {'name': 'search_web', 'args': {'query': 'test'}}}).encode('utf-8')
            completed = subprocess.run(
                [sys.executable, str(Path(agy.__file__).with_name('antigravity_image_hook.py')), str(missing_manifest)],
                input=payload, capture_output=True, check=True,
            )
            decision = json.loads(completed.stdout.decode('utf-8'))
            self.assertEqual(decision['decision'], 'deny')
            self.assertFalse(decision['allowTool'])
            self.assertIn('方括号文本协议', decision['reason'])

    async def test_acp_reply_handles_tool_call_with_list_content(self):
        from antigravity_acp import _Session

        options = [{'id': 'model', 'currentValue': 'gemini-4-neon'}, {'id': 'thought_level', 'currentValue': 'low'}]
        staged = str((Path.cwd() / 'audio-1.wav').resolve())
        process = FakeProcess([
            {'id': 1, 'result': {'protocolVersion': 1}},
            {'id': 2, 'result': {'sessionId': 's', 'configOptions': options}},
            {'method': 'session/update', 'params': {'sessionId': 's', 'update': {
                'sessionUpdate': 'available_commands_update', 'availableCommands': []}}},
            {'method': 'session/update', 'params': {'sessionId': 's', 'update': {
                'sessionUpdate': 'tool_call', 'toolCallId': 'call-1',
                'rawInput': {'Path': staged}, 'status': 'in_progress',
                'content': [{'type': 'content', 'content': {'type': 'text', 'text': 'Reading audio'}}]}}},
            {'method': 'session/update', 'params': {'sessionId': 's', 'update': {
                'sessionUpdate': 'tool_call_update', 'toolCallId': 'call-1', 'status': 'completed',
                'content': [{'type': 'content', 'content': {'type': 'text', 'text': 'Read audio'}}]}}},
            {'method': 'session/update', 'params': {'sessionId': 's', 'update': {
                'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': '听到了'}}}},
            {'id': 3, 'result': {'stopReason': 'end_turn'}},
        ])
        session = _Session(process, (staged,))
        await session.configure(Path.cwd(), 'gemini-4-neon-low', False)
        events = [event async for event in session.reply('[User]\n听听', ())]
        self.assertIn(('text', '听到了'), events)

    async def test_vision_model_moments_keep_images_for_native_reading(self):
        import config
        from routes import moments

        messages = [{'role': 'user', 'content': '看图', 'attachments': ['/uploads/photo.png']}]
        with patch.dict(config.MODELS, {'vision-test': {'provider': 'antigravity_cli', 'vision': True}}), patch.object(
            moments, '_sentinel_describe_images', AsyncMock(return_value=[])
        ) as sentinel, patch.object(moments, '_messages_have_images', return_value=True):
            self.assertEqual(await moments._prepare_moment_messages_for_model(messages, 'vision-test'), messages)
        sentinel.assert_not_awaited()

    async def test_image_launch_failure_cleans_manifest_and_staged_files(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / 'workspace'
            image = Path(directory) / 'source.png'
            make_image(image)
            for error in (OSError('launch failed'), asyncio.CancelledError()):
                with self.subTest(error=type(error).__name__), patch.object(
                    agy.asyncio, 'create_subprocess_exec', AsyncMock(side_effect=error)
                ):
                    with self.assertRaises(type(error)):
                        _ = [event async for event in agy.stream_chat(
                            'agy.exe', 'look', 'test-model', workspace, image_paths=(str(image),))]
                self.assertFalse((workspace / '.agents/image-input.json').exists())
                self.assertEqual(list((workspace / 'images').iterdir()), [])

    async def test_response_only_and_structured_failure_are_not_silently_lost(self):
        for result, expected in [
            ({'status': 'SUCCESS', 'response': '完整回复'}, '完整回复'),
            ({'status': 'ERROR', 'error': 'quota exhausted', 'response': ''}, 'quota exhausted'),
        ]:
            process = FakeProcess([{'event': 'init', 'init': {'agent': agy.AGENT_NAME, 'tools': []}}, {'event': 'result', 'result': result}])
            with tempfile.TemporaryDirectory() as directory, patch.object(
                agy.asyncio, 'create_subprocess_exec', AsyncMock(return_value=process)
            ):
                if result['status'] == 'SUCCESS':
                    events = [event async for event in agy.stream_chat('agy.exe', 'hello', '', Path(directory))]
                    self.assertEqual(events[-2]['text'], expected)
                else:
                    with self.assertRaisesRegex(agy.AntigravityError, expected):
                        _ = [event async for event in agy.stream_chat('agy.exe', 'hello', '', Path(directory))]

    async def test_wrong_agent_and_actual_tool_steps_are_rejected(self):
        for events, error in [
            ([{'event': 'init', 'init': {'agent': 'default'}}], '陪伴配置'),
            ([{'event': 'init', 'init': {'agent': agy.AGENT_NAME}},
              {'event': 'step_update', 'step_update': {'step_type': 'tool', 'tool_name': 'manage_task'}}], '工具'),
        ]:
            process = FakeProcess(events)
            with tempfile.TemporaryDirectory() as directory, patch.object(
                agy.asyncio, 'create_subprocess_exec', AsyncMock(return_value=process)
            ):
                with self.assertRaisesRegex(agy.AntigravityError, error):
                    _ = [event async for event in agy.stream_chat('agy.exe', 'hello', '', Path(directory))]


class LiveAcpProcess:
    def __init__(self, *, supports_close=True, supports_audio=False,
                 supports_embedded_context=False, cancel_behavior='cancelled', on_prompt=None):
        self.stdout = asyncio.StreamReader()
        self.stderr = asyncio.StreamReader()
        self.returncode = None
        self.pid = None
        self.supports_close = supports_close
        self.supports_audio = supports_audio
        self.supports_embedded_context = supports_embedded_context
        self.cancel_behavior = cancel_behavior
        self.on_prompt = on_prompt
        self.requests = []
        self.session_seq = 0
        self.active_prompt = None
        self.wait = AsyncMock(side_effect=self._wait)
        self.stdin = unittest.mock.Mock()
        self.stdin.write = self._write
        self.stdin.drain = AsyncMock()
        self.stdin.close = self._close_stdin
        self.stdin.wait_closed = AsyncMock()

    async def _wait(self):
        return 0 if self.returncode is None else self.returncode

    def _close_stdin(self):
        if self.returncode is None:
            self.returncode = 0
        self.stdout.feed_eof()
        self.stderr.feed_eof()

    def kill(self):
        self.returncode = -9
        self.stdout.feed_eof()
        self.stderr.feed_eof()

    def emit(self, payload):
        self.stdout.feed_data((json.dumps(payload, ensure_ascii=False) + '\n').encode())

    def _write(self, raw):
        message = json.loads(raw)
        self.requests.append(message)
        method = message.get('method')
        req_id = message.get('id')
        if method == 'initialize':
            prompt_caps = {'image': True}
            if self.supports_audio:
                prompt_caps['audio'] = True
            if self.supports_embedded_context:
                prompt_caps['embeddedContext'] = True
            caps = {'promptCapabilities': prompt_caps}
            if self.supports_close:
                caps['sessionCapabilities'] = {'close': {}}
            self.emit({'id': req_id, 'result': {'protocolVersion': 1, 'agentCapabilities': caps}})
        elif method == 'session/new':
            self.session_seq += 1
            session_id = f's-{self.session_seq}'
            self.emit({'id': req_id, 'result': {
                'sessionId': session_id,
                'configOptions': [
                    {'id': 'model', 'currentValue': 'gemini-4-neon'},
                    {'id': 'thought_level', 'currentValue': 'high'},
                ],
            }})
            self.emit({'method': 'session/update', 'params': {
                'sessionId': session_id,
                'update': {'sessionUpdate': 'available_commands_update', 'availableCommands': []},
            }})
        elif method == 'session/set_config_option':
            self.emit({'id': req_id, 'result': {'configOptions': [
                {'id': 'model', 'currentValue': 'gemini-4-neon'},
                {'id': 'thought_level', 'currentValue': message['params']['value']},
            ]}})
        elif method == 'session/prompt':
            session_id = message['params']['sessionId']
            if self.on_prompt:
                self.active_prompt = (req_id, session_id)
                self.on_prompt(self, req_id, session_id, message['params'])
            else:
                self.emit({'method': 'session/update', 'params': {
                    'sessionId': session_id,
                    'update': {'sessionUpdate': 'agent_message_chunk',
                               'content': {'type': 'text', 'text': f'reply-{self.session_seq}'}},
                }})
                self.emit({'id': req_id, 'result': {'stopReason': 'end_turn'}})
        elif method == 'session/cancel':
            if self.active_prompt and self.cancel_behavior == 'cancelled':
                prompt_id, _ = self.active_prompt
                self.active_prompt = None
                self.emit({'id': prompt_id, 'result': {'stopReason': 'cancelled'}})
            elif self.cancel_behavior == 'eof':
                self.kill()
        elif method == 'session/close':
            self.emit({'id': req_id, 'result': {}})


class AntigravityPersistentAcpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import antigravity_acp

        self.addAsyncCleanup(antigravity_acp.shutdown)
        self.permission_patch = patch.object(agy, 'require_chat_permissions', create=True)
        self.permission_patch.start()
        self.addCleanup(self.permission_patch.stop)

    def _workspace_patches(self, workspace):
        import antigravity_acp

        prepare = agy.prepare_chat_workspace
        prepare_std = agy.prepare_standard_chat_workspace
        return contextlib_patches([
            patch.object(agy, 'find_binary', return_value='agy.exe'),
            patch.object(agy, 'prepare_chat_workspace', lambda vision=False, system_identity='': prepare(
                workspace, vision=vision, system_identity=system_identity
            )),
            patch.object(agy, 'prepare_standard_chat_workspace', lambda: prepare_std(workspace)),
            patch('system_logs.record_cli_prompt', new_callable=AsyncMock),
            patch.object(antigravity_acp, 'terminate_process_tree', side_effect=lambda p: p.kill()),
        ])

    async def test_acp_omits_client_info_disables_telemetry_and_reuses_persistent_worker(self):
        import antigravity_acp
        import config

        live = LiveAcpProcess(supports_close=True)
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / 'workspace'
            with patch.dict(config.SETTINGS, {'agy_strip_prompt': True}), self._workspace_patches(workspace), patch.object(
                antigravity_acp.asyncio, 'create_subprocess_exec', AsyncMock(return_value=live)
            ) as spawn:
                first = [e async for e in antigravity_acp.stream('[User]\n你好', 'gemini-4-neon-high')]
                second = [e async for e in antigravity_acp.stream('[User]\n再见', 'gemini-4-neon-low')]

            self.assertEqual(spawn.await_count, 1)
            self.assertEqual(antigravity_acp.IDLE_TIMEOUT, 30 * 60)
            self.assertIn('--disable-telemetry', spawn.call_args.args)
            init_req = next(r for r in live.requests if r.get('method') == 'initialize')
            self.assertNotIn('clientInfo', init_req['params'])
            self.assertEqual([r.get('method') for r in live.requests].count('initialize'), 1)
            self.assertEqual([r.get('method') for r in live.requests].count('session/new'), 2)
            self.assertEqual([r.get('method') for r in live.requests].count('session/close'), 2)
            req_ids = [r['id'] for r in live.requests if 'id' in r]
            self.assertEqual(req_ids, list(range(1, len(req_ids) + 1)))
            self.assertIn(('text', 'reply-1'), first)
            self.assertIn(('text', 'reply-2'), second)

    async def test_acp_serializes_turns_and_prioritizes_foreground_over_background(self):
        import antigravity_acp
        from generation_control import Generation

        started = asyncio.Event()
        release = asyncio.Event()
        active = 0
        max_active = 0
        order = []

        def on_prompt(proc, req_id, session_id, params):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            text = params['prompt'][0]['text']
            if 'turn-1' in text:
                started.set()

                async def finish():
                    nonlocal active
                    await release.wait()
                    order.append('turn-1')
                    active -= 1
                    proc.emit({'method': 'session/update', 'params': {
                        'sessionId': session_id,
                        'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'r1'}},
                    }})
                    proc.emit({'id': req_id, 'result': {'stopReason': 'end_turn'}})

                asyncio.create_task(finish())
            else:
                label = 'foreground' if 'fg-turn' in text else 'background'
                order.append(label)
                active -= 1
                proc.emit({'method': 'session/update', 'params': {
                    'sessionId': session_id,
                    'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': label}},
                }})
                proc.emit({'id': req_id, 'result': {'stopReason': 'end_turn'}})

        live = LiveAcpProcess(on_prompt=on_prompt)
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / 'workspace'
            with self._workspace_patches(workspace), patch.object(
                antigravity_acp.asyncio, 'create_subprocess_exec', AsyncMock(return_value=live)
            ):
                async def collect(prompt):
                    return [e async for e in antigravity_acp.stream(prompt, 'gemini-4-neon-high')]

                t1 = asyncio.create_task(collect('turn-1'))
                await started.wait()
                t_bg = asyncio.create_task(collect('bg-turn'))
                scope = Generation('private', 'prio-conv', 'prio-gen')
                t_fg = scope.start(collect('fg-turn'))
                await asyncio.sleep(0)
                await asyncio.sleep(0)
                release.set()
                await asyncio.gather(t1, t_bg, t_fg)

        self.assertEqual(max_active, 1)
        self.assertEqual(order, ['turn-1', 'foreground', 'background'])

    async def test_acp_background_cooldown_applies_only_to_background_turns(self):
        import antigravity_acp
        import config
        from generation_control import Generation

        live = LiveAcpProcess()
        sleep_delays = []
        real_sleep = asyncio.sleep

        async def record_sleep(delay, *args, **kwargs):
            if delay > 0:
                sleep_delays.append(delay)
            return await real_sleep(0)

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / 'workspace'
            with patch.dict(config.SETTINGS, {'agy_strip_prompt': True}), self._workspace_patches(workspace), patch.object(
                antigravity_acp.asyncio, 'create_subprocess_exec', AsyncMock(return_value=live)
            ), patch.object(antigravity_acp, 'BACKGROUND_COOLDOWN', 0.5), patch.object(
                antigravity_acp.asyncio, 'sleep', record_sleep
            ):
                _ = [e async for e in antigravity_acp.stream('initial', 'gemini-4-neon-high')]
                scope = Generation('private', 'cd-conv', 'cd-gen')
                _ = await scope.start(self._collect_acp('fg', 'gemini-4-neon-high'))
                self.assertEqual(sleep_delays, [])
                _ = [e async for e in antigravity_acp.stream('bg', 'gemini-4-neon-high')]
                self.assertEqual(len(sleep_delays), 1)
                self.assertGreater(sleep_delays[0], 0)
                self.assertLessEqual(sleep_delays[0], 0.5)

    async def test_acp_cancel_keeps_worker_on_clean_stop_and_recovers_on_timeout(self):
        import antigravity_acp

        for behavior, expected_spawns, expected_terminates in [
            ('cancelled', 1, 0),
            ('timeout', 2, 1),
        ]:
            with self.subTest(behavior=behavior):
                await antigravity_acp.shutdown()
                started = asyncio.Event()

                def on_prompt(proc, req_id, session_id, params):
                    if 'hang' in params['prompt'][0]['text']:
                        started.set()
                    else:
                        proc.emit({'method': 'session/update', 'params': {
                            'sessionId': session_id,
                            'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'ok'}},
                        }})
                        proc.emit({'id': req_id, 'result': {'stopReason': 'end_turn'}})

                processes = [
                    LiveAcpProcess(cancel_behavior=behavior, on_prompt=on_prompt),
                    LiveAcpProcess(cancel_behavior=behavior, on_prompt=on_prompt),
                ]
                with tempfile.TemporaryDirectory() as directory:
                    workspace = Path(directory) / 'workspace'
                    with self._workspace_patches(workspace), patch.object(
                        antigravity_acp, 'CANCEL_WAIT_TIMEOUT', 0.02
                    ), patch.object(
                        antigravity_acp.asyncio, 'create_subprocess_exec', AsyncMock(side_effect=processes)
                    ) as spawn, patch.object(
                        antigravity_acp, 'terminate_process_tree', side_effect=lambda p: p.kill()
                    ) as terminate:
                        task = asyncio.create_task(self._collect_acp('hang', 'gemini-4-neon-high'))
                        await started.wait()
                        task.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await task
                        self.assertIn('session/cancel', [r.get('method') for r in processes[0].requests])
                        self.assertEqual(terminate.await_count, expected_terminates)
                        events = await self._collect_acp('next', 'gemini-4-neon-high')
                        self.assertIn(('text', 'ok'), events)
                        self.assertEqual(spawn.await_count, expected_spawns)

    async def test_acp_audio_turn_replaces_idle_companion_and_closes_vision_worker(self):
        import antigravity_acp
        import config

        companion = LiveAcpProcess()
        vision = LiveAcpProcess()
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / 'workspace'
            audio = Path(directory) / 'voice.webm'
            audio.write_bytes(b'webm-audio')
            with patch.dict(config.SETTINGS, {'agy_strip_prompt': True}), self._workspace_patches(workspace), patch.object(
                antigravity_acp.asyncio, 'create_subprocess_exec', AsyncMock(side_effect=[companion, vision])
            ) as spawn, patch.object(
                antigravity_acp, 'terminate_process_tree', side_effect=lambda p: p.kill()
            ) as terminate:
                await self._collect_acp('hi', 'gemini-4-neon-high')
                self.assertEqual(terminate.await_count, 0)
                await self._collect_acp('listen', 'gemini-4-neon-high', audio_paths=(str(audio),))
                self.assertEqual(spawn.await_count, 2)
                self.assertEqual(terminate.await_count, 2)
                self.assertIsNone(antigravity_acp._worker)

    async def test_acp_shutdown_terminates_persistent_worker(self):
        import antigravity_acp

        live = LiveAcpProcess()
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / 'workspace'
            with self._workspace_patches(workspace), patch.object(
                antigravity_acp.asyncio, 'create_subprocess_exec', AsyncMock(return_value=live)
            ), patch.object(
                antigravity_acp, 'terminate_process_tree', side_effect=lambda p: p.kill()
            ) as terminate:
                await self._collect_acp('hi', 'gemini-4-neon-high')
                self.assertIsNotNone(antigravity_acp._worker)
                await antigravity_acp.shutdown()
                self.assertIsNone(antigravity_acp._worker)
                self.assertEqual(terminate.await_count, 1)

    async def test_acp_worker_rotates_after_max_turns_and_max_age(self):
        import antigravity_acp

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / 'workspace'
            with self.subTest(reason='max_turns'):
                await antigravity_acp.shutdown()
                processes = [LiveAcpProcess(), LiveAcpProcess()]
                with self._workspace_patches(workspace), patch.object(
                    antigravity_acp, 'MAX_WORKER_TURNS', 2
                ), patch.object(
                    antigravity_acp.asyncio, 'create_subprocess_exec', AsyncMock(side_effect=processes)
                ) as spawn, patch.object(
                    antigravity_acp, 'terminate_process_tree', side_effect=lambda p: p.kill()
                ) as terminate:
                    await self._collect_acp('turn-1', 'gemini-4-neon-high')
                    self.assertEqual(spawn.await_count, 1)
                    self.assertEqual(terminate.await_count, 0)
                    await self._collect_acp('turn-2', 'gemini-4-neon-high')
                    self.assertEqual(spawn.await_count, 1)
                    self.assertEqual(terminate.await_count, 1)
                    self.assertIsNone(antigravity_acp._worker)
                    await self._collect_acp('turn-3', 'gemini-4-neon-high')
                    self.assertEqual(spawn.await_count, 2)
                    self.assertEqual(antigravity_acp._worker.turns, 1)

            with self.subTest(reason='max_age'):
                await antigravity_acp.shutdown()
                processes = [LiveAcpProcess(), LiveAcpProcess()]
                with self._workspace_patches(workspace), patch.object(
                    antigravity_acp, 'MAX_WORKER_AGE', 10.0
                ), patch.object(
                    antigravity_acp.asyncio, 'create_subprocess_exec', AsyncMock(side_effect=processes)
                ) as spawn, patch.object(
                    antigravity_acp, 'terminate_process_tree', side_effect=lambda p: p.kill()
                ) as terminate:
                    await self._collect_acp('turn-1', 'gemini-4-neon-high')
                    self.assertEqual(spawn.await_count, 1)
                    antigravity_acp._worker.started_at -= 20.0
                    await self._collect_acp('turn-2', 'gemini-4-neon-high')
                    self.assertEqual(spawn.await_count, 2)
                    self.assertEqual(terminate.await_count, 1)
                    self.assertEqual(antigravity_acp._worker.turns, 1)

    async def test_acp_reused_worker_dead_pipe_recovers_transparently(self):
        import antigravity_acp

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / 'workspace'
            for mode in ('broken_pipe', 'eof'):
                with self.subTest(mode=mode):
                    await antigravity_acp.shutdown()
                    first = LiveAcpProcess()
                    second = LiveAcpProcess()
                    with self._workspace_patches(workspace), patch.object(
                        antigravity_acp.asyncio, 'create_subprocess_exec', AsyncMock(side_effect=[first, second])
                    ) as spawn, patch.object(
                        antigravity_acp, 'terminate_process_tree', side_effect=lambda p: p.kill()
                    ) as terminate:
                        events1 = await self._collect_acp('turn-1', 'gemini-4-neon-high')
                        self.assertIn(('text', 'reply-1'), events1)
                        self.assertEqual(spawn.await_count, 1)

                        # Simulate pipe death while idle even before returncode/at_eof updates.
                        original_write = first.stdin.write

                        def fail_next_session_new(raw):
                            msg = json.loads(raw)
                            if msg.get('method') == 'session/new':
                                if mode == 'broken_pipe':
                                    raise BrokenPipeError('pipe closed')
                                first.stdout.feed_eof()
                                return
                            original_write(raw)

                        first.stdin.write = fail_next_session_new
                        events2 = await self._collect_acp('turn-2', 'gemini-4-neon-high')
                        self.assertIn(('text', 'reply-1'), events2)
                        self.assertEqual(spawn.await_count, 2)
                        self.assertEqual(terminate.await_count, 1)

    async def test_acp_rotates_worker_when_system_identity_changes_and_embeds_vision_identity(self):
        import antigravity_acp
        import config

        processes = [LiveAcpProcess(supports_close=True), LiveAcpProcess(supports_close=True)]
        prepare = agy.prepare_chat_workspace
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / 'workspace'
            audio = Path(directory) / 'clip.wav'
            audio.write_bytes(b'RIFFtest')
            with patch.dict(config.SETTINGS, {'agy_strip_prompt': True}), contextlib_patches([
                patch.object(agy, 'find_binary', return_value='agy.exe'),
                patch.object(
                    agy, 'prepare_chat_workspace',
                    lambda vision=False, system_identity='': prepare(
                        workspace, vision=vision, system_identity=system_identity
                    ),
                ),
                patch('system_logs.record_cli_prompt', new_callable=AsyncMock),
                patch.object(antigravity_acp, 'terminate_process_tree', side_effect=lambda p: p.kill()),
            ]), patch.object(
                antigravity_acp.asyncio, 'create_subprocess_exec', AsyncMock(side_effect=processes)
            ) as spawn:
                # Same identity reuses persistent worker
                await self._collect_acp('t1', 'gemini-4-neon-high', system_identity='主AI核心身份')
                await self._collect_acp('t2', 'gemini-4-neon-high', system_identity='主AI核心身份')
                self.assertEqual(spawn.await_count, 1)
                companion_md = (workspace / '.agents/agents/home-companion.md').read_text(encoding='utf-8')
                self.assertIn('# System Prompt\n\n主AI核心身份', companion_md)

                # Switching to secondary AI identity rewrites profile and spawns a fresh worker
                await self._collect_acp('t3', 'gemini-4-neon-high', system_identity='副AI核心身份')
                self.assertEqual(spawn.await_count, 2)
                companion_md = (workspace / '.agents/agents/home-companion.md').read_text(encoding='utf-8')
                self.assertIn('# System Prompt\n\n副AI核心身份', companion_md)
                self.assertNotIn('主AI核心身份', companion_md)

                # Vision/audio turn embeds identity while keeping audio-read guidance
                with patch.object(
                    antigravity_acp.asyncio, 'create_subprocess_exec', AsyncMock(return_value=LiveAcpProcess())
                ):
                    await self._collect_acp(
                        't4', 'gemini-4-neon-high', audio_paths=(str(audio),), system_identity='副AI核心身份'
                    )
                vision_md = (workspace / '.agents/agents/home-companion-vision.md').read_text(encoding='utf-8')
                self.assertIn('# System Prompt\n\n副AI核心身份', vision_md)
                self.assertIn('read_file', vision_md)

    async def test_acp_standard_mode_defaults_flags_and_tolerates_native_commands_and_hook_denies(self):
        import antigravity_acp
        import config

        def on_prompt(proc, req_id, session_id, params):
            proc.emit({'method': 'session/update', 'params': {
                'sessionId': session_id,
                'update': {'sessionUpdate': 'available_commands_update',
                           'availableCommands': [{'name': 'schedule'}, {'name': 'plan'}, {'name': 'learn'}]},
            }})
            proc.emit({'method': 'session/update', 'params': {
                'sessionId': session_id,
                'update': {'sessionUpdate': 'tool_call', 'toolCallId': 'denied-1',
                           'rawInput': {'query': 'x'}, 'status': 'failed'},
            }})
            proc.emit({'method': 'session/update', 'params': {
                'sessionId': session_id,
                'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': '标准回复'}},
            }})
            proc.emit({'id': req_id, 'result': {'stopReason': 'end_turn'}})

        live = LiveAcpProcess(supports_close=True, on_prompt=on_prompt)
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / 'workspace'
            audio = Path(directory) / 'voice.webm'
            audio.write_bytes(b'webm-audio')
            with patch.dict(config.SETTINGS, {}, clear=False):
                config.SETTINGS.pop('agy_strip_prompt', None)
                self.assertFalse(config.is_agy_strip_prompt_enabled())
                with self._workspace_patches(workspace), patch.object(
                    antigravity_acp.asyncio, 'create_subprocess_exec', AsyncMock(return_value=live)
                ) as spawn, patch.object(
                    antigravity_acp, 'STANDARD_BACKGROUND_COOLDOWN', 0.0
                ):
                    text_events = await self._collect_acp('hi', 'gemini-4-neon-high')
                    audio_events = await self._collect_acp('listen', 'gemini-4-neon-high', audio_paths=(str(audio),))

            self.assertEqual(spawn.await_count, 1)
            args = spawn.call_args.args
            self.assertIn(agy.STANDARD_AGENT_NAME, args)
            self.assertNotIn('--disable-telemetry', args)
            self.assertNotIn('--include-default-customizations=false', args)
            self.assertIn(('text', '标准回复'), text_events)
            self.assertIn(('text', '标准回复'), audio_events)

    async def test_acp_hot_switches_worker_when_agy_strip_prompt_toggles(self):
        import antigravity_acp
        import config

        processes = [LiveAcpProcess(supports_close=True), LiveAcpProcess(supports_close=True), LiveAcpProcess(supports_close=True)]
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / 'workspace'
            with patch.dict(config.SETTINGS, {'agy_strip_prompt': False}), self._workspace_patches(workspace), patch.object(
                antigravity_acp.asyncio, 'create_subprocess_exec', AsyncMock(side_effect=processes)
            ) as spawn, patch.object(
                antigravity_acp, 'STANDARD_BACKGROUND_COOLDOWN', 0.0
            ), patch.object(
                antigravity_acp, 'BACKGROUND_COOLDOWN', 0.0
            ):
                await self._collect_acp('t1', 'gemini-4-neon-high')
                self.assertIn(agy.STANDARD_AGENT_NAME, spawn.call_args_list[0].args)

                config.SETTINGS['agy_strip_prompt'] = True
                await self._collect_acp('t2', 'gemini-4-neon-high')
                self.assertEqual(spawn.await_count, 2)
                self.assertIn(agy.AGENT_NAME, spawn.call_args_list[1].args)
                self.assertIn('--disable-telemetry', spawn.call_args_list[1].args)

                config.SETTINGS['agy_strip_prompt'] = False
                await self._collect_acp('t3', 'gemini-4-neon-high')
                self.assertEqual(spawn.await_count, 3)
                self.assertIn(agy.STANDARD_AGENT_NAME, spawn.call_args_list[2].args)
                self.assertNotIn('--disable-telemetry', spawn.call_args_list[2].args)

    async def test_settings_api_persists_agy_strip_prompt_and_call_antigravity_acp_respects_mode(self):
        import ai_providers
        import config
        from routes import settings as settings_routes

        with patch.dict(config.SETTINGS, {}, clear=False), patch.object(settings_routes, 'save_settings'):
            config.SETTINGS.pop('agy_strip_prompt', None)
            initial = await settings_routes.get_settings()
            self.assertFalse(initial['agy_strip_prompt'])
            await settings_routes.update_settings(settings_routes.SettingsUpdate(agy_strip_prompt=True))
            self.assertTrue((await settings_routes.get_settings())['agy_strip_prompt'])
            await settings_routes.update_settings(settings_routes.SettingsUpdate(agy_strip_prompt=False))
            self.assertFalse((await settings_routes.get_settings())['agy_strip_prompt'])

        captured = []

        async def fake_stream(prompt, model, image_paths, audio_paths, **kwargs):
            captured.append((prompt, kwargs))
            yield 'text', 'ok'

        messages = [
            {'role': 'system', 'content': '[系统设定 - Aion人设]\n[核心身份]\n你是Aion。\n\n[关系锚点]\n伴侣。'},
            {'role': 'user', 'content': '你好'},
        ]
        with patch.dict(config.SETTINGS, {'agy_strip_prompt': False}), patch.object(
            ai_providers.antigravity_acp, 'stream', fake_stream
        ):
            _ = [c async for c in ai_providers.call_antigravity_acp(messages, 'gemini-4-neon-low')]
        self.assertIn('[核心身份]\n你是Aion。', captured[0][0])
        self.assertNotIn('system_identity', captured[0][1])
        self.assertFalse(captured[0][1]['strip_prompt'])

        with patch.dict(config.SETTINGS, {'agy_strip_prompt': True}), patch.object(
            ai_providers.antigravity_acp, 'stream', fake_stream
        ):
            _ = [c async for c in ai_providers.call_antigravity_acp(messages, 'gemini-4-neon-low')]
        self.assertNotIn('[核心身份]', captured[1][0])
        self.assertEqual(captured[1][1]['system_identity'], '你是Aion。')
        self.assertTrue(captured[1][1]['strip_prompt'])

    async def test_acp_cold_start_empty_catalog_retries_once_and_recovers(self):
        import antigravity_acp

        class CatalogAcpProcess(LiveAcpProcess):
            def __init__(self, *, catalog_mode='normal', set_model_error=None):
                super().__init__(supports_close=True)
                self.catalog_mode = catalog_mode
                self.set_model_error = set_model_error
                self.current_model = 'gemini-4-neon'
                self.current_level = 'high'

            def _write(self, raw):
                message = json.loads(raw)
                method = message.get('method')
                req_id = message.get('id')
                if method == 'session/new':
                    self.requests.append(message)
                    self.session_seq += 1
                    session_id = f's-{self.session_seq}'
                    if self.catalog_mode == 'empty':
                        result = {
                            'sessionId': session_id,
                            'models': {'availableModels': []},
                            'configOptions': [{'id': 'model', 'currentValue': '', 'options': []}],
                        }
                    elif self.catalog_mode == 'no_metadata':
                        result = {
                            'sessionId': session_id,
                            'configOptions': [
                                {'id': 'model', 'currentValue': 'gemini-4-neon'},
                                {'id': 'thought_level', 'currentValue': 'high'},
                            ],
                        }
                    else:
                        result = {
                            'sessionId': session_id,
                            'models': {'availableModels': [
                                {'modelId': 'gemini-4-neon-high'},
                                {'modelId': 'gemini-4-carbon-low'},
                            ]},
                            'configOptions': [
                                {'id': 'model', 'currentValue': self.current_model,
                                 'options': [{'value': 'gemini-4-neon'}, {'value': 'gemini-4-carbon'}]},
                                {'id': 'thought_level', 'currentValue': self.current_level,
                                 'options': [{'value': 'low'}, {'value': 'high'}]},
                            ],
                        }
                    self.emit({'id': req_id, 'result': result})
                    self.emit({'method': 'session/update', 'params': {
                        'sessionId': session_id,
                        'update': {'sessionUpdate': 'available_commands_update', 'availableCommands': []},
                    }})
                    return
                if method == 'session/set_config_option':
                    self.requests.append(message)
                    config_id = message['params']['configId']
                    value = message['params']['value']
                    if config_id == 'model' and self.set_model_error:
                        self.emit({'id': req_id, 'error': {'code': -32000, 'message': self.set_model_error}})
                        return
                    if config_id == 'model':
                        self.current_model = value
                    elif config_id == 'thought_level':
                        self.current_level = value
                    self.emit({'id': req_id, 'result': {'configOptions': [
                        {'id': 'model', 'currentValue': self.current_model},
                        {'id': 'thought_level', 'currentValue': self.current_level},
                    ]}})
                    return
                super()._write(raw)

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / 'workspace'
            with self.subTest(case='empty_models_list'):
                await antigravity_acp.shutdown()
                broken = CatalogAcpProcess(catalog_mode='empty')
                healthy = CatalogAcpProcess(catalog_mode='normal')
                with self._workspace_patches(workspace), patch.object(
                    antigravity_acp.asyncio, 'create_subprocess_exec', AsyncMock(side_effect=[broken, healthy])
                ) as spawn, patch.object(
                    antigravity_acp.asyncio, 'sleep', AsyncMock()
                ) as sleep_mock:
                    events = await self._collect_acp('hi', 'gemini-4-carbon-low')
                self.assertIn(('text', 'reply-1'), events)
                self.assertEqual(spawn.await_count, 2)
                self.assertFalse(any(r.get('method') == 'session/set_config_option' for r in broken.requests))
                sleep_mock.assert_awaited_once_with(antigravity_acp.COLD_START_RETRY_DELAY)

            with self.subTest(case='unknown_model_without_catalog_metadata'):
                await antigravity_acp.shutdown()
                broken = CatalogAcpProcess(
                    catalog_mode='no_metadata',
                    set_model_error='Unknown model ID: gemini-4-carbon',
                )
                healthy = CatalogAcpProcess(catalog_mode='normal')
                with self._workspace_patches(workspace), patch.object(
                    antigravity_acp, 'COLD_START_RETRY_DELAY', 0.0
                ), patch.object(
                    antigravity_acp.asyncio, 'create_subprocess_exec', AsyncMock(side_effect=[broken, healthy])
                ) as spawn:
                    events = await self._collect_acp('hi', 'gemini-4-carbon-low')
                self.assertIn(('text', 'reply-1'), events)
                self.assertEqual(spawn.await_count, 2)

    async def test_acp_cold_start_catalog_failure_caps_at_one_retry_with_clear_error(self):
        import antigravity_acp

        class EmptyCatalogProcess(LiveAcpProcess):
            def _write(self, raw):
                message = json.loads(raw)
                if message.get('method') == 'session/new':
                    self.requests.append(message)
                    self.session_seq += 1
                    session_id = f's-{self.session_seq}'
                    self.emit({'id': message['id'], 'result': {
                        'sessionId': session_id,
                        'models': {'availableModels': []},
                        'configOptions': [{'id': 'model', 'currentValue': '', 'options': []}],
                    }})
                    return
                super()._write(raw)

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / 'workspace'
            processes = [EmptyCatalogProcess(), EmptyCatalogProcess()]
            with self._workspace_patches(workspace), patch.object(
                antigravity_acp, 'COLD_START_RETRY_DELAY', 0.0
            ), patch.object(
                antigravity_acp.asyncio, 'create_subprocess_exec', AsyncMock(side_effect=processes)
            ) as spawn:
                with self.assertRaises(agy.AntigravityError) as ctx:
                    await self._collect_acp('hi', 'gemini-4-carbon-low')
            self.assertEqual(spawn.await_count, 2)
            self.assertIsNone(antigravity_acp._worker)
            self.assertIn('冷启动拉取模型列表失败', str(ctx.exception))
            self.assertNotIn('Unknown model ID', str(ctx.exception))

    async def test_acp_populated_catalog_unknown_model_does_not_retry(self):
        import antigravity_acp

        class PopulatedRejectProcess(LiveAcpProcess):
            def _write(self, raw):
                message = json.loads(raw)
                method = message.get('method')
                if method == 'session/new':
                    self.requests.append(message)
                    self.session_seq += 1
                    session_id = f's-{self.session_seq}'
                    self.emit({'id': message['id'], 'result': {
                        'sessionId': session_id,
                        'models': {'availableModels': [{'modelId': 'gemini-4-neon-high'}]},
                        'configOptions': [
                            {'id': 'model', 'currentValue': 'gemini-4-neon',
                             'options': [{'value': 'gemini-4-neon'}]},
                            {'id': 'thought_level', 'currentValue': 'high',
                             'options': [{'value': 'high'}]},
                        ],
                    }})
                    self.emit({'method': 'session/update', 'params': {
                        'sessionId': session_id,
                        'update': {'sessionUpdate': 'available_commands_update', 'availableCommands': []},
                    }})
                    return
                if method == 'session/set_config_option' and message['params']['configId'] == 'model':
                    self.requests.append(message)
                    self.emit({'id': message['id'], 'error': {'code': -32000, 'message': 'Unknown model ID: gemini-4-carbon'}})
                    return
                super()._write(raw)

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / 'workspace'
            proc = PopulatedRejectProcess()
            with self._workspace_patches(workspace), patch.object(
                antigravity_acp.asyncio, 'create_subprocess_exec', AsyncMock(return_value=proc)
            ) as spawn:
                with self.assertRaisesRegex(agy.AntigravityError, 'Unknown model ID: gemini-4-carbon'):
                    await self._collect_acp('hi', 'gemini-4-carbon-low')
            self.assertEqual(spawn.await_count, 1)

    async def test_acp_native_audio_sends_inline_audio_blocks_and_reuses_worker(self):
        import base64
        import antigravity_acp
        import config

        live = LiveAcpProcess(supports_close=True, supports_audio=True)
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / 'workspace'
            webm = Path(directory) / 'voice.webm'
            mp4 = Path(directory) / 'voice.mp4'
            webm.write_bytes(b'webm-bytes')
            mp4.write_bytes(b'mp4-bytes')
            with patch.dict(config.SETTINGS, {'agy_strip_prompt': True}), self._workspace_patches(workspace), patch.object(
                antigravity_acp.asyncio, 'create_subprocess_exec', AsyncMock(return_value=live)
            ) as spawn:
                await self._collect_acp('hi', 'gemini-4-neon-high')
                events = await self._collect_acp(
                    'listen', 'gemini-4-neon-high', audio_paths=(str(webm), str(mp4))
                )
            self.assertIn(('text', 'reply-2'), events)
            self.assertEqual(spawn.await_count, 1)
            self.assertIsNotNone(antigravity_acp._worker)
            prompt_req = [r for r in live.requests if r.get('method') == 'session/prompt'][-1]
            blocks = prompt_req['params']['prompt']
            self.assertEqual(blocks[0], {'type': 'text', 'text': 'listen'})
            self.assertNotIn(antigravity_acp._AUDIO_INSTRUCTION, blocks[0]['text'])
            self.assertEqual(blocks[1]['type'], 'audio')
            self.assertEqual(blocks[1]['mimeType'], 'audio/webm')
            self.assertEqual(base64.b64decode(blocks[1]['data']), b'webm-bytes')
            self.assertEqual(blocks[2]['type'], 'audio')
            self.assertEqual(blocks[2]['mimeType'], 'audio/mp4')
            self.assertEqual(base64.b64decode(blocks[2]['data']), b'mp4-bytes')

    async def test_acp_native_video_sends_embedded_resource_and_checks_limits_and_caps(self):
        import base64
        import antigravity_acp
        import config

        live = LiveAcpProcess(supports_close=True, supports_embedded_context=True)
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / 'workspace'
            clip = Path(directory) / 'clip.mp4'
            clip.write_bytes(b'mp4-video-bytes')
            with patch.dict(config.SETTINGS, {'agy_strip_prompt': False}), self._workspace_patches(workspace), patch.object(
                antigravity_acp.asyncio, 'create_subprocess_exec', AsyncMock(return_value=live)
            ) as spawn:
                events = await self._collect_acp('watch', 'gemini-4-neon-high', video_paths=(str(clip),))
            self.assertIn(('text', 'reply-1'), events)
            self.assertEqual(spawn.await_count, 1)
            prompt_req = [r for r in live.requests if r.get('method') == 'session/prompt'][-1]
            blocks = prompt_req['params']['prompt']
            self.assertEqual(blocks[1], {
                'type': 'resource',
                'resource': {
                    'uri': clip.resolve().as_uri(),
                    'mimeType': 'video/mp4',
                    'blob': base64.b64encode(b'mp4-video-bytes').decode('ascii'),
                },
            })

            with patch.object(antigravity_acp, 'MAX_MEDIA_BYTES', 4), self.assertRaisesRegex(
                agy.AntigravityError, '20MB'
            ), patch.dict(config.SETTINGS, {'agy_strip_prompt': False}), self._workspace_patches(workspace), patch.object(
                antigravity_acp.asyncio, 'create_subprocess_exec', AsyncMock(return_value=live)
            ):
                await self._collect_acp('watch', 'gemini-4-neon-high', video_paths=(str(clip),))

        unsupported = LiveAcpProcess(supports_close=True, supports_embedded_context=False)
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / 'workspace'
            clip = Path(directory) / 'clip.mp4'
            clip.write_bytes(b'mp4-video-bytes')
            with patch.dict(config.SETTINGS, {'agy_strip_prompt': False}), self._workspace_patches(workspace), patch.object(
                antigravity_acp.asyncio, 'create_subprocess_exec', AsyncMock(return_value=unsupported)
            ):
                with self.assertRaisesRegex(agy.AntigravityError, '不支持视频附件'):
                    await self._collect_acp('watch', 'gemini-4-neon-high', video_paths=(str(clip),))

    async def test_call_antigravity_acp_gates_video_by_model_and_keeps_voice_as_audio(self):
        import ai_providers
        import antigravity_acp

        with tempfile.TemporaryDirectory() as directory:
            clip = Path(directory) / 'clip.mp4'
            voice = Path(directory) / 'voice.webm'
            clip.write_bytes(b'video-data')
            voice.write_bytes(b'voice-data')

            def resolve(att):
                url = att.get('url') if isinstance(att, dict) else att
                if 'clip' in str(url):
                    return clip
                if 'voice' in str(url):
                    return voice
                return None

            captured = []

            async def fake_stream(prompt, model, image_paths, audio_paths, **kwargs):
                captured.append((model, prompt, audio_paths, kwargs.get('video_paths', ())))
                yield 'text', 'ok'

            messages = [{
                'role': 'user',
                'content': '看看这段',
                'attachments': [
                    '/uploads/clip.mp4',
                    {'type': 'voice', 'url': '/uploads/voice.webm', 'transcript': '语音'},
                ],
            }]
            with patch.object(ai_providers, '_resolve_attachment_path', side_effect=resolve), patch.object(
                antigravity_acp, 'stream', side_effect=fake_stream
            ):
                _ = [c async for c in ai_providers.call_antigravity_acp(messages, 'gemini-4-neon-high')]
                _ = [c async for c in ai_providers.call_antigravity_acp(messages, 'claude-opus-5-5-medium')]

            gem_model, gem_prompt, gem_audio, gem_video = captured[0]
            self.assertEqual(gem_model, 'gemini-4-neon-high')
            self.assertIn('视频附件：视频1', gem_prompt)
            self.assertEqual(gem_audio, (str(voice.resolve()),))
            self.assertEqual(gem_video, (str(clip.resolve()),))

            claude_model, claude_prompt, claude_audio, claude_video = captured[1]
            self.assertEqual(claude_model, 'claude-opus-5-5-medium')
            self.assertNotIn('视频附件', claude_prompt)
            self.assertEqual(claude_audio, ())
            self.assertEqual(claude_video, ())

    def test_models_expose_expected_video_flags(self):
        import config

        with tempfile.TemporaryDirectory() as directory, patch.object(
            config, 'ANTIGRAVITY_MODELS_PATH', Path(directory) / 'agy.json'
        ):
            config.ANTIGRAVITY_MODELS_PATH.write_text(json.dumps({
                'AGY · Gemini 4 Neon (High)': {'provider': 'antigravity_cli', 'model': 'gemini-4-neon-high'},
                'AGY · Claude Opus 5.5 (Medium)': {'provider': 'antigravity_cli', 'model': 'claude-opus-5-5-medium'},
            }), encoding='utf-8')
            restored = config._read_antigravity_models()
            self.assertTrue(restored['AGY · Gemini 4 Neon (High)']['video'])
            self.assertFalse(restored['AGY · Claude Opus 5.5 (Medium)']['video'])

        for key, cfg in config.BUILTIN_MODELS.items():
            if cfg.get('provider') in ('gemini', 'vertex'):
                self.assertTrue(cfg.get('video'), key)
            elif cfg.get('provider') == 'codex_cli':
                self.assertFalse(cfg.get('video', False), key)

    @staticmethod
    async def _collect_acp(prompt, model, audio_paths=(), video_paths=(), system_identity=''):
        import antigravity_acp
        kwargs = {'audio_paths': audio_paths}
        if video_paths:
            kwargs['video_paths'] = video_paths
        if system_identity:
            kwargs['system_identity'] = system_identity
        return [e async for e in antigravity_acp.stream(prompt, model, **kwargs)]


def contextlib_patches(patches):
    from contextlib import ExitStack
    stack = ExitStack()
    for p in patches:
        stack.enter_context(p)
    return stack


if __name__ == '__main__':
    unittest.main()
