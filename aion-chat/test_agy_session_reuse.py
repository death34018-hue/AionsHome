import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import ai_providers
import agy_session_delta as delta
import antigravity_acp
import antigravity_cli as agy
import config


class _FakeReuseAcpProcess:
    def __init__(
        self,
        *,
        fail_prompt_sessions: set[str] | None = None,
        fail_model_switch_to: set[str] | None = None,
        fail_after_first_chunk_on: int | None = None,
        input_tokens: int = 1200,
    ):
        self.returncode = None
        self.pid = None
        self.stdin = _FakeStdin(self)
        self.stdout = asyncio.StreamReader()
        self.stderr = asyncio.StreamReader()
        self.requests: list[dict] = []
        self.session_counter = 0
        self.prompt_counter = 0
        self.session_models: dict[str, tuple[str, str]] = {}
        self.fail_prompt_sessions = set(fail_prompt_sessions or ())
        self.fail_model_switch_to = set(fail_model_switch_to or ())
        self.fail_after_first_chunk_on = fail_after_first_chunk_on
        self.input_tokens = input_tokens
        self.closed_sessions: list[str] = []
        self.wait = AsyncMock(return_value=0)

    def kill(self):
        self.returncode = -9
        self.stdout.feed_eof()
        self.stderr.feed_eof()

    def _emit(self, payload: dict):
        self.stdout.feed_data((json.dumps(payload, ensure_ascii=False) + '\n').encode('utf-8'))

    def _options(self, family: str, level: str) -> list[dict]:
        return [
            {
                'id': 'model',
                'currentValue': family,
                'options': [
                    {'value': 'gemini-4-carbon'},
                    {'value': 'gemini-helium'},
                    {'value': 'claude-opus-5-5'},
                ],
            },
            {
                'id': 'thought_level',
                'currentValue': level,
                'options': [
                    {'value': 'low'},
                    {'value': 'medium'},
                    {'value': 'high'},
                ],
            },
        ]

    def handle_write(self, raw: bytes):
        msg = json.loads(raw.decode('utf-8'))
        self.requests.append(msg)
        method = msg.get('method')
        rid = msg.get('id')
        params = msg.get('params') or {}

        if method == 'initialize':
            self._emit({
                'jsonrpc': '2.0',
                'id': rid,
                'result': {
                    'protocolVersion': 1,
                    'agentCapabilities': {
                        'promptCapabilities': {'image': True, 'audio': True, 'embeddedContext': True},
                        'sessionCapabilities': {'close': {}, 'resume': {}},
                    },
                },
            })
        elif method == 'session/new':
            self.session_counter += 1
            sid = f'sess-{self.session_counter}'
            self.session_models[sid] = ('gemini-4-carbon', 'low')
            self._emit({
                'jsonrpc': '2.0',
                'method': 'session/update',
                'params': {'sessionId': sid, 'update': {'sessionUpdate': 'available_commands_update', 'availableCommands': []}},
            })
            self._emit({
                'jsonrpc': '2.0',
                'id': rid,
                'result': {
                    'sessionId': sid,
                    'configOptions': self._options('gemini-4-carbon', 'low'),
                    'models': {'availableModels': [{'id': 'gemini-4-carbon'}, {'id': 'gemini-helium'}, {'id': 'claude-opus-5-5'}]},
                },
            })
        elif method == 'session/set_config_option':
            sid = params['sessionId']
            cfg_id = params['configId']
            val = params['value']
            if cfg_id == 'model' and val in self.fail_model_switch_to:
                self._emit({'jsonrpc': '2.0', 'id': rid, 'error': {'code': -32000, 'message': 'unsupported model switch'}})
                return
            fam, lvl = self.session_models.get(sid, ('gemini-4-carbon', 'low'))
            if cfg_id == 'model':
                fam = val
            elif cfg_id == 'thought_level':
                lvl = val
            self.session_models[sid] = (fam, lvl)
            self._emit({'jsonrpc': '2.0', 'id': rid, 'result': {'configOptions': self._options(fam, lvl)}})
        elif method == 'session/prompt':
            sid = params['sessionId']
            self.prompt_counter += 1
            if sid in self.fail_prompt_sessions:
                self.fail_prompt_sessions.discard(sid)
                self._emit({'jsonrpc': '2.0', 'id': rid, 'error': {'code': -32001, 'message': 'session expired'}})
                return
            if self.fail_after_first_chunk_on == self.prompt_counter:
                self._emit({
                    'jsonrpc': '2.0',
                    'method': 'session/update',
                    'params': {'sessionId': sid, 'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'partial'}}},
                })
                self._emit({'jsonrpc': '2.0', 'id': rid, 'error': {'code': -32002, 'message': 'stream broke'}})
                return
            self._emit({
                'jsonrpc': '2.0',
                'method': 'session/update',
                'params': {'sessionId': sid, 'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': f'reply-{self.prompt_counter}'}}},
            })
            self._emit({
                'jsonrpc': '2.0',
                'id': rid,
                'result': {'stopReason': 'end_turn', 'usage': {'inputTokens': self.input_tokens, 'outputTokens': 10, 'totalTokens': self.input_tokens + 10}},
            })
        elif method == 'session/close':
            sid = params['sessionId']
            self.closed_sessions.append(sid)
            self._emit({'jsonrpc': '2.0', 'id': rid, 'result': {}})
        elif method == 'session/cancel':
            pass


