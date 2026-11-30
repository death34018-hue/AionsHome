import asyncio
import json
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiosqlite
from fastapi import HTTPException
from chat_web_cards import MAX_SVG, PROMPT, chat_stream, finish_reply
from routes.chat import _consume_safe_chat_stream
from routes.chatroom import _consume_safe_chatroom_stream

STAR = ('<svg viewBox="0 0 100 80"><title>落星</title><circle id="s" r="9"><animate attributeName="r" '
        'values="9;14;9" dur="1s" begin="s.click"/></circle><text>[KITCHEN:查看][HOME:灯]</text></svg>')


class WebCardStreamTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from capabilities import CAPABILITY_SETTINGS_KEY, SETTINGS
        switches = {**SETTINGS.get(CAPABILITY_SETTINGS_KEY, {}), 'web_cards': True}
        enabled = patch.dict(SETTINGS, {CAPABILITY_SETTINGS_KEY: switches})
        enabled.start()
        self.addCleanup(enabled.stop)

    async def play(self, raw, scope='private'):
        state, queue, tts = {}, asyncio.Queue(), AsyncMock()

        async def generate(messages):
            for char in raw:
                yield char

        with patch('kitchen.enabled', return_value=False):
            source = chat_stream([], generate, actor='aion', scope=scope, parent_id='test',
                                 query='', queue=queue, state=state)
            if scope == 'private':
                result, visible = await _consume_safe_chat_stream(source, queue, model_key='test', tts_streamer=tts)
            else:
                result, visible = await _consume_safe_chatroom_stream(source, queue, model_key='test',
                                                                      chunk_type='connor_chunk', tts_streamer=tts)
            body, attachments = await finish_reply(result.committed_text, actor='aion', state=state)
        self.assertIsNone(result.stop_reason)
        self.assertEqual(''.join(c.args[0] for c in tts.feed_async.await_args_list), visible)
        return visible, body, attachments

    async def test_drawing_is_never_spoken_or_dispatched(self):
        for scope in ('private', 'chatroom'):
            visible, body, cards = await self.play('给你🌟。' + STAR + '点一下。', scope)
            self.assertEqual((visible, body), ('给你🌟。点一下。',) * 2)
            self.assertEqual((cards[0]['html'], cards[0]['title'], cards[0]['format']), (STAR, '落星', 'svg'))
            self.assertEqual(cards[0]['inline_order'], {'before':'给你🌟。', 'after':'点一下。', 'offset':5})

    async def test_code_fence_and_nested_drawing_are_removed_whole(self):
        from chat_web_cards import split_reply, strip_drawings
        nested = STAR.replace('<text>', '<svg x="5"><rect width="3" height="3"/></svg><text>')
        raw = '看：\n```svg\n' + nested + '\n```\n点星星。'
        body, card = split_reply(raw)
        self.assertEqual((body, card['html']), ('看：\n\n点星星。', nested))
        self.assertEqual(strip_drawings(raw), body)
        visible, _, cards = await self.play(raw)
        self.assertEqual((visible, cards[0]['html']), (body, nested))

    async def test_cut_off_drawing_keeps_what_was_drawn(self):
        cut = '<svg viewBox="0 0 10 10"><rect width="4" height="4"/><text>秘密'
        visible, body, cards = await self.play('给你。' + cut)
        self.assertEqual((visible, body), ('给你。',) * 2)
        self.assertEqual((cards[0]['type'], cards[0]['html']), ('web_card', cut))

    async def test_empty_or_oversized_drawing_retains_only_prose(self):
        for block, reason in (('<svg viewBox="0 0 1 1">', 'unclosed'), ('<svg><title>秘密</title></svg>', 'invalid'),
                              ('<svg><rect/>' + 'a' * MAX_SVG + '</svg>', 'too_large')):
            visible, body, cards = await self.play('给你。' + block + '然后。')
            self.assertNotIn('秘密', visible + body)
            self.assertNotIn('aa', visible + body)
            self.assertTrue(body.startswith('给你。'))
            self.assertFalse(any(c.get('html') for c in cards))
            self.assertEqual(cards[0]['reason'], reason)

    async def test_disabled_switch_omits_guidance_edits_and_new_cards_for_both_actors(self):
        from chat_web_cards import split_reply
        from capabilities import CAPABILITY_SETTINGS_KEY, SETTINGS, capabilities_payload
        from context_builder import render_merged_timeline
        raw = '前文' + STAR + '后文'
        body, card = split_reply(raw)
        async def generate(messages):
            self.assertEqual(messages, [{'role':'user', 'content':'修改动画'}])
            yield raw
        with (patch.dict(SETTINGS, {CAPABILITY_SETTINGS_KEY: {'web_cards':False}}),
              patch('routes.web_cards.revision_context', AsyncMock()) as revision,
              patch('kitchen.enabled', return_value=False)):
            switch = next(i for g in capabilities_payload()['groups'] for i in g['items'] if i['key']=='web_cards')
            self.assertFalse(switch['enabled'])
            for actor, scope in [('aion','private'), ('aion','chatroom'), ('connor','chatroom')]:
                queue, state = asyncio.Queue(), {}
                source = chat_stream([{'role':'user', 'content':'修改动画'}], generate, actor=actor,
                                     scope=scope, parent_id='test', query='修改动画', queue=queue, state=state)
                self.assertEqual(''.join([chunk async for chunk in source]), body)
                self.assertEqual(state['web_attachments'], [])
                self.assertTrue(queue.empty())
            revision.assert_not_awaited()
            history = render_merged_timeline([{'source':'private', 'sender':'assistant', 'content':body,
                                            'attachments':[card], 'created_at':1}], 'aion')
            self.assertNotIn('小动画', json.dumps(history, ensure_ascii=False))
            self.assertEqual(split_reply(raw, enabled=False), (body, None))

    async def test_history_edit_and_rename(self):
        from chat_web_cards import make_card
        from context_builder import render_merged_timeline
        from routes import web_cards
        card = make_card('<svg viewBox="0 0 9 9"><title>星星</title><circle r="2"/><desc>SECRET_SOURCE</desc></svg>')
        legacy = {'type':'web_card', 'id':'b' * 32, 'title':'旧页', 'html':'<button>OLD_PAGE</button>', 'revision':1}
        msg = {'source':'private', 'sender':'assistant', 'content':'试试看。', 'attachments':[card], 'created_at':1}
        history = json.dumps(render_merged_timeline([msg], 'aion'), ensure_ascii=False)
        self.assertIn('星星', history)
        self.assertNotIn('SECRET_SOURCE', history)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'chat.db'
            async with aiosqlite.connect(path) as db:
                await db.execute('CREATE TABLE messages(id,conv_id,role,content,attachments,created_at)')
                await db.execute('INSERT INTO messages VALUES(?,?,?,?,?,?)',
                                 ('old','conv','assistant','旧的。',json.dumps([legacy]),0))
                await db.execute('INSERT INTO messages VALUES(?,?,?,?,?,?)',
                                 ('msg','conv','assistant','试试看。',json.dumps([card]),1))
                await db.commit()
            fixed = AsyncMock(return_value='好的：\n```svg\n<svg viewBox="0 0 9 9"><title>亮星</title><circle r="4"/></svg>\n```')
            with (patch.object(web_cards, 'get_db', lambda: aiosqlite.connect(path)),
                  patch('ai_providers.simple_ai_call', fixed),
                  patch('sync_events.append_sync_event', AsyncMock()),
                  patch('sync_events.broadcast_synced', AsyncMock())):
                self.assertEqual(await web_cards.revision_context('private','conv','今晚好吗','aion'), '')
                self.assertIn('SECRET_SOURCE', await web_cards.revision_context('private','conv','这个点不动','aion'))
                self.assertNotIn('OLD_PAGE', await web_cards.revision_context('private','conv','改一下旧页','aion'))
                with self.assertRaises(HTTPException):
                    await web_cards.change_card('private','old',legacy['id'],web_cards.CardChange(revision=1,instruction='改'))
                result = await web_cards.change_card('private','msg',card['id'],
                    web_cards.CardChange(revision=1, instruction='让星星更亮'))
                self.assertEqual((result['revision'], result['title']), (2, '亮星'))
                self.assertTrue(result['html'].startswith('<svg') and result['html'].endswith('</svg>'))
                with self.assertRaises(HTTPException):
                    await web_cards.change_card('private','msg',card['id'],web_cards.CardChange(revision=1,instruction='再改'))
                fixed.assert_awaited_once()
                renamed = await web_cards.change_card('private','msg',card['id'],
                    web_cards.CardChange(revision=2, title='我的星星'))
                self.assertEqual((renamed['title'], renamed['html']), ('我的星星', result['html']))
                fixed.assert_awaited_once()
                self.assertIn('r="4"', await web_cards.revision_context('private','conv','修改我的星星','aion'))


