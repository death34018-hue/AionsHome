import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import capabilities
import chat_ambience


class ChatAmbienceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.object(chat_ambience, 'STATE_PATH', Path(temp.name) / 'chat_ambience.json'))
        self.broadcast = self.enterContext(patch.object(chat_ambience.manager, 'broadcast', AsyncMock()))
        self.enabled = self.enterContext(
            patch.object(capabilities, 'is_capability_enabled', side_effect=lambda key: key == 'chat_ambience')
        )

    async def test_prompt_is_on_by_default_and_reports_current_state(self):
        import context_builder

        self.assertTrue(capabilities.get_capability_def('chat_ambience').default_enabled)
        self.assertIsNone(chat_ambience.load_state())
        self.assertTrue(chat_ambience.ability_text('测试月亮').endswith('\n当前小家氛围：模式待同步｜无｜无色'))
        await chat_ambience.set_state({'effect': 'snow', 'tint': '#ff5a5f'})
        await chat_ambience.api_set_state({'theme': 'light'})
        prompt = '\n'.join(await capabilities.build_capability_prompt_items('测试月亮'))
        self.assertIn('[小家氛围：效果|颜色|模式]', prompt)
        self.assertIn('#RRGGBB', prompt)
        self.assertIn('无色', prompt)
        self.assertNotIn('颜色编号', prompt)
        self.assertIn('测试月亮', prompt)
        # 静态能力条目中不含动态氛围状态
        self.assertNotIn('当前小家氛围：', prompt)
        with (
            patch.object(context_builder, 'is_capability_enabled', side_effect=lambda key: key == 'chat_ambience'),
            patch.object(context_builder, 'get_device_context_for_prompt', return_value=''),
            patch.object(context_builder, 'build_cli_file_storage_text', return_value=''),
            patch('external_activity.recent_context', AsyncMock(return_value='')),
            patch('external_memories.recent_context', AsyncMock(return_value='')),
        ):
            block = await context_builder.build_ability_block('测试月亮', excluded_capabilities={'post_sentinel'})
        self.assertIn('[小家氛围：效果|颜色|模式]', block)
        self.assertIn('当前小家氛围：日间｜下雪｜#ff5a5f', block)
        self.assertGreater(block.index('当前小家氛围：日间｜下雪｜#ff5a5f'), block.index('</meta>'))
        await chat_ambience.set_state({'tint': '#123456'})
        self.assertTrue(chat_ambience.ability_text('测试月亮').endswith('\n当前小家氛围：日间｜下雪｜#123456'))
        excluded = await capabilities.build_capability_prompt_items('测试月亮', excluded_capabilities={'chat_ambience'})
        self.assertFalse(any('小家氛围' in text for text in excluded))

    async def test_static_prefix_excludes_all_dynamic_state_values(self):
        import context_builder
        import svakom_ai

        await chat_ambience.set_state({'effect': 'aurora', 'tint': '#6558c7'})
        enabled = {'app_supervision', 'chat_ambience', 'transfer', 'svakom', 'english_corner_reminder'}
        with (
            patch.object(capabilities, 'is_capability_enabled', side_effect=lambda key: key in enabled),
            patch.object(context_builder, 'is_capability_enabled', side_effect=lambda key: key in enabled),
            patch.object(svakom_ai, 'state', return_value={'enabled': True, 'epoch': 'e1'}),
            patch.object(svakom_ai, 'capture_permission', return_value=True),
            patch.object(svakom_ai, 'reference_strength_prompt', return_value='当前参考强度：7/10'),
            patch('app_supervision_ai.is_capability_enabled', side_effect=lambda key: key in enabled),
            patch('app_supervision_ai.build_app_supervision_status_text', return_value='【应用监管状态】\n- 整机状态 NORMAL'),
            patch('routes.wallet._get_balance', AsyncMock(return_value=1234.56)),
            patch('english_corner.get_unlearned_count', AsyncMock(return_value=4)),
            patch.object(context_builder, 'get_device_context_for_prompt', return_value=''),
            patch.object(context_builder, 'build_cli_file_storage_text', return_value=''),
            patch('external_activity.recent_context', AsyncMock(return_value='')),
            patch('external_memories.recent_context', AsyncMock(return_value='')),
        ):
            block = await context_builder.build_ability_block('测试月亮', excluded_capabilities={'post_sentinel'})

        meta_end = block.index('</meta>')
        static_prefix = block[:meta_end]
        dynamic_tail = block[meta_end:]

        for static_kw in ('[APP_LOCK:', '[小家氛围：', '[SVAKOM:LOOP:', '[转账：n元]'):
            self.assertIn(static_kw, static_prefix)
        for dynamic_kw in (
            '【应用监管状态】',
            '当前小家氛围：',
            '当前参考强度：7/10',
            '你的钱包当前余额：1234.56元。',
            '学习角目前还有 4 张',
        ):
            self.assertNotIn(dynamic_kw, static_prefix)
            self.assertIn(dynamic_kw, dynamic_tail)

    async def test_ai_command_switches_state_and_is_removed_from_reply(self):
        cleaned = await chat_ambience.process_ambience_commands('外面下雨了。[小家氛围：下雨|#45A8FF]早点睡。', sender='aion')
        self.assertEqual(cleaned, '外面下雨了。早点睡。')
        self.assertEqual(chat_ambience.load_state(), {'effect': 'rain', 'tint': '#45a8ff'})
        self.broadcast.assert_awaited_once_with(
            {'type': 'chat_ambience', 'data': {'effect': 'rain', 'tint': '#45a8ff', 'source': ''}}
        )
        # 只写效果时颜色不变；全角分隔符、3位简写与全角井号也能识别
        await chat_ambience.process_ambience_commands('[小家氛围:落叶]', sender='connor')
        self.assertEqual(chat_ambience.load_state(), {'effect': 'leaves', 'tint': '#45a8ff'})
        await chat_ambience.process_ambience_commands('[小家氛围：＃f8a]', sender='aion')
        self.assertEqual(chat_ambience.load_state(), {'effect': 'leaves', 'tint': '#ff88aa'})
        await chat_ambience.process_ambience_commands('[小家氛围：无｜无色]', sender='aion')
        self.assertEqual(chat_ambience.load_state(), {'effect': 'none', 'tint': ''})
        await chat_ambience.process_ambience_commands('[小家氛围：下雪|#123456]', sender='aion')
        await chat_ambience.process_ambience_commands('[小家氛围：不叠加]', sender='connor')
        self.assertEqual(chat_ambience.load_state(), {'effect': 'snow', 'tint': ''})

    async def test_theme_sync_between_existing_clients_and_both_senders(self):
        await chat_ambience.set_state({'effect': 'rain', 'tint': '#123456'})
        await chat_ambience.api_set_state({'only_missing': True, 'theme': 'light', 'effect': 'none', 'tint': ''})
        self.assertEqual(chat_ambience.state_text(), '当前小家氛围：日间｜下雨｜#123456')
        cleaned = await chat_ambience.process_ambience_commands('晚安。[小家氛围：夜间]', sender='connor')
        self.assertEqual(cleaned, '晚安。')
        self.assertEqual(self.broadcast.await_args.args[0]['data']['theme'], 'dark')
        self.broadcast.reset_mock()
        await chat_ambience.api_set_state({'only_missing': True, 'theme': 'light'})
        self.broadcast.assert_not_awaited()
        self.assertEqual(chat_ambience.state_text(), '当前小家氛围：夜间｜下雨｜#123456')
        await chat_ambience.process_ambience_commands('[小家氛围：樱花|#ff5a5f|日间]', sender='aion')
        self.assertEqual(chat_ambience.state_text(), '当前小家氛围：日间｜樱花｜#ff5a5f')

    async def test_one_shot_bursts_play_without_changing_the_ambience(self):
        await chat_ambience.process_ambience_commands('[小家氛围：樱花|#ff5a5f]', sender='aion')
        self.assertEqual(chat_ambience.load_state(), {'effect': 'sakura', 'tint': '#ff5a5f'})
        cleaned = await chat_ambience.process_ambience_commands('生日快乐！[小家氛围：撒花]', sender='connor')
        self.assertEqual(cleaned, '生日快乐！')
        self.assertEqual(chat_ambience.load_state(), {'effect': 'sakura', 'tint': '#ff5a5f'})
        self.assertEqual(
            self.broadcast.await_args.args[0]['data'],
            {'effect': 'sakura', 'tint': '#ff5a5f', 'source': '', 'burst': 'confetti'},
        )
        # 同一条回复里既切换又放特效
        await chat_ambience.process_ambience_commands('[小家氛围：极光|#4656c9][小家氛围：流星]', sender='aion')
        self.assertEqual(chat_ambience.load_state(), {'effect': 'aurora', 'tint': '#4656c9'})
        self.assertEqual(self.broadcast.await_args.args[0]['data']['burst'], 'meteor')

    async def test_burst_before_any_saved_state_does_not_create_one(self):
        await chat_ambience.process_ambience_commands('[小家氛围：烟花]', sender='aion')
        self.assertIsNone(chat_ambience.load_state())
        self.assertEqual(self.broadcast.await_args.args[0]['data'], {'source': '', 'burst': 'fireworks'})

    async def test_burst_text_parsing_limits_and_cleanup(self):
        await chat_ambience.process_ambience_commands('[小家氛围：樱花|#ff5a5f]', sender='aion')
        cleaned = await chat_ambience.process_ambience_commands(
            '恭喜！[小家氛围：烟花|  “生日快乐”  ]', sender='aion'
        )
        self.assertEqual(cleaned, '恭喜！')
        self.assertEqual(chat_ambience.load_state(), {'effect': 'sakura', 'tint': '#ff5a5f'})
        self.assertEqual(
            self.broadcast.await_args.args[0]['data'],
            {'effect': 'sakura', 'tint': '#ff5a5f', 'source': '', 'burst': 'fireworks', 'burst_text': '生日快乐'},
        )

        # 撒花支持全角分隔与模式组合，且超长祝词截断至 10 字
        await chat_ambience.process_ambience_commands('[小家氛围：夜间｜撒花｜恭贺新春大吉大利万事如意]', sender='connor')
        self.assertEqual(
            self.broadcast.await_args.args[0]['data'],
            {
                'effect': 'sakura',
                'tint': '#ff5a5f',
                'theme': 'dark',
                'source': '',
                'burst': 'confetti',
                'burst_text': '恭贺新春大吉大利万事',
            },
        )
        self.assertNotIn('burst_text', chat_ambience.load_state())

        # 流星不带文字；前一指令的烟花祝词不泄漏到后一指令的流星
        await chat_ambience.process_ambience_commands('[小家氛围：流星|测试]', sender='aion')
        self.assertEqual(self.broadcast.await_args.args[0]['data']['burst'], 'meteor')
        self.assertNotIn('burst_text', self.broadcast.await_args.args[0]['data'])

        await chat_ambience.process_ambience_commands('[小家氛围：烟花|生日快乐][小家氛围：流星]', sender='aion')
        self.assertEqual(self.broadcast.await_args.args[0]['data']['burst'], 'meteor')
        self.assertNotIn('burst_text', self.broadcast.await_args.args[0]['data'])

        # 畸形色号不误当成祝词
        await chat_ambience.process_ambience_commands('[小家氛围：烟花|#12345]', sender='aion')
        self.assertEqual(self.broadcast.await_args.args[0]['data']['burst'], 'fireworks')
        self.assertNotIn('burst_text', self.broadcast.await_args.args[0]['data'])

    async def test_burst_text_command_is_hidden_from_stream_and_speech(self):
        from context_builder import strip_tool_commands
        from safe_live_stream import consume_safe_live_stream
        from tts import _strip_tags
        from web_search import WebCommandStreamFilter

        text = '祝宝宝生日快乐！[小家氛围：烟花|生日快乐]许个愿吧。'
        filtered = WebCommandStreamFilter()
        self.assertEqual(''.join(filtered.feed(char) for char in text) + filtered.flush(), '祝宝宝生日快乐！许个愿吧。')
        self.assertEqual(strip_tool_commands(text), '祝宝宝生日快乐！许个愿吧。')
        self.assertNotIn('小家氛围', _strip_tags(text))
        self.assertNotIn('生日快乐]', _strip_tags(text))

        async def source():
            for char in text:
                yield char

        visible = []
        result = await consume_safe_live_stream(source(), visible.append)
        self.assertEqual(result.committed_text, text)
        self.assertEqual(''.join(visible), '祝宝宝生日快乐！许个愿吧。')

    async def test_prompt_and_frontend_list_every_effect(self):
        prompt = chat_ambience.ability_text('测试月亮')
        for name in [*chat_ambience.EFFECTS.values(), *chat_ambience.BURSTS]:
            self.assertIn(name, prompt)
        source = (Path(__file__).parent / 'static' / 'chat-ambience.js').read_text(encoding='utf-8')
        frontend_ids = set(re.findall(r"\['(\w+)', '[^']+', '[^']+'\]", source))
        backend_ids = (set(chat_ambience.EFFECTS) - {'none'}) | set(chat_ambience.BURSTS.values())
        self.assertEqual(frontend_ids, backend_ids)

    async def test_disabled_unknown_and_user_commands_change_nothing(self):
        await chat_ambience.process_ambience_commands('[小家氛围：下冰雹|9|#12345|#gggggg|red|5]', sender='aion')
        await chat_ambience.process_ambience_commands('[小家氛围：下雪|#ff5a5f]', sender='user')
        self.enabled.side_effect = None
        self.enabled.return_value = False
        cleaned = await chat_ambience.process_ambience_commands('好呀[小家氛围：下雪|#ff5a5f]', sender='aion')
        self.assertEqual(cleaned, '好呀')
        self.assertIsNone(chat_ambience.load_state())
        self.broadcast.assert_not_awaited()

    async def test_manual_change_keeps_only_valid_fields(self):
        result = await chat_ambience.api_set_state({'effect': 'wind', 'tint': 'red', 'source': 'abc'})
        self.assertEqual(result['state'], {'effect': 'wind', 'tint': ''})
        self.assertEqual(self.broadcast.await_args.args[0]['data']['source'], 'abc')
        self.assertEqual((await chat_ambience.api_get_state())['state'], {'effect': 'wind', 'tint': ''})

    async def test_rainbow_tint_command_api_and_state_text(self):
        cleaned = await chat_ambience.process_ambience_commands('换个呼吸流光。[小家氛围：极光|流光|夜间]', sender='aion')
        self.assertEqual(cleaned, '换个呼吸流光。')
        self.assertEqual(chat_ambience.load_state(), {'effect': 'aurora', 'tint': 'rainbow', 'theme': 'dark'})
        self.assertEqual(chat_ambience.state_text(), '当前小家氛围：夜间｜极光｜流光')
        self.assertEqual(self.broadcast.await_args.args[0]['data']['tint'], 'rainbow')

        await chat_ambience.process_ambience_commands('[小家氛围：无色]', sender='connor')
        self.assertEqual(chat_ambience.load_state(), {'effect': 'aurora', 'tint': '', 'theme': 'dark'})

        await chat_ambience.process_ambience_commands('[小家氛围：跑马灯]', sender='connor')
        self.assertEqual(chat_ambience.load_state()['tint'], 'rainbow')

        res = await chat_ambience.api_set_state({'tint': 'RAINBOW'})
        self.assertEqual(res['state']['tint'], 'rainbow')
        res = await chat_ambience.api_set_state({'tint': '#45a8ff'})
        self.assertEqual(res['state']['tint'], '#45a8ff')

    async def test_command_is_hidden_from_stream_and_speech(self):
        from context_builder import strip_tool_commands
        from safe_live_stream import consume_safe_live_stream
        from tts import _strip_tags
        from web_search import WebCommandStreamFilter

        text = '外面下雨了。[小家氛围：下雨|#45a8ff]早点睡。'
        filtered = WebCommandStreamFilter()
        self.assertEqual(''.join(filtered.feed(char) for char in text) + filtered.flush(), '外面下雨了。早点睡。')
        self.assertEqual(strip_tool_commands(text), '外面下雨了。早点睡。')
        self.assertNotIn('小家氛围', _strip_tags(text))

        async def source():
            for char in text:
                yield char

        visible = []
        result = await consume_safe_live_stream(source(), visible.append)
        self.assertEqual(result.committed_text, text)
        self.assertEqual(''.join(visible), '外面下雨了。早点睡。')

    async def test_system_notice_written_for_valid_ai_commands_only(self):
        saved = []

        async def save_notice(msg):
            saved.append(msg)

        with patch.object(chat_ambience, '_resolve_actor_name', side_effect=lambda s: 'Aion' if s == 'aion' else 'Connor'):
            await chat_ambience.process_ambience_commands(
                '晚安。[小家氛围：夜间|泡泡]', sender='aion', save_system_message=save_notice
            )
            await chat_ambience.process_ambience_commands(
                '[小家氛围：无|无色]', sender='connor', save_system_message=save_notice
            )
            await chat_ambience.process_ambience_commands(
                '[小家氛围：流光|日间]', sender='aion', save_system_message=save_notice
            )
            await chat_ambience.process_ambience_commands(
                '[小家氛围：#45a8ff]', sender='connor', save_system_message=save_notice
            )
            await chat_ambience.process_ambience_commands(
                '[小家氛围：烟花|生日快乐]', sender='aion', save_system_message=save_notice
            )
            await chat_ambience.process_ambience_commands(
                '[小家氛围：流星]', sender='connor', save_system_message=save_notice
            )
            # 无效指令、用户发送、禁用时不落系统提示
            await chat_ambience.process_ambience_commands(
                '[小家氛围：下冰雹]', sender='aion', save_system_message=save_notice
            )
            await chat_ambience.process_ambience_commands(
                '[小家氛围：下雪]', sender='user', save_system_message=save_notice
            )
            self.enabled.side_effect = None
            self.enabled.return_value = False
            await chat_ambience.process_ambience_commands(
                '[小家氛围：下雪]', sender='aion', save_system_message=save_notice
            )

        self.assertEqual(saved, [
            'Aion切换了夜间模式，打开泡泡氛围',
            'Connor关闭了氛围动效，取消了叠色',
            'Aion切换了日间模式，开启流光叠色',
            'Connor叠加了 #45a8ff 色调',
            'Aion放了烟花特效「生日快乐」',
            'Connor放了流星特效',
        ])


if __name__ == '__main__':
    unittest.main()