class _FakeStdin:
    def __init__(self, owner: _FakeReuseAcpProcess):
        self._owner = owner

    def write(self, data: bytes):
        self._owner.handle_write(data)

    async def drain(self):
        return None

    def close(self):
        return None


def _base_chat_messages(timeline: list[dict], *, persona: str = '你是Aion', ability_tail: str = '余额：10.00元',
                        time_str: str = '2026年12月25日 20:00:00', memories: list[str] | None = None):
    msgs = [
        {'role': 'system', 'content': f'[系统设定 - Aion人设]\n{persona}'},
        {'role': 'user', 'content': f'[系统能力]\n【可用指令】\n1. [MUSIC:x]\n\n<meta>规则</meta>\n\n{ability_tail}'},
        {'role': 'assistant', 'content': '好的，需要时我会使用这些指令。'},
        {'role': 'user', 'content': f'系统当前的准确时间是 {time_str}\n\n心率:72'},
        {'role': 'assistant', 'content': '收到，我会在合适的时候自然提及。'},
    ]
    if memories:
        mem_body = '\n'.join(f'- {m}' for m in memories)
        msgs.append({'role': 'user', 'content': f'[相关记忆]\n你脑海中与当前话题相关的记忆：\n{mem_body}'})
        msgs.append({'role': 'assistant', 'content': '收到，我会自然地参考这些记忆。'})
    msgs.append({'role': 'user', 'content': '[历史记录说明]\n以下消息按时间线排列。'})
    msgs.extend(timeline)
    return msgs