class WebCardPromptOrderTests(unittest.IsolatedAsyncioTestCase):
    def _ability_mocks(self, stack, *, web_cards_enabled: bool):
        import capabilities
        import context_builder

        stack.enter_context(patch.object(
            capabilities, 'is_capability_enabled',
            side_effect=lambda key: key == 'music' or (key == 'web_cards' and web_cards_enabled),
        ))
        stack.enter_context(patch.object(context_builder, 'is_capability_enabled', return_value=False))
        stack.enter_context(patch.object(context_builder, 'get_device_context_for_prompt', return_value=''))
        stack.enter_context(patch.object(context_builder, 'build_cli_file_storage_text', return_value=''))
        stack.enter_context(patch('external_memories.recent_context', AsyncMock(return_value='')))
        stack.enter_context(patch('external_activity.recent_context', AsyncMock(return_value='')))
        stack.enter_context(patch('post_sentinel.build_context', AsyncMock(return_value='')))

    async def test_ability_block_includes_web_cards_only_when_opted_in_enabled_and_not_excluded(self):
        import capabilities
        import context_builder

        with ExitStack() as stack:
            self._ability_mocks(stack, web_cards_enabled=True)
            items_default = await capabilities.build_capability_prompt_items('宝宝')
            items_opted_in = await capabilities.build_capability_prompt_items('宝宝', include_web_cards=True)
            items_excluded = await capabilities.build_capability_prompt_items(
                '宝宝', include_web_cards=True, excluded_capabilities={'web_cards'},
            )
            block_default = await context_builder.build_ability_block('宝宝')
            block_opted_in = await context_builder.build_ability_block('宝宝', include_web_cards=True)
            block_excluded = await context_builder.build_ability_block(
                '宝宝', include_web_cards=True, excluded_capabilities={'web_cards'},
            )

        self.assertNotIn(PROMPT, items_default)
        self.assertIn(PROMPT, items_opted_in)
        self.assertNotIn(PROMPT, items_excluded)
        self.assertNotIn(PROMPT, block_default)
        self.assertLess(block_opted_in.index('【可用指令】'), block_opted_in.index(PROMPT))
        self.assertNotIn(PROMPT, block_excluded)

        with ExitStack() as stack:
            self._ability_mocks(stack, web_cards_enabled=False)
            items_disabled = await capabilities.build_capability_prompt_items('宝宝', include_web_cards=True)
            block_disabled = await context_builder.build_ability_block('宝宝', include_web_cards=True)

        self.assertNotIn(PROMPT, items_disabled)
        self.assertNotIn(PROMPT, block_disabled)

    async def test_chat_stream_preserves_caller_order_and_appends_revision_context(self):
        from capabilities import CAPABILITY_SETTINGS_KEY, SETTINGS

        switches = {**SETTINGS.get(CAPABILITY_SETTINGS_KEY, {}), 'web_cards': True}
        seen = []

        async def generate(messages):
            seen.append(list(messages))
            yield '好的。'

        for revision_text in ('本轮提到的原动画如下\n<svg/>', ''):
            seen.clear()
            origin = [
                {'role': 'system', 'content': 'Aion persona'},
                {'role': 'user', 'content': '修改星星'},
            ]
            with (patch.dict(SETTINGS, {CAPABILITY_SETTINGS_KEY: switches}),
                  patch('kitchen.enabled', return_value=False),
                  patch('routes.web_cards.revision_context', AsyncMock(return_value=revision_text))):
                output = ''.join([c async for c in chat_stream(
                    origin, generate, actor='aion', scope='private', parent_id='conv',
                    query='修改星星', queue=asyncio.Queue(), state={},
                )])
            self.assertEqual(output, '好的。')
            self.assertEqual(len(origin), 2)
            self.assertEqual(seen[0][0], {'role': 'system', 'content': 'Aion persona'})
            self.assertFalse(any(PROMPT in str(m.get('content') or '') for m in seen[0]))
            if revision_text:
                self.assertEqual(seen[0][-1], {'role': 'user', 'content': revision_text})
            else:
                self.assertEqual(seen[0], origin)

    async def test_private_and_chatroom_context_place_web_cards_after_persona_inside_ability_block(self):
        import chatroom
        from routes import chat as chat_routes

        with ExitStack() as stack:
            self._ability_mocks(stack, web_cards_enabled=True)
            stack.enter_context(patch.object(chat_routes, 'with_current_device_context', side_effect=lambda h, **kw: h))
            history = [{'role': 'system', 'content': 'Aion persona'}]
            await chat_routes._insert_private_ability_block(
                history, 1, 0, user_name='宝宝', ai_name='Aion', model_key='test',
            )
            self.assertEqual(history[0], {'role': 'system', 'content': 'Aion persona'})
            self.assertEqual(history[1]['role'], 'user')
            self.assertTrue(history[1]['content'].startswith('[系统能力]\n'))
            self.assertLess(history[1]['content'].index('【可用指令】'), history[1]['content'].index(PROMPT))

            world = {'ai_name': 'Aion', 'user_name': '宝宝', 'ai_persona': 'Aion persona', 'user_persona': 'User profile'}
            stack.enter_context(patch.object(chatroom, 'load_worldbook', return_value=world))
            stack.enter_context(patch.object(chatroom, '_read_connor_persona', return_value='Connor persona'))
            stack.enter_context(patch.object(chatroom, 'get_chatroom_names', return_value=('宝宝', 'Aion', 'Connor')))
            stack.enter_context(patch.object(chatroom, 'append_intimacy_prompt'))
            stack.enter_context(patch.object(chatroom, 'with_current_device_context', side_effect=lambda h, **kw: h))
            stack.enter_context(patch.object(chatroom, 'fetch_merged_timeline', AsyncMock(return_value=[])))
            stack.enter_context(patch.object(chatroom, 'build_memory_blocks', AsyncMock(return_value={
                'time_block': 'time', 'memory_block': '', 'digest_result': {},
            })))

            for builder in (chatroom.build_aion_group_context, chatroom.build_connor_group_context,
                            chatroom.build_connor_1v1_context):
                with self.subTest(builder=builder.__name__):
                    default_msgs, _ = await builder('room-1', [])
                    self.assertEqual(default_msgs[0]['role'], 'system')
                    self.assertFalse(any(PROMPT in str(m.get('content') or '') for m in default_msgs))

                    opted_msgs, _ = await builder('room-1', [], include_web_cards=True)
                    self.assertEqual(opted_msgs[0]['role'], 'system')
                    self.assertFalse(any(
                        m.get('role') == 'system' and PROMPT in str(m.get('content') or '')
                        for m in opted_msgs
                    ))
                    ability_msgs = [
                        m for m in opted_msgs
                        if m.get('role') == 'user' and str(m.get('content') or '').startswith('[系统能力]\n')
                    ]
                    self.assertEqual(len(ability_msgs), 1)
                    self.assertGreater(opted_msgs.index(ability_msgs[0]), 0)
                    self.assertIn(PROMPT, ability_msgs[0]['content'])

    async def test_proactive_schedule_places_web_cards_inside_ability_block_for_both_actors(self):
        import chatroom
        import schedule
        from proactive_companionship import PROACTIVE_TYPE

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'sched.db'
            async with aiosqlite.connect(db_path) as db:
                await db.execute('CREATE TABLE chatroom_rooms (id TEXT PRIMARY KEY, type TEXT)')
                await db.execute("INSERT INTO chatroom_rooms VALUES ('room-1', 'group')")
                await db.commit()

            for method_name in ('_fire_alarm', '_fire_monitor'):
                for origin, is_proactive, web_cards_enabled in (
                    ('aion', True, True),
                    ('aion', True, False),
                    ('aion', False, True),
                    ('connor', True, True),
                    ('connor', True, False),
                    ('connor', False, True),
                ):
                    with self.subTest(method=method_name, origin=origin, is_proactive=is_proactive,
                                      web_cards_enabled=web_cards_enabled):
                        captured = []

                        async def fake_stream(messages, *args, **kwargs):
                            captured.append(list(messages))
                            yield '在想你。'

                        mgr = schedule.ScheduleManager()
                        target = {'type': 'chatroom', 'room_id': 'room-1'} if origin == 'connor' else {'type': 'private'}
                        item = {
                            'id': 'sched-1',
                            'type': PROACTIVE_TYPE if is_proactive else ('alarm' if method_name == '_fire_alarm' else 'monitor'),
                            'trigger_at': '2026-11-24 18:00',
                            'content': '' if is_proactive else '喝水',
                            'origin': origin,
                        }
                        world = {'ai_name': 'Aion', 'user_name': '宝宝', 'ai_persona': 'Aion persona', 'user_persona': 'User profile'}

                        with ExitStack() as stack:
                            self._ability_mocks(stack, web_cards_enabled=web_cards_enabled)
                            stack.enter_context(patch.object(schedule, 'DB_PATH', db_path))
                            stack.enter_context(patch.object(schedule, 'get_db', lambda: aiosqlite.connect(db_path)))
                            stack.enter_context(patch.object(schedule, 'claim_proactive_timer', AsyncMock(return_value=True)))
                            stack.enter_context(patch.object(schedule, 'finish_schedule', AsyncMock(return_value=True)))
                            stack.enter_context(patch.object(schedule, 'last_user_private_conversation', AsyncMock(return_value={'id': 'conv-1', 'model': 'test-model'})))
                            stack.enter_context(patch.object(schedule, 'load_worldbook', return_value=world))
                            stack.enter_context(patch.object(schedule, 'get_active_schedules', AsyncMock(return_value=[])))
                            stack.enter_context(patch.object(schedule, 'build_schedule_prompt', return_value=''))
                            stack.enter_context(patch.object(schedule, 'recall_memories', AsyncMock(return_value=([], None))))
                            stack.enter_context(patch.object(schedule, 'is_capability_enabled', side_effect=lambda k: k == 'web_cards' and web_cards_enabled))
                            stack.enter_context(patch.object(schedule, 'build_band_note_ability_text', return_value=''))
                            stack.enter_context(patch.object(schedule, 'proactive_ability_text', return_value=''))
                            stack.enter_context(patch.object(schedule, 'autonomy_prompt_text', AsyncMock(return_value='')))
                            stack.enter_context(patch.object(schedule, 'stream_ai', side_effect=fake_stream))
                            stack.enter_context(patch.object(schedule, '_load_connor_stream_runtime', return_value=(
                                lambda k: 'test-model', fake_stream, lambda: {'connor_model': 'test-model'},
                            )))
                            stack.enter_context(patch.object(schedule, '_tts_voice_for_target', return_value=''))
                            stack.enter_context(patch.object(schedule, '_process_background_reply_commands', AsyncMock(side_effect=lambda text, **kw: text)))
                            stack.enter_context(patch.object(schedule, '_broadcast_trigger_debug', AsyncMock()))
                            stack.enter_context(patch.object(schedule.manager, 'broadcast', AsyncMock()))
                            stack.enter_context(patch.object(mgr, '_resolve_target', return_value=target))
                            stack.enter_context(patch.object(mgr, '_save_to_private', AsyncMock()))
                            stack.enter_context(patch.object(mgr, '_save_to_chatroom', AsyncMock()))
                            stack.enter_context(patch('schedule_timeline.build_routine_prompt', AsyncMock(return_value='')))
                            stack.enter_context(patch('context_builder.fetch_merged_timeline', AsyncMock(return_value=[])))
                            stack.enter_context(patch('context_builder.render_merged_timeline', return_value=[]))
                            stack.enter_context(patch('app_supervision_ai.inject_app_supervision_context'))
                            stack.enter_context(patch('camera.acquire_prompt_monitor_context', AsyncMock(return_value=SimpleNamespace(
                                image_result=SimpleNamespace(no_image_context=''), prompt_attachment='', snapshot_attachment='',
                            ))))
                            stack.enter_context(patch.object(chatroom, 'load_worldbook', return_value=world))
                            stack.enter_context(patch.object(chatroom, '_read_connor_persona', return_value='Connor persona'))
                            stack.enter_context(patch.object(chatroom, 'get_chatroom_names', return_value=('宝宝', 'Aion', 'Connor')))
                            stack.enter_context(patch.object(chatroom, 'append_intimacy_prompt'))
                            stack.enter_context(patch.object(chatroom, 'with_current_device_context', side_effect=lambda h, **kw: h))
                            stack.enter_context(patch.object(chatroom, 'fetch_merged_timeline', AsyncMock(return_value=[])))
                            stack.enter_context(patch.object(chatroom, 'build_memory_blocks', AsyncMock(return_value={
                                'time_block': 'time', 'memory_block': '', 'digest_result': {},
                            })))

                            await getattr(mgr, method_name)(item)

                        self.assertEqual(len(captured), 1)
                        sent = captured[0]
                        self.assertFalse(any(
                            m.get('role') == 'system' and PROMPT in str(m.get('content') or '')
                            for m in sent
                        ))
                        if is_proactive and web_cards_enabled:
                            self.assertTrue(any(
                                str(m.get('content') or '').startswith('[系统能力]') and PROMPT in str(m.get('content') or '')
                                for m in sent
                            ))
                        else:
                            self.assertFalse(any(PROMPT in str(m.get('content') or '') for m in sent))