class AgySessionDeltaTests(unittest.TestCase):
    def test_classify_setup_splits_ability_tail_from_static_hash(self):
        c1 = ['[系统设定 - Aion人设]\n你是Aion', '[系统能力]\n【可用指令】\n1. a\n\n<meta>ok</meta>\n\n余额：10元']
        c2 = ['[系统设定 - Aion人设]\n你是Aion', '[系统能力]\n【可用指令】\n1. a\n\n<meta>ok</meta>\n\n余额：20元']
        h1, d1 = delta.classify_setup_chunks(c1)
        h2, d2 = delta.classify_setup_chunks(c2)
        self.assertEqual(h1, h2)
        self.assertNotEqual(d1['ability_tail_0'], d2['ability_tail_0'])

    def test_split_ability_block_and_dynamic_status_hash_stability(self):
        import context_builder

        static_part, dyn_part = context_builder.split_ability_block(
            '[系统能力]\n【可用指令】\n1. [MUSIC:x]\n\n<meta>规则</meta>\n\n余额：10元\n\n【设备当前状态】\n在线'
        )
        self.assertTrue(static_part.startswith('[系统能力]'))
        self.assertTrue(static_part.endswith('</meta>'))
        self.assertNotIn('余额', static_part)
        self.assertEqual(dyn_part, '余额：10元\n\n【设备当前状态】\n在线')

        self.assertEqual(context_builder.split_ability_block(''), ('', ''))
        self.assertEqual(context_builder.split_ability_block('只有动态状态'), ('', '只有动态状态'))

        h1, d1 = delta.classify_setup_chunks([
            '[系统设定 - Aion人设]\n你是Aion',
            static_part,
            '[群聊说明]\n三人群聊',
            '[当前实时状态]\n余额：10元\n\n【设备当前状态】\n在线',
        ])
        h2, d2 = delta.classify_setup_chunks([
            '[系统设定 - Aion人设]\n你是Aion',
            static_part,
            '[群聊说明]\n三人群聊',
            '[当前实时状态]\n余额：20元\n\n【设备当前状态】\n熄屏',
        ])
        self.assertEqual(h1, h2)
        self.assertNotEqual(d1['ability_tail_0'], d2['ability_tail_0'])

    def test_split_codex_lifts_static_ability_and_group_intro(self):
        footer = ai_providers._CODEX_ABILITY_FOOTER
        messages = [
            {'role': 'system', 'content': 'Connor persona'},
            {'role': 'user', 'content': f'[系统能力]\n【可用指令】\n1. 测试\n\n{footer}'},
            {'role': 'assistant', 'content': '好的，需要时我会使用这些指令。'},
            {'role': 'user', 'content': '[群聊说明]\n三人群聊说明'},
            {'role': 'assistant', 'content': '明白了。'},
            {'role': 'user', 'content': '[当前实时状态]\n余额：10元'},
            {'role': 'assistant', 'content': '收到，我会留意当前状态。'},
            {'role': 'user', 'content': '你好'},
        ]
        dev, remaining = ai_providers._split_codex_chat_messages(messages)
        self.assertIn('[系统能力]', dev)
        self.assertIn('[群聊说明]\n三人群聊说明', dev)
        self.assertNotIn('[当前实时状态]', dev)
        self.assertEqual(remaining[0]['content'], '[当前实时状态]\n余额：10元')

    def test_chatroom_builders_order_static_prefix_before_dynamic_blocks(self):
        import chatroom

        world = {
            'ai_name': 'Aion', 'user_name': 'Ithil',
            'ai_persona': 'Aion persona', 'user_persona': 'Ithil profile',
            'system_prompt': 'Rules', 'system_prompt_enabled': True,
        }
        ability = '[系统能力]\n【可用指令】\n1. a\n\n<meta>规则</meta>\n\n余额：10元'
        mem_payload = {
            'time_block': '系统当前的准确时间是 2026年12月25日 21:30:00',
            'memory_block': '[相关记忆]\n- 一条记忆',
            'digest_result': {},
        }
        timeline = [{'role': 'user', 'content': '当前用户消息 - Ithil：嗨'}]

        async def _check():
            with (
                patch.object(chatroom, 'load_worldbook', return_value=world),
                patch.object(chatroom, 'get_chatroom_names', return_value=('Ithil', 'Aion', 'Connor')),
                patch.object(chatroom, '_read_connor_persona', return_value='Connor persona'),
                patch.object(chatroom, 'build_ability_block', AsyncMock(return_value=ability)),
                patch.object(chatroom, 'append_intimacy_prompt'),
                patch.object(chatroom, 'with_current_device_context', side_effect=lambda ms, **kw: ms),
                patch.object(chatroom, 'fetch_merged_timeline', AsyncMock(return_value=[])),
                patch.object(chatroom, 'with_family_dynamics', AsyncMock(return_value=[])),
                patch.object(chatroom, 'render_merged_timeline', return_value=timeline),
                patch.object(chatroom, 'build_memory_blocks', AsyncMock(return_value=mem_payload)),
            ):
                for builder, label in (
                    (chatroom.build_aion_group_context, '[群聊说明]'),
                    (chatroom.build_connor_group_context, '[群聊说明]'),
                    (chatroom.build_connor_1v1_context, '[私聊说明]'),
                ):
                    msgs, _ = await builder('room', [])
                    contents = [m['content'] for m in msgs]
                    idx_ability = next(i for i, c in enumerate(contents) if c.startswith('[系统能力]'))
                    idx_scene = next(i for i, c in enumerate(contents) if c.startswith(label))
                    idx_dyn = next(i for i, c in enumerate(contents) if c.startswith('[当前实时状态]'))
                    idx_mem = next(i for i, c in enumerate(contents) if c.startswith('[相关记忆]'))
                    idx_time = next(i for i, c in enumerate(contents) if c.startswith('系统当前的准确时间是'))
                    idx_tl = next(i for i, c in enumerate(contents) if '嗨' in c)
                    self.assertNotIn('余额', contents[idx_ability])
                    self.assertLess(idx_ability, idx_scene)
                    self.assertLess(idx_scene, idx_dyn)
                    self.assertLess(idx_dyn, idx_mem)
                    self.assertLess(idx_mem, idx_time)
                    self.assertLess(idx_time, idx_tl)

        asyncio.run(_check())

    def test_prepare_chat_turn_dedupes_own_reply_and_includes_intervening_messages(self):
        t1 = [
            {'role': 'user', 'content': '历史消息 - Ithil：嗨', '_timeline_id': 'm1'},
            {'role': 'user', 'content': '当前用户消息 - Ithil：吃螃蟹啦', '_timeline_id': 'm2'},
        ]
        m1 = _base_chat_messages(t1, memories=['她喜欢吃公蟹'])
        turn1 = delta.prepare_chat_turn(
            m1, existing=None,
            build_full_prompt=lambda ms: 'FULL:' + str(len(ms)),
            collect_media=lambda ms: ((), (), ()),
            label_messages=lambda ms, i, a, v: ms,
            pending_ai_msg_id='a1',
        )
        self.assertFalse(turn1.use_existing)
        state = delta.ReusableSessionState(
            key='private:c1', kind='chat', session_id='sess-1',
            model='gemini-4-carbon-low', static_hash=turn1.static_hash, epoch=(0, 0),
        )
        turn1.commit_state(state)

        t2 = [
            {'role': 'user', 'content': '历史消息 - Ithil：嗨', '_timeline_id': 'm1'},
            {'role': 'user', 'content': '历史消息 - Ithil：吃螃蟹啦', '_timeline_id': 'm2'},
            {'role': 'user', 'content': '历史消息 - Aion：我刚说的回复', '_timeline_id': 'a1'},
            {'role': 'user', 'content': '历史消息 - Aion：VerArgon插了一句', '_timeline_id': 'v1'},
            {'role': 'user', 'content': '当前用户消息 - Ithil：味道不错', '_timeline_id': 'm3'},
        ]
        m2 = _base_chat_messages(
            t2, time_str='2026年12月25日 20:01:00', memories=['她喜欢吃公蟹', '她还爱蘸姜醋'],
        )
        turn2 = delta.prepare_chat_turn(
            m2, existing=state,
            build_full_prompt=lambda ms: 'FULL:' + str(len(ms)),
            collect_media=lambda ms: ((), (), ()),
            label_messages=lambda ms, i, a, v: ms,
            pending_ai_msg_id='a2',
        )
        self.assertTrue(turn2.use_existing)
        self.assertNotIn('我刚说的回复', turn2.prompt)
        self.assertIn('VerArgon插了一句', turn2.prompt)
        self.assertIn('味道不错', turn2.prompt)
        self.assertNotIn('她喜欢吃公蟹', turn2.prompt)
        self.assertIn('她还爱蘸姜醋', turn2.prompt)
        self.assertIn('20:01:00', turn2.prompt)


class AgySessionPoolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await antigravity_acp.shutdown()
        antigravity_acp._session_epochs.clear()
        antigravity_acp._global_config_epoch = 0

    async def asyncTearDown(self):
        await antigravity_acp.shutdown()
        antigravity_acp._session_epochs.clear()
        antigravity_acp._global_config_epoch = 0

    def _patches(self, workspace: Path, proc: _FakeReuseAcpProcess):
        return (
            patch.dict(config.SETTINGS, {'agy_strip_prompt': False, 'agy_reuse_session': True}),
            patch.object(agy, 'find_binary', return_value='agy.exe'),
            patch.object(agy, 'require_chat_permissions'),
            patch.object(agy, 'prepare_standard_chat_workspace', return_value=workspace),
            patch.object(antigravity_acp.asyncio, 'create_subprocess_exec', AsyncMock(return_value=proc)),
            patch.object(antigravity_acp, 'BACKGROUND_COOLDOWN', 0.0),
            patch.object(antigravity_acp, 'STANDARD_BACKGROUND_COOLDOWN', 0.0),
        )

    async def _run_call(self, messages, model, meta):
        out = []
        async for chunk in ai_providers.call_antigravity_acp(messages, model, meta):
            if isinstance(chunk, str) and not chunk.startswith(ai_providers.CLI_STATUS_PREFIX):
                out.append(chunk)
        return ''.join(out)

    async def test_chat_reuses_session_and_skips_old_images(self):
        proc = _FakeReuseAcpProcess()
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / 'ws'
            ws.mkdir()
            (ws / '.agents' / 'agents').mkdir(parents=True)
            (ws / '.agents' / 'agents' / f'{agy.STANDARD_AGENT_NAME}.md').write_text('# System Prompt\nOK', encoding='utf-8')
            img = Path(tmp) / 'crab.png'
            img.write_bytes(b'\x89PNG\r\n\x1a\n' + b'0' * 32)
            p1, p2, p3, p4, p5, p6, p7 = self._patches(ws, proc)
            with p1, p2, p3, p4, p5, p6, p7, patch.object(ai_providers, '_resolve_attachment_path', return_value=img):
                t1 = [{'role': 'user', 'content': '当前用户消息 - Ithil：看蟹', '_timeline_id': 'm1', 'attachments': ['/uploads/crab.png']}]
                r1 = await self._run_call(_base_chat_messages(t1), 'gemini-4-carbon-low', {'_agy_session': {'key': 'private:c1', 'kind': 'chat', 'pending_ai_msg_id': 'a1'}})
                t2 = [
                    {'role': 'user', 'content': '历史消息 - Ithil：看蟹', '_timeline_id': 'm1', 'attachments': ['/uploads/crab.png']},
                    {'role': 'user', 'content': '历史消息 - Aion：真香', '_timeline_id': 'a1'},
                    {'role': 'user', 'content': '当前用户消息 - Ithil：好吃', '_timeline_id': 'm2'},
                ]
                r2 = await self._run_call(_base_chat_messages(t2), 'gemini-4-carbon-low', {'_agy_session': {'key': 'private:c1', 'kind': 'chat', 'pending_ai_msg_id': 'a2'}})
            self.assertEqual((r1, r2), ('reply-1', 'reply-2'))
            self.assertEqual(proc.session_counter, 1)
            self.assertEqual(proc.closed_sessions, [])
            prompts = [r for r in proc.requests if r.get('method') == 'session/prompt']
            self.assertEqual(len(prompts), 2)
            self.assertTrue(any(b['type'] == 'image' for b in prompts[0]['params']['prompt']))
            self.assertFalse(any(b['type'] == 'image' for b in prompts[1]['params']['prompt']))
            self.assertEqual(prompts[1]['params']['sessionId'], 'sess-1')

    async def test_mid_session_model_switch_and_stale_fallback(self):
        proc = _FakeReuseAcpProcess(fail_model_switch_to={'claude-opus-5-5'})
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / 'ws'
            ws.mkdir()
            (ws / '.agents' / 'agents').mkdir(parents=True)
            (ws / '.agents' / 'agents' / f'{agy.STANDARD_AGENT_NAME}.md').write_text('# System Prompt\nOK', encoding='utf-8')
            p1, p2, p3, p4, p5, p6, p7 = self._patches(ws, proc)
            with p1, p2, p3, p4, p5, p6, p7:
                t1 = [{'role': 'user', 'content': '当前用户消息 - Ithil：hi', '_timeline_id': 'm1'}]
                await self._run_call(_base_chat_messages(t1), 'gemini-4-carbon-low', {'_agy_session': {'key': 'chatroom:r1', 'kind': 'chat', 'pending_ai_msg_id': 'a1'}})
                t2 = t1 + [{'role': 'user', 'content': '历史消息 - Aion：yo', '_timeline_id': 'a1'}, {'role': 'user', 'content': '当前用户消息 - Ithil：2', '_timeline_id': 'm2'}]
                await self._run_call(_base_chat_messages(t2), 'gemini-helium-high', {'_agy_session': {'key': 'chatroom:r1', 'kind': 'chat', 'pending_ai_msg_id': 'a2'}})
                self.assertEqual(proc.session_counter, 1)
                self.assertEqual(proc.session_models['sess-1'], ('gemini-helium', 'high'))

                # Now simulate rejected switch to claude-opus-5-5 -> should close old & open fresh session
                proc.fail_model_switch_to = {'claude-opus-5-5'}
                t3 = t2 + [{'role': 'user', 'content': '历史消息 - Aion：ok', '_timeline_id': 'a2'}, {'role': 'user', 'content': '当前用户消息 - Ithil：3', '_timeline_id': 'm3'}]
                # Since fresh session also tries set_config_option, swap behavior only for sess-1
                orig_handle = proc.handle_write
                def _fail_only_sess1(raw):
                    msg = json.loads(raw.decode('utf-8'))
                    if msg.get('method') == 'session/set_config_option' and msg.get('params', {}).get('sessionId') == 'sess-1':
                        proc._emit({'jsonrpc': '2.0', 'id': msg['id'], 'error': {'code': -32000, 'message': 'nope'}})
                        return
                    proc.fail_model_switch_to.clear()
                    orig_handle(raw)
                proc.handle_write = _fail_only_sess1
                r3 = await self._run_call(_base_chat_messages(t3), 'claude-opus-5-5-medium', {'_agy_session': {'key': 'chatroom:r1', 'kind': 'chat', 'pending_ai_msg_id': 'a3'}})
            self.assertEqual(r3, 'reply-3')
            self.assertEqual(proc.session_counter, 2)
            self.assertIn('sess-1', proc.closed_sessions)

    async def test_epoch_bump_reset_edit_hash_and_soft_limits(self):
        proc = _FakeReuseAcpProcess(input_tokens=80_000)
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / 'ws'
            ws.mkdir()
            (ws / '.agents' / 'agents').mkdir(parents=True)
            (ws / '.agents' / 'agents' / f'{agy.STANDARD_AGENT_NAME}.md').write_text('# System Prompt\nOK', encoding='utf-8')
            p1, p2, p3, p4, p5, p6, p7 = self._patches(ws, proc)
            with p1, p2, p3, p4, p5, p6, p7:
                t1 = [{'role': 'user', 'content': '当前用户消息 - Ithil：hi', '_timeline_id': 'm1'}]
                await self._run_call(_base_chat_messages(t1), 'gemini-4-carbon-low', {'_agy_session': {'key': 'private:c1', 'kind': 'chat', 'pending_ai_msg_id': 'a1'}})
                # Token cap hit (80k >= 70k) -> next turn resets
                t2 = t1 + [{'role': 'user', 'content': '当前用户消息 - Ithil：2', '_timeline_id': 'm2'}]
                await self._run_call(_base_chat_messages(t2), 'gemini-4-carbon-low', {'_agy_session': {'key': 'private:c1', 'kind': 'chat', 'pending_ai_msg_id': 'a2'}})
                self.assertEqual(proc.session_counter, 2)
                self.assertIn('sess-1', proc.closed_sessions)

                # Raise token cap, test epoch bump
                proc.input_tokens = 1000
                with patch.object(antigravity_acp, 'REUSE_MAX_INPUT_TOKENS', 500_000):
                    await self._run_call(_base_chat_messages(t2), 'gemini-4-carbon-low', {'_agy_session': {'key': 'private:c2', 'kind': 'chat', 'pending_ai_msg_id': 'b1'}})
                    antigravity_acp.bump_session_epoch('private:c2')
                    await self._run_call(_base_chat_messages(t2), 'gemini-4-carbon-low', {'_agy_session': {'key': 'private:c2', 'kind': 'chat', 'pending_ai_msg_id': 'b2'}})
                    self.assertEqual(proc.session_counter, 4)

                    # Self-healing edit detection via content hash mismatch
                    t_orig = [{'role': 'user', 'content': '历史消息 - Ithil：原话', '_timeline_id': 'e1'}]
                    await self._run_call(_base_chat_messages(t_orig), 'gemini-4-carbon-low', {'_agy_session': {'key': 'private:c3', 'kind': 'chat', 'pending_ai_msg_id': 'c1'}})
                    t_edited = [{'role': 'user', 'content': '历史消息 - Ithil：改过的话', '_timeline_id': 'e1'}, {'role': 'user', 'content': '当前用户消息 - Ithil：新话', '_timeline_id': 'e2'}]
                    await self._run_call(_base_chat_messages(t_edited), 'gemini-4-carbon-low', {'_agy_session': {'key': 'private:c3', 'kind': 'chat', 'pending_ai_msg_id': 'c2'}})
                    self.assertEqual(proc.session_counter, 6)

    async def test_game_reuse_and_lru_eviction_and_toggle_off(self):
        proc = _FakeReuseAcpProcess()
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / 'ws'
            ws.mkdir()
            (ws / '.agents' / 'agents').mkdir(parents=True)
            (ws / '.agents' / 'agents' / f'{agy.STANDARD_AGENT_NAME}.md').write_text('# System Prompt\nOK', encoding='utf-8')
            p1, p2, p3, p4, p5, p6, p7 = self._patches(ws, proc)
            with p1, p2, p3, p4, p5, p6, p7:
                g1 = [
                    {'role': 'system', 'content': '[系统设定 - Aion人设]\n你是Aion'},
                    {'role': 'user', 'content': '历史消息 - 很多聊天'},
                    {'role': 'user', 'content': '第1回合牌面'},
                ]
                await self._run_call(g1, 'gemini-4-carbon-low', {'_agy_session': {'key': 'game:doudizhu:g1', 'kind': 'game'}})
                g2 = [
                    {'role': 'system', 'content': '[系统设定 - Aion人设]\n你是Aion'},
                    {'role': 'user', 'content': '历史消息 - 群里插了新消息'},
                    {'role': 'user', 'content': '第2回合牌面'},
                ]
                await self._run_call(g2, 'gemini-4-carbon-low', {'_agy_session': {'key': 'game:doudizhu:g1', 'kind': 'game'}})
                self.assertEqual(proc.session_counter, 1)
                prompts = [r for r in proc.requests if r.get('method') == 'session/prompt']
                self.assertEqual(prompts[1]['params']['prompt'][0]['text'], '第2回合牌面')

                # Fill up pool past REUSE_POOL_MAX_SESSIONS=3 -> evicts oldest (g1)
                for k in ('private:1', 'private:2', 'private:3'):
                    await self._run_call(_base_chat_messages([{'role': 'user', 'content': 'hi', '_timeline_id': k}]),
                                         'gemini-4-carbon-low', {'_agy_session': {'key': k, 'kind': 'chat'}})
                self.assertIn('sess-1', proc.closed_sessions)
                self.assertEqual(len(antigravity_acp._worker.reusable_sessions), 3)

                # Turn off reuse -> stateless new + close
                config.SETTINGS['agy_reuse_session'] = False
                before_closed = len(proc.closed_sessions)
                await self._run_call(_base_chat_messages([{'role': 'user', 'content': 'hi', '_timeline_id': 'x'}]),
                                     'gemini-4-carbon-low', {'_agy_session': {'key': 'private:stateless', 'kind': 'chat'}})
                self.assertEqual(len(proc.closed_sessions), before_closed + 1)

    async def test_mid_stream_error_drops_session(self):
        proc1 = _FakeReuseAcpProcess(fail_after_first_chunk_on=2)
        proc2 = _FakeReuseAcpProcess()
        spawn = AsyncMock(side_effect=[proc1, proc2])
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / 'ws'
            ws.mkdir()
            (ws / '.agents' / 'agents').mkdir(parents=True)
            (ws / '.agents' / 'agents' / f'{agy.STANDARD_AGENT_NAME}.md').write_text('# System Prompt\nOK', encoding='utf-8')
            p1, p2, p3, p4, _, p6, p7 = self._patches(ws, proc1)
            with p1, p2, p3, p4, p6, p7, patch.object(
                antigravity_acp.asyncio, 'create_subprocess_exec', spawn
            ):
                t1 = [{'role': 'user', 'content': '当前用户消息 - Ithil：hi', '_timeline_id': 'm1'}]
                await self._run_call(_base_chat_messages(t1), 'gemini-4-carbon-low', {'_agy_session': {'key': 'private:err', 'kind': 'chat', 'pending_ai_msg_id': 'a1'}})
                t2 = t1 + [{'role': 'user', 'content': '当前用户消息 - Ithil：boom', '_timeline_id': 'm2'}]
                out = await self._run_call(_base_chat_messages(t2), 'gemini-4-carbon-low', {'_agy_session': {'key': 'private:err', 'kind': 'chat', 'pending_ai_msg_id': 'a2'}})
                self.assertIn('AntigravityCLI错误', out)
                self.assertIn('sess-1', proc1.closed_sessions)
                t3 = t2 + [{'role': 'user', 'content': '当前用户消息 - Ithil：retry', '_timeline_id': 'm3'}]
                r3 = await self._run_call(_base_chat_messages(t3), 'gemini-4-carbon-low', {'_agy_session': {'key': 'private:err', 'kind': 'chat', 'pending_ai_msg_id': 'a3'}})
                self.assertEqual(r3, 'reply-1')
                self.assertEqual(spawn.await_count, 2)
                self.assertEqual(proc2.session_counter, 1)


if __name__ == '__main__':
    unittest.main()
