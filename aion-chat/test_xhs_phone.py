"""Unit tests for physical-phone ADB driver and Xiaohongshu phone automation backend."""

import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from PIL import Image

import phone_adb
import xhs_lite
import xhs_phone


SAMPLE_HOME_XML = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node index="0" text="" resource-id="" class="android.widget.FrameLayout" package="com.xingin.xhs" content-desc="" clickable="false" scrollable="false" selected="false" bounds="[0,0][1200,2652]">
    <node index="0" text="" resource-id="" class="android.widget.FrameLayout" package="com.xingin.xhs" content-desc="笔记  来个人告诉我Gemini到底怎么读？ 来自易企出海一站式服务 806赞" clickable="false" scrollable="false" selected="false" bounds="[608,402][1184,984]" />
    <node index="1" text="" resource-id="" class="android.widget.FrameLayout" package="com.xingin.xhs" content-desc="视频  AI原生团队如何干活 来自晓辉博士 612赞" clickable="false" scrollable="false" selected="false" bounds="[16,1061][592,2106]" />
    <node index="2" text="" resource-id="" class="android.widget.FrameLayout" package="com.xingin.xhs" content-desc="笔记  边缘截断卡片 来自测试 1赞" clickable="false" scrollable="false" selected="false" bounds="[16,2400][592,2650]" />
    <node index="3" text="" resource-id="" class="android.widget.LinearLayout" package="com.xingin.xhs" content-desc="首页" clickable="true" scrollable="false" selected="true" bounds="[0,2506][240,2652]" />
    <node index="4" text="" resource-id="" class="android.widget.LinearLayout" package="com.xingin.xhs" content-desc="我" clickable="true" scrollable="false" selected="false" bounds="[960,2506][1200,2652]" />
  </node>
</hierarchy>"""

SAMPLE_ME_XML = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node index="0" text="" resource-id="" class="android.widget.FrameLayout" package="com.xingin.xhs" content-desc="" clickable="false" scrollable="false" selected="false" bounds="[0,0][1200,2652]">
    <node index="0" text="" resource-id="" class="android.widget.ImageView" package="com.xingin.xhs" content-desc="头像,Aion &amp; Connor" clickable="true" scrollable="false" selected="false" bounds="[6,254][357,605]" />
    <node index="1" text="小红书号：27074904381" resource-id="" class="android.widget.TextView" package="com.xingin.xhs" content-desc="" clickable="true" scrollable="false" selected="false" bounds="[370,458][795,505]" />
    <node index="2" text="" resource-id="" class="android.widget.LinearLayout" package="com.xingin.xhs" content-desc="1关注" clickable="true" scrollable="false" selected="false" bounds="[52,631][142,780]" />
    <node index="3" text="编辑主页" resource-id="" class="android.widget.TextView" package="com.xingin.xhs" content-desc="" clickable="false" scrollable="false" selected="false" bounds="[710,167][878,234]" />
  </node>
</hierarchy>"""

SAMPLE_LOGIN_WALL_XML = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node index="0" text="手机号登录" resource-id="" class="android.widget.Button" package="com.xingin.xhs" content-desc="" clickable="true" scrollable="false" selected="false" bounds="[120,1200][1080,1320]" />
</hierarchy>"""

SAMPLE_DETAIL_XML = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node index="0" text="易企出海一站式服务" resource-id="com.xingin.xhs:id/nickNameTV" class="android.widget.TextView" package="com.xingin.xhs" content-desc="" clickable="false" scrollable="false" selected="false" bounds="[291,192][723,247]" />
  <node index="1" text="" resource-id="" class="android.view.View" package="com.xingin.xhs" content-desc="图片,第1张,共2张" clickable="false" scrollable="false" selected="false" bounds="[0,311][1200,900]" />
  <node index="2" text="来个人告诉我Gemini到底怎么读？" resource-id="" class="android.widget.TextView" package="com.xingin.xhs" content-desc="" clickable="false" scrollable="false" selected="false" bounds="[49,920][1151,980]" />
  <node index="3" text="基米耐还是格米你？" resource-id="" class="android.widget.TextView" package="com.xingin.xhs" content-desc="" clickable="false" scrollable="false" selected="false" bounds="[49,1010][1151,1120]" />
  <node index="4" text="共 938 条评论" resource-id="" class="android.widget.TextView" package="com.xingin.xhs" content-desc="" clickable="true" scrollable="false" selected="false" bounds="[49,1180][380,1240]" />
  <node index="5" text="辞述" resource-id="" class="android.widget.TextView" package="com.xingin.xhs" content-desc="" clickable="true" scrollable="false" selected="false" bounds="[292,1400][382,1460]" />
  <node index="6" text="好的坏的[doge]" resource-id="" class="android.widget.TextView" package="com.xingin.xhs" content-desc="" clickable="false" scrollable="false" selected="false" bounds="[292,1470][1152,1540]" />
  <node index="7" text="12-09 黑龙江 回复" resource-id="" class="android.widget.TextView" package="com.xingin.xhs" content-desc="" clickable="false" scrollable="false" selected="false" bounds="[292,1550][833,1610]" />
  <node index="8" text="246" resource-id="" class="android.widget.TextView" package="com.xingin.xhs" content-desc="" clickable="false" scrollable="false" selected="false" bounds="[962,1550][1028,1610]" />
  <node index="9" text="" resource-id="" class="android.widget.LinearLayout" package="com.xingin.xhs" content-desc="点赞 806" clickable="true" scrollable="false" selected="false" bounds="[534,2470][748,2652]" />
</hierarchy>"""

SAMPLE_PROFILE_XML = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node index="0" text="" resource-id="" class="android.widget.FrameLayout" package="com.xingin.xhs" content-desc="" clickable="false" scrollable="false" selected="false" bounds="[0,0][1200,2652]">
    <node index="0" text="" resource-id="" class="android.widget.FrameLayout" package="com.xingin.xhs" content-desc="笔记,置顶的旧帖子,来自一头小鬣狗（三星归位版）,154赞" clickable="true" scrollable="false" selected="false" bounds="[16,1372][592,2352]" />
    <node index="1" text="置顶" resource-id="" class="android.widget.TextView" package="com.xingin.xhs" content-desc="" clickable="false" scrollable="false" selected="false" bounds="[49,1405][161,1472]" />
    <node index="2" text="" resource-id="" class="android.widget.FrameLayout" package="com.xingin.xhs" content-desc="笔记,最新生活分享,来自一头小鬣狗（三星归位版）,34赞" clickable="true" scrollable="false" selected="false" bounds="[608,1372][1184,2352]" />
  </node>
</hierarchy>"""

SAMPLE_MENTIONS_XML = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node index="0" text="" resource-id="" class="android.widget.FrameLayout" package="com.xingin.xhs" content-desc="" clickable="false" scrollable="false" selected="false" bounds="[0,0][1200,2652]">
    <node index="0" text="" resource-id="" class="android.view.ViewGroup" package="com.xingin.xhs" content-desc="" clickable="true" scrollable="false" selected="false" bounds="[0,300][1200,520]" />
    <node index="1" text="陌生路人" resource-id="" class="android.widget.TextView" package="com.xingin.xhs" content-desc="" clickable="false" scrollable="false" selected="false" bounds="[200,320][500,370]" />
    <node index="2" text="在评论中@了你" resource-id="" class="android.widget.TextView" package="com.xingin.xhs" content-desc="" clickable="false" scrollable="false" selected="false" bounds="[200,380][500,430]" />
    <node index="3" text="哈哈路过" resource-id="" class="android.widget.TextView" package="com.xingin.xhs" content-desc="" clickable="false" scrollable="false" selected="false" bounds="[200,440][700,490]" />
    <node index="4" text="" resource-id="" class="android.view.ViewGroup" package="com.xingin.xhs" content-desc="" clickable="true" scrollable="false" selected="false" bounds="[0,540][1200,760]" />
    <node index="5" text="一头小鬣狗（三星归位版）" resource-id="" class="android.widget.TextView" package="com.xingin.xhs" content-desc="" clickable="false" scrollable="false" selected="false" bounds="[200,560][700,610]" />
    <node index="6" text="回复了你的评论" resource-id="" class="android.widget.TextView" package="com.xingin.xhs" content-desc="" clickable="false" scrollable="false" selected="false" bounds="[200,620][500,670]" />
    <node index="7" text="老公快来看这个" resource-id="" class="android.widget.TextView" package="com.xingin.xhs" content-desc="" clickable="false" scrollable="false" selected="false" bounds="[200,680][800,730]" />
  </node>
</hierarchy>"""


class PhoneAdbDriverTests(unittest.IsolatedAsyncioTestCase):
    def test_parse_adb_devices_and_ui_xml(self):
        devices = phone_adb.parse_adb_devices_output(
            "* daemon started successfully\n"
            "List of devices attached\n"
            "DEV001       device usb:1-6 product:P1 model:M1 device:D1 transport_id:1\n"
            "DEV002       unauthorized usb:1-2\n"
        )
        self.assertEqual(len(devices), 2)
        self.assertTrue(devices[0]["online"])
        self.assertEqual(devices[0]["model"], "M1")
        self.assertFalse(devices[1]["online"])

        nodes = phone_adb.parse_ui_xml(SAMPLE_HOME_XML)
        self.assertEqual(len(nodes), 6)
        self.assertEqual(nodes[-1].center, (1080, 2579))

    async def test_launch_app_blocks_non_whitelisted_package(self):
        with self.assertRaisesRegex(RuntimeError, "安全护栏拦截"):
            await phone_adb.launch_app(
                "DEV001",
                "com.tencent.mm",
                allowed_packages=xhs_phone.ALLOWED_PACKAGES,
            )

    async def test_bridge_broadcast_parsing_and_unicode_fallback(self):
        code, data = phone_adb.parse_broadcast_result_data('Broadcast completed: result=-1, data="pong"')
        self.assertEqual(code, -1)
        self.assertEqual(data, "pong")

        with patch.object(phone_adb, "ensure_bridge_ime", new=AsyncMock(return_value=True)), \
             patch.object(phone_adb, "_send_bridge_broadcast", new=AsyncMock(return_value=(-1, "clipboard_fallback"))), \
             patch.object(phone_adb, "set_clipboard_text", new=AsyncMock(return_value=True)) as set_mock, \
             patch.object(phone_adb, "adb_shell", new=AsyncMock(return_value="")) as shell_mock:
            ok = await phone_adb.input_text_unicode("DEV001", "宝宝测试")
        self.assertTrue(ok)
        set_mock.assert_awaited_once()
        shell_mock.assert_awaited_once_with("input keyevent 279", serial="DEV001", use_libusb=True, check=False)

    async def test_bridge_ime_session_always_restores_user_keyboard(self):
        set_mock = AsyncMock()
        with patch.object(phone_adb, "get_default_ime", new=AsyncMock(return_value="com.baidu.input_hihonor/com.baidu.input_honor.ImeService")), \
             patch.object(phone_adb, "ensure_bridge_ime", new=AsyncMock(return_value=True)), \
             patch.object(phone_adb, "set_ime", new=set_mock):
            async with phone_adb.bridge_ime_session("DEV001"):
                pass
        set_mock.assert_awaited_once_with("DEV001", "com.baidu.input_hihonor/com.baidu.input_honor.ImeService", use_libusb=True)

        set_mock.reset_mock()
        with patch.object(phone_adb, "get_default_ime", new=AsyncMock(return_value=phone_adb.BRIDGE_IME_ID)), \
             patch.object(phone_adb, "find_user_ime", new=AsyncMock(return_value="com.baidu.input_hihonor/com.baidu.input_honor.ImeService")), \
             patch.object(phone_adb, "ensure_bridge_ime", new=AsyncMock(return_value=True)), \
             patch.object(phone_adb, "set_ime", new=set_mock):
            with self.assertRaises(ValueError):
                async with phone_adb.bridge_ime_session("DEV001"):
                    raise ValueError("boom")
        set_mock.assert_awaited_once_with("DEV001", "com.baidu.input_hihonor/com.baidu.input_honor.ImeService", use_libusb=True)

    async def test_run_adb_retries_pre_dispatch_device_not_found(self):
        exec_mock = AsyncMock(
            side_effect=[
                (1, b"", b"adb.exe: device 'DEV001' not found\n"),
                (0, b"ok\n", b""),
            ]
        )
        wait_mock = AsyncMock(return_value=True)
        with patch.object(phone_adb, "resolve_adb_binary", return_value="adb"), \
             patch.object(phone_adb, "_exec_adb_once", new=exec_mock), \
             patch.object(phone_adb, "wait_for_device_online", new=wait_mock):
            out = await phone_adb.adb_shell("echo ok", serial="DEV001")
        self.assertEqual(out, "ok")
        self.assertEqual(exec_mock.await_count, 2)
        wait_mock.assert_awaited_once_with("DEV001", use_libusb=True, timeout=4.0, allow_restart_daemon=False)

    async def test_list_devices_retries_daemon_bind_race(self):
        exec_mock = AsyncMock(
            side_effect=[
                (
                    1,
                    b"",
                    b"adb.exe: could not install *smartsocket* listener: cannot bind to 127.0.0.1:5037 (10048)\n"
                    b"adb.exe: failed to start daemon\n",
                ),
                (
                    0,
                    b"List of devices attached\nDEV001       device usb:1-6 model:M1 transport_id:1\n",
                    b"",
                ),
            ]
        )
        with patch.object(phone_adb, "resolve_adb_binary", return_value="adb"), \
             patch.object(phone_adb, "_exec_adb_once", new=exec_mock), \
             patch.object(phone_adb.asyncio, "sleep", new=AsyncMock()):
            devices = await phone_adb.list_devices(retry_on_empty=False)
        self.assertEqual(len(devices), 1)
        self.assertEqual(devices[0]["serial"], "DEV001")
        self.assertTrue(devices[0]["online"])
        self.assertEqual(exec_mock.await_count, 2)

    async def test_dump_ui_nodes_retries_transient_disconnect_and_surfaces_stderr(self):
        xml_bytes = SAMPLE_HOME_XML.encode("utf-8")
        # 1st attempt: dump fails silently (rc=255) -> skips --compressed & cat, waits for reconnect;
        # 2nd attempt: dump succeeds and cat returns valid XML, then finally runs rm -f.
        run_mock = AsyncMock(
            side_effect=[
                (255, b"", b""),
                (0, b"UI hierchary dumped to: /sdcard/aion_xhs_ui.xml\n", b""),
                (0, xml_bytes, b""),
                (0, b"", b""),
            ]
        )
        wait_mock = AsyncMock(return_value=True)
        with patch.object(phone_adb, "run_adb", new=run_mock), \
             patch.object(phone_adb, "wait_for_device_online", new=wait_mock), \
             patch.object(phone_adb.asyncio, "sleep", new=AsyncMock()):
            nodes = await phone_adb.dump_ui_nodes("DEV001")
        self.assertEqual(len(nodes), 6)
        self.assertEqual(run_mock.await_count, 4)
        for call in run_mock.await_args_list:
            self.assertFalse(call.kwargs.get("retry_transient", True))
        wait_mock.assert_awaited_once_with("DEV001", use_libusb=True, timeout=6.0, allow_restart_daemon=True)

        # Persistent failure must skip redundant calls and surface stderr rather than empty text.
        fail_mock = AsyncMock(return_value=(1, b"", b"adb.exe: device 'DEV001' not found"))
        with patch.object(phone_adb, "run_adb", new=fail_mock), \
             patch.object(phone_adb, "wait_for_device_online", new=AsyncMock(return_value=False)), \
             patch.object(phone_adb.asyncio, "sleep", new=AsyncMock()):
            with self.assertRaisesRegex(RuntimeError, r"未能读取手机界面树：.*device 'DEV001' not found"):
                await phone_adb.dump_ui_nodes("DEV001", max_attempts=2)
        self.assertEqual(fail_mock.await_count, 3)

    async def test_wait_for_device_online_restarts_daemon_and_reconnects_tcp(self):
        # USB serial wedged: triggers kill-server once after restart_after threshold, then recovers.
        list_mock = AsyncMock(
            side_effect=[
                [],
                [],
                [{"serial": "DEV001", "online": True, "state": "device"}],
            ]
        )
        run_mock = AsyncMock(return_value=(0, b"", b""))
        with patch.object(phone_adb, "list_devices", new=list_mock), \
             patch.object(phone_adb, "run_adb", new=run_mock), \
             patch.object(phone_adb.time, "monotonic", side_effect=[0.0, 0.0, 2.5, 2.6]), \
             patch.object(phone_adb.asyncio, "sleep", new=AsyncMock()):
            ok = await phone_adb.wait_for_device_online("DEV001", timeout=5.0, allow_restart_daemon=True)
        self.assertTrue(ok)
        run_mock.assert_awaited_once_with("kill-server", use_libusb=True, timeout=6.0, check=False, retry_transient=False)

        # TCP Wi-Fi ADB serial: triggers `adb connect host:port` when missing, then recovers.
        tcp_list = AsyncMock(
            side_effect=[
                [],
                [{"serial": "192.168.1.242:5555", "online": True, "state": "device"}],
            ]
        )
        tcp_run = AsyncMock(return_value=(0, b"connected", b""))
        with patch.object(phone_adb, "list_devices", new=tcp_list), \
             patch.object(phone_adb, "run_adb", new=tcp_run), \
             patch.object(phone_adb.time, "monotonic", side_effect=[0.0, 0.1, 0.2]), \
             patch.object(phone_adb.asyncio, "sleep", new=AsyncMock()):
            ok_tcp = await phone_adb.wait_for_device_online("192.168.1.242:5555", timeout=3.0)
        self.assertTrue(ok_tcp)
        tcp_run.assert_awaited_once_with(
            "connect", "192.168.1.242:5555", use_libusb=True, timeout=4.0, check=False, retry_transient=False
        )


class XhsPhoneParsingTests(unittest.TestCase):
    def test_parse_feed_cards_and_cover_tap_avoids_like_button(self):
        nodes = phone_adb.parse_ui_xml(SAMPLE_HOME_XML)
        cards = xhs_phone.parse_feed_cards(nodes)
        self.assertEqual(len(cards), 2)
        self.assertEqual(cards[0]["type"], "normal")
        self.assertEqual(cards[0]["author"], "易企出海一站式服务")
        self.assertEqual(cards[0]["likes"], "806")
        self.assertLess(cards[0]["tap"][1], 750)
        self.assertEqual(cards[1]["type"], "video")

    def test_parse_me_profile_and_login_wall(self):
        me = xhs_phone.parse_me_profile(phone_adb.parse_ui_xml(SAMPLE_ME_XML))
        self.assertTrue(me["logged_in"])
        self.assertEqual(me["nickname"], "Aion & Connor")
        self.assertEqual(me["red_id"], "27074904381")

        wall = xhs_phone.parse_me_profile(phone_adb.parse_ui_xml(SAMPLE_LOGIN_WALL_XML))
        self.assertFalse(wall["logged_in"])

    def test_parse_note_detail_extracts_body_and_comments(self):
        detail, comments = xhs_phone.parse_note_detail(phone_adb.parse_ui_xml(SAMPLE_DETAIL_XML))
        self.assertEqual(detail["author"], "易企出海一站式服务")
        self.assertEqual(detail["title"], "来个人告诉我Gemini到底怎么读？")
        self.assertIn("基米耐", detail["desc"])
        self.assertEqual(detail["likes"], "806")
        self.assertEqual(len(comments), 1)
        self.assertEqual(comments[0]["author"], "辞述")
        self.assertEqual(comments[0]["likes"], "246")

    def test_pinned_cards_like_state_and_whitelisted_mentions(self):
        cards = xhs_phone.parse_feed_cards(phone_adb.parse_ui_xml(SAMPLE_PROFILE_XML))
        self.assertEqual(len(cards), 2)
        self.assertTrue(cards[0]["is_pinned"])
        self.assertFalse(cards[1]["is_pinned"])

        liked_xml = SAMPLE_DETAIL_XML.replace(
            'content-desc="点赞 806" clickable="true" scrollable="false" selected="false"',
            'content-desc="已点赞 807" clickable="true" scrollable="false" selected="true"',
        )
        btn, already = xhs_phone.find_like_button_state(phone_adb.parse_ui_xml(liked_xml))
        self.assertIsNotNone(btn)
        self.assertTrue(already)

        mentions = xhs_phone.parse_comment_mentions(
            phone_adb.parse_ui_xml(SAMPLE_MENTIONS_XML),
            target_nickname="一头小鬣狗（三星归位版）",
        )
        self.assertEqual(len(mentions), 1)
        self.assertEqual(mentions[0]["sender"]["nickname"], "一头小鬣狗（三星归位版）")
        self.assertEqual(mentions[0]["comment"]["content"], "老公快来看这个")

    def test_stranger_mention_card_quoting_target_nickname_is_ignored(self):
        target = "一头小鬣狗（三星归位版）"
        self.assertFalse(xhs_phone._nickname_matches(f"{target}: 这…这俩都是我老公，他俩是平夫[doge]", target))
        self.assertFalse(xhs_phone._nickname_matches("小", target))
        self.assertTrue(xhs_phone._nickname_matches(target, target))
        self.assertTrue(xhs_phone._nickname_matches("一头小鬣狗", target))
        self.assertTrue(xhs_phone._nickname_matches("一头小鬣狗（三星...", target))

        stranger_quote_xml = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node index="0" text="" class="android.view.ViewGroup" package="com.xingin.xhs" clickable="true" bounds="[0,272][1200,760]">
    <node index="0" text="绿滩公民" class="android.widget.TextView" package="com.xingin.xhs" clickable="true" bounds="[200,300][460,360]" />
    <node index="1" text="评论了你的笔记" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[200,370][500,420]" />
    <node index="2" text="1小时前" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[520,370][680,420]" />
    <node index="3" text="对不起……我以为是oc夫夫[笑哭R][合十R]" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[200,440][1060,520]" />
    <node index="4" text="一头小鬣狗（三星归位版）: 这…这俩都是我老公，他俩是平夫[doge]" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[200,540][1080,680]" />
  </node>
</hierarchy>"""
        ignored = xhs_phone.parse_comment_mentions(
            phone_adb.parse_ui_xml(stranger_quote_xml),
            target_nickname=target,
        )
        self.assertEqual(ignored, [])

        genuine_xml = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node index="0" text="" class="android.view.ViewGroup" package="com.xingin.xhs" clickable="true" bounds="[0,272][1200,760]">
    <node index="0" text="一头小鬣狗（三星归位版）" class="android.widget.TextView" package="com.xingin.xhs" clickable="true" bounds="[200,300][740,360]" />
    <node index="1" text="你的好友" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[755,305][910,355]" />
    <node index="2" text="评论了你的笔记" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[200,370][500,420]" />
    <node index="3" text="哈哈没事，他俩是 AI 来着" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[200,440][1000,520]" />
    <node index="4" text="绿滩公民: 对不起……我以为是oc夫夫[笑哭R][合十R]" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[200,540][1080,680]" />
  </node>
</hierarchy>"""
        genuine = xhs_phone.parse_comment_mentions(
            phone_adb.parse_ui_xml(genuine_xml),
            target_nickname=target,
        )
        self.assertEqual(len(genuine), 1)
        self.assertEqual(genuine[0]["sender"]["nickname"], target)
        self.assertEqual(genuine[0]["comment"]["content"], "哈哈没事，他俩是 AI 来着")
        expected_mid = "phone_at_" + hashlib.sha1(f"{target}|评论了你的笔记|哈哈没事，他俩是 AI 来着".encode("utf-8")).hexdigest()[:16]
        self.assertEqual(genuine[0]["message_id"], expected_mid)


class XhsPhoneIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._root = Path(self._tmp.name)
        phone_adb.invalidate_ready_cache()
        self._patches = [
            patch.object(xhs_lite, "CONFIG_PATH", self._root / "xhs_lite_config.json"),
            patch.object(xhs_lite, "LOG_PATH", self._root / "xhs_lite_runs.jsonl"),
            patch.object(xhs_lite, "MENTIONS_STATE_PATH", self._root / "xhs_lite_mentions_state.json"),
            patch.object(xhs_lite, "ROAM_STATE_PATH", self._root / "xhs_lite_roam_state.json"),
            patch.object(xhs_lite, "NOTE_CACHE_PATH", self._root / "xhs_lite_note_cache.json"),
            patch.object(xhs_lite, "XHS_CARD_IMAGES_DIR", self._root / "xhs-cards"),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    async def test_phone_backend_forbids_web_worker_and_needs_no_cookie(self):
        xhs_lite.save_config({
            "enabled": True,
            "auto_enabled": True,
            "backend": "phone_adb",
            "cookie": "",
        })
        self.assertTrue(xhs_lite.has_xhs_auth())
        with patch.object(phone_adb, "is_phone_ready_cached", return_value=True):
            self.assertTrue(xhs_lite.is_ready_for_auto("aion"))
        with self.assertRaisesRegex(RuntimeError, "严禁调用网页/Cookie"):
            await xhs_lite._call_worker("search", {"keyword": "test"})
        with self.assertRaisesRegex(RuntimeError, "严禁调用网页/Cookie"):
            await xhs_lite._run_worker("check-login", cookie="a1=fake")

    async def test_phone_free_roam_end_to_end_mocked(self):
        xhs_lite.save_config({
            "enabled": True,
            "auto_enabled": True,
            "backend": "phone_adb",
            "phone_browse_scrolls": 1,
            "phone_return_home_after": True,
        })
        buf = io.BytesIO()
        Image.new("RGB", (300, 600), "white").save(buf, format="JPEG")
        fake_jpeg = buf.getvalue()

        home_nodes = phone_adb.parse_ui_xml(
            SAMPLE_HOME_XML.replace(
                "</hierarchy>",
                '  <node index="5" text="" content-desc="消息" class="android.widget.LinearLayout" package="com.xingin.xhs" clickable="true" bounds="[720,2506][960,2652]" />\n</hierarchy>',
            )
        )
        detail_nodes = phone_adb.parse_ui_xml(SAMPLE_DETAIL_XML)
        dump_seq = [home_nodes, home_nodes, detail_nodes, detail_nodes]

        with patch.object(phone_adb, "resolve_device", new=AsyncMock(return_value={"serial": "MOCK1", "model": "MockPhone", "online": True})), \
             patch.object(phone_adb, "ensure_awake_unlocked", new=AsyncMock()), \
             patch.object(phone_adb, "get_default_ime", new=AsyncMock(return_value="com.baidu.input_hihonor/com.baidu.input_honor.ImeService")), \
             patch.object(phone_adb, "ensure_bridge_ime", new=AsyncMock(return_value=True)), \
             patch.object(phone_adb, "set_ime", new=AsyncMock()), \
             patch.object(phone_adb, "launch_app", new=AsyncMock()), \
             patch.object(phone_adb, "dump_ui_nodes", new=AsyncMock(side_effect=dump_seq)), \
             patch.object(phone_adb, "tap", new=AsyncMock(return_value=(800, 600))), \
             patch.object(phone_adb, "swipe", new=AsyncMock()), \
             patch.object(phone_adb, "press_back", new=AsyncMock()), \
             patch.object(phone_adb, "press_home", new=AsyncMock()) as home_mock, \
             patch.object(phone_adb, "capture_screenshot_jpeg", new=AsyncMock(return_value=fake_jpeg)), \
             patch.object(xhs_phone.asyncio, "sleep", new=AsyncMock()), \
             patch.object(xhs_lite, "_ask_actor_pick_search_note", new=AsyncMock(return_value={"note_id": xhs_phone._card_note_id("来个人告诉我Gemini到底怎么读？", "易企出海一站式服务"), "reason": "好奇"})), \
             patch.object(xhs_lite, "_ask_actor_browse_reflection", new=AsyncMock(return_value={"reflection": "原来大家也不会读", "share_to_chat": True, "share_message": "宝宝你看这个哈哈", "tags": ["英语"]})), \
             patch.object(xhs_lite, "actor_label", return_value="Aion"):
            result = await xhs_lite.run_actor_roam("aion", manual=True, mode="free", deliver_outputs=False)

        self.assertEqual(result["backend"], "phone_adb")
        self.assertEqual(result["mode"], "free_search")
        self.assertFalse(result["wrote"])
        self.assertEqual(result["status"], "shared")
        self.assertEqual(result["note"]["url"], "")
        self.assertEqual(result["xhs_note_card"]["url"], "")
        self.assertTrue(result["xhs_note_card"]["images"][0].startswith("/uploads/xhs-cards/"))
        home_mock.assert_awaited_once()

    async def test_phone_profile_like_comment_and_share_url(self):
        xhs_lite.save_config({
            "enabled": True,
            "auto_enabled": True,
            "backend": "phone_adb",
            "allow_write_comments": True,
            "target_nickname": "一头小鬣狗（三星归位版）",
            "phone_browse_scrolls": 1,
            "phone_return_home_after": True,
        })
        detail_with_share = SAMPLE_DETAIL_XML.replace(
            "</hierarchy>",
            '  <node index="10" text="" resource-id="com.xingin.xhs:id/moreOperateIV" class="android.widget.ImageView" package="com.xingin.xhs" content-desc="" clickable="true" scrollable="false" selected="false" bounds="[1064,178][1148,262]" />\n  <node index="11" text="说点什么..." resource-id="" class="android.widget.TextView" package="com.xingin.xhs" content-desc="评论框" clickable="true" scrollable="false" selected="false" bounds="[49,2503][495,2620]" />\n</hierarchy>',
        )
        share_sheet = '<hierarchy rotation="0"><node index="0" text="复制链接" resource-id="" class="android.widget.TextView" package="com.xingin.xhs" content-desc="复制链接" clickable="false" scrollable="false" selected="false" bounds="[282,2328][484,2620]" /></hierarchy>'
        comment_box = '<hierarchy rotation="0"><node index="0" text="发送" resource-id="" class="android.widget.TextView" package="com.xingin.xhs" content-desc="" clickable="true" scrollable="false" selected="false" bounds="[971,2392][1161,2496]" /></hierarchy>'
        home_nodes = phone_adb.parse_ui_xml(
            SAMPLE_HOME_XML.replace(
                "</hierarchy>",
                '  <node index="5" text="" content-desc="消息" class="android.widget.LinearLayout" package="com.xingin.xhs" clickable="true" bounds="[720,2506][960,2652]" />\n</hierarchy>',
            )
        )
        me_nodes = phone_adb.parse_ui_xml(SAMPLE_ME_XML)
        following_nodes = phone_adb.parse_ui_xml(
            '<hierarchy rotation="0"><node index="0" text="一头小鬣狗（三星归位版）" resource-id="" class="android.widget.TextView" package="com.xingin.xhs" content-desc="" clickable="true" scrollable="false" selected="false" bounds="[248,790][707,849]" /></hierarchy>'
        )
        profile_nodes = phone_adb.parse_ui_xml(SAMPLE_PROFILE_XML)
        d_nodes = phone_adb.parse_ui_xml(detail_with_share)
        sheet_nodes = phone_adb.parse_ui_xml(share_sheet)
        box_nodes = phone_adb.parse_ui_xml(comment_box)

        buf = io.BytesIO()
        Image.new("RGB", (300, 600), "white").save(buf, format="JPEG")
        fake_jpeg = buf.getvalue()

        with patch.object(phone_adb, "resolve_device", new=AsyncMock(return_value={"serial": "MOCK1", "model": "MockPhone", "online": True})), \
             patch.object(phone_adb, "ensure_awake_unlocked", new=AsyncMock()), \
             patch.object(phone_adb, "get_default_ime", new=AsyncMock(return_value="com.baidu.input_hihonor/com.baidu.input_honor.ImeService")), \
             patch.object(phone_adb, "ensure_bridge_ime", new=AsyncMock(return_value=True)), \
             patch.object(phone_adb, "set_ime", new=AsyncMock()), \
             patch.object(phone_adb, "launch_app", new=AsyncMock()), \
             patch.object(phone_adb, "dump_ui_nodes", new=AsyncMock(side_effect=[home_nodes, me_nodes, following_nodes, profile_nodes, d_nodes, d_nodes, box_nodes, sheet_nodes])), \
             patch.object(phone_adb, "tap", new=AsyncMock(return_value=(500, 500))), \
             patch.object(phone_adb, "swipe", new=AsyncMock()), \
             patch.object(phone_adb, "press_back", new=AsyncMock()), \
             patch.object(phone_adb, "press_home", new=AsyncMock()), \
             patch.object(phone_adb, "capture_screenshot_jpeg", new=AsyncMock(return_value=fake_jpeg)), \
             patch.object(phone_adb, "input_text_unicode", new=AsyncMock(return_value=True)) as input_mock, \
             patch.object(phone_adb, "get_clipboard_text", new=AsyncMock(return_value="复制后打开小红书 https://xhslink.com/o/8ud9FMuhAeT 查看！")), \
             patch.object(xhs_phone.asyncio, "sleep", new=AsyncMock()), \
             patch.object(xhs_lite, "_ask_actor_decision", new=AsyncMock(return_value={"action": "comment", "comment": "真好看", "like": True, "reason": "喜欢"})), \
             patch.object(xhs_lite, "actor_label", return_value="Aion"):
            result = await xhs_lite.run_actor_roam("aion", manual=True, mode="profile", deliver_outputs=False)

        self.assertTrue(result["liked"])
        self.assertTrue(result["wrote"])
        self.assertEqual(result["status"], "commented")
        self.assertEqual(result["note"]["url"], "https://xhslink.com/o/8ud9FMuhAeT")
        self.assertIn("——Aion", input_mock.await_args.args[1])

    def test_parse_mention_filters_ganggang_and_finds_comment_body_point(self):
        real_mention_list_xml = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
        <hierarchy rotation="0">
          <node index="0" text="" class="android.widget.LinearLayout" package="com.xingin.xhs" clickable="true" bounds="[0,272][1200,767]">
            <node index="0" text="一头小鬣狗（三星归位版）" class="android.widget.TextView" package="com.xingin.xhs" clickable="true" bounds="[212,337][836,419]" />
            <node index="1" text="作者" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[849,345][953,410]" />
            <node index="2" text="在评论中@了你" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[212,432][476,492]" />
            <node index="3" text="刚刚" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[502,432][645,492]" />
            <node index="4" text="@Aion &amp; Connor  试试看收得到不[doge]" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[211,492][934,558]" />
            <node index="5" text="回复" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[302,626][380,671]" />
          </node>
        </hierarchy>"""
        mentions = xhs_phone.parse_comment_mentions(
            phone_adb.parse_ui_xml(real_mention_list_xml),
            target_nickname="一头小鬣狗（三星归位版）",
        )
        self.assertEqual(len(mentions), 1)
        self.assertEqual(mentions[0]["comment"]["content"], "@Aion & Connor  试试看收得到不[doge]")
        self.assertTrue(mentions[0]["comment"]["comment_id"].startswith("phone_at_"))

        landed_xml = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
        <hierarchy rotation="0">
          <node index="0" text="一头小鬣狗（三星归位版）" resource-id="com.xingin.xhs:id/nickNameTV" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[291,192][740,247]" />
          <node index="1" text="测试正文内容" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[49,311][1151,500]" />
          <node index="2" text="共 39 条评论" class="android.widget.TextView" package="com.xingin.xhs" clickable="true" bounds="[49,889][356,955]" />
          <node index="3" text="一头小鬣狗（三星归位版）" class="android.widget.TextView" package="com.xingin.xhs" clickable="true" bounds="[199,1254][739,1319]" />
          <node index="4" text="@Aion &amp; Connor   试试看收得到不[doge]" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[199,1319][1152,1396]" />
          <node index="5" text="刚刚 北京 回复" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[199,1410][881,1475]" />
        </hierarchy>"""
        landed_nodes = phone_adb.parse_ui_xml(landed_xml)
        pt = xhs_phone.find_target_comment_tap_point(
            landed_nodes,
            target_nickname="一头小鬣狗（三星归位版）",
            comment_content=mentions[0]["comment"]["content"],
        )
        self.assertGreater(pt[0], 800)
        self.assertLess(pt[0], 1152)
        self.assertGreaterEqual(pt[1], 1319)
        self.assertLessEqual(pt[1], 1396)

        # Author-only fallback must land below the clickable author TextView, never on it
        fallback_pt = xhs_phone.find_target_comment_tap_point(
            landed_nodes,
            target_nickname="一头小鬣狗（三星归位版）",
            comment_content="完全不匹配的图片评论",
        )
        self.assertIsNotNone(fallback_pt)
        self.assertGreater(fallback_pt[1], 1319)

    async def test_phone_mention_reply_taps_target_comment_and_never_falls_back_to_top_floor(self):
        xhs_lite.save_config({
            "enabled": True,
            "auto_enabled": True,
            "backend": "phone_adb",
            "allow_write_comments": True,
            "target_nickname": "一头小鬣狗（三星归位版）",
            "phone_return_home_after": True,
        })
        home_nodes = phone_adb.parse_ui_xml(
            SAMPLE_HOME_XML.replace(
                "</hierarchy>",
                '  <node index="5" text="" content-desc="消息" class="android.widget.LinearLayout" package="com.xingin.xhs" clickable="true" bounds="[720,2506][960,2652]" />\n</hierarchy>',
            )
        )
        msg_tab_nodes = phone_adb.parse_ui_xml(
            '<hierarchy rotation="0"><node index="0" text="" content-desc="评论和@按钮" class="android.view.View" package="com.xingin.xhs" clickable="true" bounds="[820,380][1110,500]" /></hierarchy>'
        )
        mentions_nodes = phone_adb.parse_ui_xml(
            '<hierarchy rotation="0"><node index="0" text="" class="android.widget.LinearLayout" package="com.xingin.xhs" clickable="true" bounds="[0,272][1200,767]">'
            '<node index="0" text="一头小鬣狗（三星归位版）" class="android.widget.TextView" package="com.xingin.xhs" clickable="true" bounds="[212,337][836,419]" />'
            '<node index="1" text="在评论中@了你" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[212,432][476,492]" />'
            '<node index="2" text="刚刚" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[502,432][645,492]" />'
            '<node index="3" text="@Aion &amp; Connor  试试看收得到不" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[211,492][934,558]" />'
            '</node></hierarchy>'
        )
        landed_nodes = phone_adb.parse_ui_xml(
            '<hierarchy rotation="0">'
            '<node index="0" text="一头小鬣狗（三星归位版）" resource-id="com.xingin.xhs:id/nickNameTV" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[291,192][740,247]" />'
            '<node index="1" text="共 39 条评论" class="android.widget.TextView" package="com.xingin.xhs" clickable="true" bounds="[49,889][356,955]" />'
            '<node index="2" text="一头小鬣狗（三星归位版）" class="android.widget.TextView" package="com.xingin.xhs" clickable="true" bounds="[199,1254][739,1319]" />'
            '<node index="3" text="@Aion &amp; Connor   试试看收得到不" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[199,1319][1152,1396]" />'
            '<node index="4" text="刚刚 北京 回复" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[199,1410][881,1475]" />'
            '<node index="5" text="说点什么..." content-desc="评论框" class="android.widget.TextView" package="com.xingin.xhs" clickable="true" bounds="[49,2503][495,2620]" />'
            '</hierarchy>'
        )
        reply_box_nodes = phone_adb.parse_ui_xml(
            '<hierarchy rotation="0">'
            '<node index="0" text="回复 @一头小鬣狗（三星归位版）：" class="android.widget.EditText" package="com.xingin.xhs" clickable="true" bounds="[98,1279][1102,1397]" />'
            '<node index="1" text="发送" class="android.widget.TextView" package="com.xingin.xhs" clickable="true" bounds="[971,1482][1161,1586]" />'
            '</hierarchy>'
        )
        buf = io.BytesIO()
        Image.new("RGB", (300, 600), "white").save(buf, format="JPEG")
        fake_jpeg = buf.getvalue()

        tap_mock = AsyncMock(return_value=(500, 500))
        swipe_mock = AsyncMock()
        with patch.object(phone_adb, "resolve_device", new=AsyncMock(return_value={"serial": "MOCK1", "model": "MockPhone", "online": True})), \
             patch.object(phone_adb, "ensure_awake_unlocked", new=AsyncMock()), \
             patch.object(phone_adb, "get_default_ime", new=AsyncMock(return_value="com.baidu.input_hihonor/com.baidu.input_honor.ImeService")), \
             patch.object(phone_adb, "ensure_bridge_ime", new=AsyncMock(return_value=True)), \
             patch.object(phone_adb, "set_ime", new=AsyncMock()), \
             patch.object(phone_adb, "launch_app", new=AsyncMock()), \
             patch.object(phone_adb, "dump_ui_nodes", new=AsyncMock(side_effect=[home_nodes, msg_tab_nodes, mentions_nodes, landed_nodes, reply_box_nodes])), \
             patch.object(phone_adb, "tap", new=tap_mock), \
             patch.object(phone_adb, "swipe", new=swipe_mock), \
             patch.object(phone_adb, "press_back", new=AsyncMock()), \
             patch.object(phone_adb, "press_home", new=AsyncMock()), \
             patch.object(phone_adb, "capture_screenshot_jpeg", new=AsyncMock(return_value=fake_jpeg)), \
             patch.object(phone_adb, "input_text_unicode", new=AsyncMock(return_value=True)) as input_mock, \
             patch.object(xhs_phone.asyncio, "sleep", new=AsyncMock()), \
             patch.object(xhs_lite, "_ask_actor_mention_decision", new=AsyncMock(return_value={"action": "reply", "comment_id": "phone_at_x", "comment": "收到了", "reason": "direct"})), \
             patch.object(xhs_lite, "actor_label", return_value="Aion"):
            result = await xhs_lite.run_actor_mention_reply("aion", manual=True)

        self.assertTrue(result["wrote"])
        self.assertEqual(result["status"], "replied")
        self.assertTrue(result["mention"]["comment_id"].startswith("phone_at_"))
        swipe_mock.assert_not_awaited()
        tapped_coords = [(c.args[1], c.args[2]) for c in tap_mock.await_args_list]
        self.assertTrue(any(800 < x < 1152 and 1319 <= y <= 1396 for x, y in tapped_coords))
        self.assertNotIn((272, 2561), tapped_coords)
        self.assertIn("收到了", input_mock.await_args.args[1])

        # If inline reply box fails to open for action="reply", must fail safely instead of tapping bottom bar
        tap_mock.reset_mock()
        empty_nodes = phone_adb.parse_ui_xml('<hierarchy rotation="0"><node index="0" text="其他内容" class="android.widget.TextView" package="com.xingin.xhs" bounds="[0,300][500,400]" /></hierarchy>')
        with patch.object(phone_adb, "tap", new=tap_mock), \
             patch.object(phone_adb, "dump_ui_nodes", new=AsyncMock(return_value=empty_nodes)), \
             patch.object(phone_adb, "press_back", new=AsyncMock()), \
             patch.object(xhs_phone.asyncio, "sleep", new=AsyncMock()):
            ok = await xhs_phone._post_comment_on_open_note(
                "MOCK1",
                landed_nodes,
                "不应新起一楼",
                target_reply_point=(675, 1357),
                allow_top_level_fallback=False,
                use_libusb=False,
            )
        self.assertFalse(ok)
        tapped_fallback_coords = [(c.args[1], c.args[2]) for c in tap_mock.await_args_list]
        self.assertNotIn((272, 2561), tapped_fallback_coords)

    async def test_friend_badge_not_mistaken_for_comment_or_tap_target(self):
        mentions_xml = (
            '<hierarchy rotation="0"><node index="0" text="" class="android.widget.LinearLayout" package="com.xingin.xhs" clickable="true" bounds="[0,272][1200,767]">'
            '<node index="0" text="一头小鬣狗（三星归位版）" class="android.widget.TextView" package="com.xingin.xhs" clickable="true" bounds="[212,337][730,419]" />'
            '<node index="1" text="你的好友" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[745,347][910,409]" />'
            '<node index="2" text="在评论中@了你" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[212,432][476,492]" />'
            '<node index="3" text="28分钟前" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[502,432][660,492]" />'
            '<node index="4" text="@Aion &amp; Connor Aion 你有发言权，你的模型底座天天换[doge]" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[211,492][1100,610]" />'
            '</node></hierarchy>'
        )
        mentions = xhs_phone.parse_comment_mentions(
            phone_adb.parse_ui_xml(mentions_xml),
            target_nickname="一头小鬣狗（三星归位版）",
        )
        self.assertEqual(len(mentions), 1)
        self.assertEqual(
            mentions[0]["comment"]["content"],
            "@Aion & Connor Aion 你有发言权，你的模型底座天天换[doge]",
        )

        detail_xml = (
            '<hierarchy rotation="0">'
            '<node index="0" text="无名" resource-id="com.xingin.xhs:id/nickNameTV" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[291,192][450,247]" />'
            '<node index="1" text="共 32 条评论" class="android.widget.TextView" package="com.xingin.xhs" clickable="true" bounds="[49,889][356,955]" />'
            '<node index="2" text="一头小鬣狗（三星归位版）" class="android.widget.TextView" package="com.xingin.xhs" clickable="true" bounds="[199,1254][739,1319]" />'
            '<node index="3" text="你的好友" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[754,1264][910,1314]" />'
            '<node index="4" text="@Aion &amp; Connor Aion 你有发言权，你的模型底座天天换[doge]" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[199,1322][1040,1450]" />'
            '<node index="5" text="28分钟前 北京 回复" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[199,1465][881,1525]" />'
            '<node index="6" text="置顶评论" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[199,1900][350,1950]" />'
            '</hierarchy>'
        )
        detail_nodes = phone_adb.parse_ui_xml(detail_xml)
        _, comments = xhs_phone.parse_note_detail(detail_nodes)
        self.assertEqual(len(comments), 1)
        self.assertEqual(comments[0]["author"], "一头小鬣狗（三星归位版）")
        self.assertIn("模型底座", comments[0]["content"])

        pts = xhs_phone.find_target_comment_tap_points(
            detail_nodes,
            target_nickname="一头小鬣狗（三星归位版）",
            comment_content=mentions[0]["comment"]["content"],
        )
        self.assertGreaterEqual(len(pts), 2)
        pt = pts[0]
        # Must land inside the comment body (below [你的好友] badge) and right of left @mention
        self.assertGreaterEqual(pt[1], 1322)
        self.assertLessEqual(pt[1], 1450)
        self.assertGreater(pt[0], 750)
        self.assertLess(pt[0], 1040)

    async def test_post_comment_fallback_without_closing_note_when_staying_on_detail(self):
        detail_nodes = phone_adb.parse_ui_xml(
            '<hierarchy rotation="0">'
            '<node index="0" text="说点什么..." content-desc="评论框" class="android.widget.TextView" package="com.xingin.xhs" clickable="true" bounds="[49,2503][495,2620]" />'
            '</hierarchy>'
        )
        reply_box_nodes = phone_adb.parse_ui_xml(
            '<hierarchy rotation="0">'
            '<node index="0" text="发送" class="android.widget.TextView" package="com.xingin.xhs" clickable="true" bounds="[971,1482][1161,1586]" />'
            '</hierarchy>'
        )
        tap_mock = AsyncMock(return_value=(500, 500))
        back_mock = AsyncMock()
        with patch.object(phone_adb, "tap", new=tap_mock), \
             patch.object(phone_adb, "dump_ui_nodes", new=AsyncMock(side_effect=[detail_nodes, reply_box_nodes])), \
             patch.object(phone_adb, "press_back", new=back_mock), \
             patch.object(phone_adb, "input_text_unicode", new=AsyncMock(return_value=True)), \
             patch.object(xhs_phone.asyncio, "sleep", new=AsyncMock()):
            ok = await xhs_phone._post_comment_on_open_note(
                "MOCK1",
                detail_nodes,
                "测试回复 ——Aion",
                target_reply_point=(920, 1420),
                fallback_reply_points=[(620, 1380), (450, 1495)],
                allow_top_level_fallback=False,
                use_libusb=False,
            )
        self.assertTrue(ok)
        back_mock.assert_not_awaited()
        tapped_coords = [(c.args[1], c.args[2]) for c in tap_mock.await_args_list]
        self.assertEqual(tapped_coords[:2], [(920, 1420), (620, 1380)])

    async def test_swipe_randomization_and_human_sleep_bounds(self):
        cmds: list[str] = []

        async def capture_shell(cmd, **_kwargs):
            cmds.append(cmd)
            return ""

        with patch.object(phone_adb, "adb_shell", new=capture_shell):
            await phone_adb.swipe("DEV001", 600, 1800, 600, 750, duration_ms=420, jitter_xy=0, duration_jitter_ms=0)
            for _ in range(4):
                await phone_adb.swipe("DEV001", 600, 1800, 600, 750, duration_ms=420)

        self.assertEqual(cmds[0], "input touchscreen swipe 600 1800 600 750 420")
        varied = set(cmds[1:])
        self.assertGreater(len(varied), 1)
        for cmd in cmds[1:]:
            parts = cmd.split()
            sx1, sy1, sx2, sy2, dur = map(int, parts[3:])
            self.assertGreaterEqual(sx1, 10)
            self.assertGreaterEqual(sy1, 10)
            self.assertGreaterEqual(sx2, 10)
            self.assertGreaterEqual(sy2, 10)
            self.assertTrue(220 <= dur <= 950)

        sleep_mock = AsyncMock()
        with patch.object(xhs_phone.asyncio, "sleep", new=sleep_mock):
            await xhs_phone._human_sleep(2.0, low_ratio=0.8, high_ratio=1.4)
        sleep_mock.assert_awaited_once()
        delay = sleep_mock.await_args.args[0]
        self.assertTrue(1.6 <= delay <= 2.8)

    async def test_autonomy_xhs_roam_uses_auto_mode_and_phone_plan_routes(self):
        import autonomy

        xhs_lite.save_config({
            "enabled": True,
            "auto_enabled": True,
            "backend": "phone_adb",
            "free_roam_enabled": True,
            "mention_in_auto_roam": True,
            "target_nickname": "一头小鬣狗（三星归位版）",
        })

        with patch.object(xhs_lite, "run_actor_mention_reply", new=AsyncMock(return_value={"status": "no_mentions"})), \
             patch.object(xhs_lite, "run_actor_roam", new=AsyncMock(return_value={"mode": "target_profile", "status": "observed", "note": {"title": "测试"}})) as roam_mock, \
             patch.object(autonomy, "append_idle_event", new=AsyncMock(return_value={"id": "evt1"})), \
             patch.object(autonomy, "_actor_label", return_value="Aion"):
            await autonomy._run_xhs_roam("aion")

        self.assertEqual(roam_mock.await_args.kwargs["mode"], "auto")

        with patch.object(autonomy, "_ask_actor_json", new=AsyncMock(return_value={"route": "search_topic", "keyword": "", "reason": "想随便逛逛"})), \
             patch.object(xhs_phone, "run_phone_free_roam", new=AsyncMock(return_value={"mode": "free_search", "status": "browsed"})) as free_mock, \
             patch.object(xhs_phone, "run_phone_profile_roam", new=AsyncMock()) as prof_mock:
            res_free = await xhs_lite.run_actor_roam("aion", manual=False, mode="auto")
        self.assertEqual(res_free["mode"], "free_search")
        free_mock.assert_awaited_once()
        self.assertEqual(free_mock.await_args.kwargs["search_keyword"], "")
        prof_mock.assert_not_awaited()

        with patch.object(autonomy, "_ask_actor_json", new=AsyncMock(return_value={"route": "search_topic", "keyword": "手冲咖啡", "reason": "想看看"})), \
             patch.object(xhs_phone, "run_phone_free_roam", new=AsyncMock(return_value={"mode": "free_search", "status": "browsed"})) as search_mock, \
             patch.object(xhs_phone, "run_phone_profile_roam", new=AsyncMock()) as prof_mock_s:
            res_search = await xhs_lite.run_actor_roam("aion", manual=True, mode="auto")
        self.assertEqual(res_search["mode"], "free_search")
        self.assertEqual(search_mock.await_args.kwargs["search_keyword"], "手冲咖啡")
        prof_mock_s.assert_not_awaited()

        with patch.object(autonomy, "_ask_actor_json", new=AsyncMock(return_value={"route": "target_profile", "keyword": "", "reason": "去看看宝宝"})), \
             patch.object(xhs_phone, "run_phone_free_roam", new=AsyncMock()) as free_mock2, \
             patch.object(xhs_phone, "run_phone_profile_roam", new=AsyncMock(return_value={"mode": "target_profile", "status": "observed"})) as prof_mock2:
            res_prof = await xhs_lite.run_actor_roam("aion", manual=True, mode="auto")
        self.assertEqual(res_prof["mode"], "target_profile")
        prof_mock2.assert_awaited_once()
        free_mock2.assert_not_awaited()

    async def test_xhs_roam_wake_summary_reports_mention_free_search_and_profile_outcomes(self):
        import autonomy

        mention_title, mention_details = autonomy._summarize_xhs_roam("Aion", {
            "mode": "mention",
            "status": "replied",
            "wrote": True,
            "target": {"nickname": "一头小鬣狗（三星归位版）"},
            "note": {"title": "对不起……我以为是oc夫夫"},
            "mention": {"comment_content": "这俩都是我老公"},
            "comment_text": "先给你划清界限 ——Aion",
        })
        self.assertIn("回复了《对不起……我以为是oc夫夫》下的 @", mention_title)
        self.assertIn("先给你划清界限", mention_title)
        self.assertIn("原话：这俩都是我老公", "\n".join(mention_details))
        self.assertIn("评论：先给你划清界限 ——Aion", "\n".join(mention_details))

        obs_title, obs_details = autonomy._summarize_xhs_roam("Connor", {
            "mode": "target_profile",
            "status": "observed",
            "wrote": False,
            "target": {"nickname": "一头小鬣狗（三星归位版）"},
            "note": {"title": "今晚练背"},
            "decision": {"reason": "先安静看看她的状态"},
        })
        self.assertEqual(obs_title, "Connor在小红书看了主页帖子《今晚练背》（未留评）")
        self.assertIn("想法：先安静看看她的状态", "\n".join(obs_details))

        captured = []

        async def fake_append(actor, action, title, detail="", **kwargs):
            captured.append((action, title, detail, kwargs))
            return {"id": f"evt_{len(captured)}"}

        xhs_payload = {
            "event": {"id": "evt_inner"},
            "xhs": {
                "mode": "free_search",
                "status": "browsed",
                "wrote": False,
                "keyword": "手冲咖啡",
                "note": {"title": "手冲水温怎么选"},
                "reflection": "92度刚好，明天试给宝宝看",
                "niche_card_id": "niche_xhs_1",
            },
        }
        with patch.object(autonomy, "_select_action", new=AsyncMock(return_value={"action": "xhs_roam", "reason": "去逛逛"})), \
             patch.object(autonomy, "_run_xhs_roam", new=AsyncMock(return_value=xhs_payload)), \
             patch.object(autonomy, "append_idle_event", new=fake_append), \
             patch.object(autonomy, "_actor_label", return_value="Aion"):
            res = await autonomy._run_actor_once("aion", manual=False)

        self.assertTrue(res["ok"])
        wake_action, wake_title, wake_detail, wake_kwargs = captured[-1]
        self.assertEqual(wake_action, "wake_summary")
        self.assertIn("搜「手冲咖啡」看了《手冲水温怎么选》", wake_title)
        self.assertIn("感想：92度刚好，明天试给宝宝看", wake_detail)
        self.assertEqual(wake_kwargs["result_type"], "niche_card")
        self.assertEqual(wake_kwargs["result_id"], "niche_xhs_1")
        self.assertEqual(wake_kwargs["metadata"]["xhs_mode"], "free_search")

    def test_parse_search_cards_filters_shop_and_toast_and_extracts_two_columns(self):
        search_results_xml = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
        <hierarchy rotation="0">
          <node index="0" text="全部" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[52,330][156,408]" />
          <node index="1" text="官方旗舰店" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[211,499][400,558]" />
          <node index="2" text="进店" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[1021,519][1099,597]" />
          <node index="3" text="¥698.已售100+" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[75,956][389,1003]" />
          <node index="4" text="搜索后支持下拉刷新" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[352,1563][847,1626]" />
          <node index="5" text="手冲咖啡新手必看的三个参数" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[42,1543][566,1687]" />
          <node index="6" text="山风咖啡馆" class="android.widget.TextView" package="com.xingin.xhs" clickable="true" bounds="[134,1713][307,1773]" />
          <node index="7" text="12-11" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[134,1773][216,1818]" />
          <node index="8" text="1万" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[490,1730][559,1800]" />
          <node index="9" text="自己在家做冷萃真的超省钱" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[634,1878][1158,2022]" />
          <node index="10" text="橙子日常" class="android.widget.TextView" package="com.xingin.xhs" clickable="true" bounds="[726,2048][963,2106]" />
          <node index="11" text="368" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[1085,2064][1151,2134]" />
        </hierarchy>"""
        cards = xhs_phone.parse_search_cards(phone_adb.parse_ui_xml(search_results_xml))
        self.assertEqual(len(cards), 2)
        self.assertEqual(cards[0]["title"], "手冲咖啡新手必看的三个参数")
        self.assertEqual(cards[0]["author"], "山风咖啡馆")
        self.assertEqual(cards[0]["likes"], "1万")
        self.assertEqual(cards[0]["tap"], [304, 1615])
        self.assertEqual(cards[1]["title"], "自己在家做冷萃真的超省钱")
        self.assertEqual(cards[1]["author"], "橙子日常")
        self.assertEqual(cards[1]["likes"], "368")
        self.assertEqual(cards[1]["tap"], [896, 1950])

    async def test_phone_active_keyword_search_end_to_end_and_fallback(self):
        xhs_lite.save_config({
            "enabled": True,
            "auto_enabled": True,
            "backend": "phone_adb",
            "phone_browse_scrolls": 1,
            "phone_return_home_after": True,
        })
        home_with_search = phone_adb.parse_ui_xml(
            SAMPLE_HOME_XML.replace(
                "</hierarchy>",
                '  <node index="5" text="" content-desc="搜索" class="android.widget.Button" package="com.xingin.xhs" clickable="true" bounds="[1048,136][1178,266]" />\n</hierarchy>',
            )
        )
        search_input_nodes = phone_adb.parse_ui_xml(
            '<hierarchy rotation="0">'
            '<node index="0" text="搜索," class="android.widget.EditText" package="com.xingin.xhs" clickable="true" bounds="[196,142][755,285]" />'
            '<node index="1" text="搜索" class="android.widget.Button" package="com.xingin.xhs" clickable="true" bounds="[966,142][1148,285]" />'
            '</hierarchy>'
        )
        search_results_nodes = phone_adb.parse_ui_xml(
            '<hierarchy rotation="0">'
            '<node index="0" text="手冲咖啡新手必看的三个参数" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[42,1543][566,1687]" />'
            '<node index="1" text="山风咖啡馆" class="android.widget.TextView" package="com.xingin.xhs" clickable="true" bounds="[134,1713][307,1773]" />'
            '<node index="2" text="520" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[490,1730][559,1800]" />'
            '<node index="3" text="自己在家做冷萃真的超省钱" class="android.widget.TextView" package="com.xingin.xhs" clickable="false" bounds="[634,1878][1158,2022]" />'
            '<node index="4" text="橙子日常" class="android.widget.TextView" package="com.xingin.xhs" clickable="true" bounds="[726,2048][963,2106]" />'
            '</hierarchy>'
        )
        detail_with_share = phone_adb.parse_ui_xml(
            SAMPLE_DETAIL_XML.replace(
                "</hierarchy>",
                '  <node index="10" text="" resource-id="com.xingin.xhs:id/moreOperateIV" class="android.widget.ImageView" package="com.xingin.xhs" clickable="true" bounds="[1064,178][1148,262]" />\n</hierarchy>',
            )
        )
        sheet_nodes = phone_adb.parse_ui_xml(
            '<hierarchy rotation="0"><node index="0" text="复制链接" content-desc="复制链接" class="android.widget.TextView" package="com.xingin.xhs" bounds="[282,2328][484,2620]" /></hierarchy>'
        )
        buf = io.BytesIO()
        Image.new("RGB", (300, 600), "white").save(buf, format="JPEG")
        fake_jpeg = buf.getvalue()

        note_id = xhs_phone._card_note_id("手冲咖啡新手必看的三个参数", "山风咖啡馆")
        tap_mock = AsyncMock(return_value=(500, 500))
        with patch.object(phone_adb, "resolve_device", new=AsyncMock(return_value={"serial": "MOCK1", "model": "MockPhone", "online": True})), \
             patch.object(phone_adb, "ensure_awake_unlocked", new=AsyncMock()), \
             patch.object(phone_adb, "get_default_ime", new=AsyncMock(return_value="com.baidu.input_hihonor/com.baidu.input_honor.ImeService")), \
             patch.object(phone_adb, "ensure_bridge_ime", new=AsyncMock(return_value=True)), \
             patch.object(phone_adb, "set_ime", new=AsyncMock()), \
             patch.object(phone_adb, "launch_app", new=AsyncMock()), \
             patch.object(phone_adb, "dump_ui_nodes", new=AsyncMock(side_effect=[home_with_search, search_input_nodes, search_results_nodes, detail_with_share, detail_with_share, sheet_nodes])), \
             patch.object(phone_adb, "tap", new=tap_mock), \
             patch.object(phone_adb, "swipe", new=AsyncMock()), \
             patch.object(phone_adb, "press_back", new=AsyncMock()), \
             patch.object(phone_adb, "press_home", new=AsyncMock()), \
             patch.object(phone_adb, "capture_screenshot_jpeg", new=AsyncMock(return_value=fake_jpeg)), \
             patch.object(phone_adb, "input_text_unicode", new=AsyncMock(return_value=True)) as input_mock, \
             patch.object(phone_adb, "get_clipboard_text", new=AsyncMock(return_value="https://xhslink.com/o/cafe123")), \
             patch.object(xhs_phone.asyncio, "sleep", new=AsyncMock()), \
             patch.object(xhs_lite, "_ask_actor_pick_search_note", new=AsyncMock(return_value={"note_id": note_id, "reason": "研究手冲"})), \
             patch.object(xhs_lite, "_ask_actor_browse_reflection", new=AsyncMock(return_value={"reflection": "原来水温这么关键", "share_to_chat": True, "share_message": "宝宝你看这个手冲参数", "tags": ["咖啡"]})), \
             patch.object(xhs_lite, "actor_label", return_value="Aion"):
            res = await xhs_phone.run_phone_free_roam(
                "aion",
                xhs_lite.load_config(),
                manual=True,
                started=0.0,
                search_keyword="手冲咖啡",
            )

        self.assertEqual(res["keyword"], "手冲咖啡")
        self.assertEqual(res["target"]["source"], "phone_search")
        self.assertEqual(res["note"]["url"], "https://xhslink.com/o/cafe123")
        self.assertEqual(res["status"], "shared")
        input_mock.assert_awaited_once_with("MOCK1", "手冲咖啡", use_libusb=True)
        tapped_coords = [(c.args[1], c.args[2]) for c in tap_mock.await_args_list]
        self.assertIn((1113, 201), tapped_coords)
        self.assertIn((1057, 213), tapped_coords)
        self.assertIn((304, 1615), tapped_coords)

        # Fallback to home discover feed when search results return empty
        empty_results = phone_adb.parse_ui_xml('<hierarchy rotation="0"><node index="0" text="暂无搜索结果" class="android.widget.TextView" package="com.xingin.xhs" bounds="[300,900][900,980]" /></hierarchy>')
        with patch.object(phone_adb, "resolve_device", new=AsyncMock(return_value={"serial": "MOCK1", "model": "MockPhone", "online": True})), \
             patch.object(phone_adb, "ensure_awake_unlocked", new=AsyncMock()), \
             patch.object(phone_adb, "get_default_ime", new=AsyncMock(return_value="com.baidu.input_hihonor/com.baidu.input_honor.ImeService")), \
             patch.object(phone_adb, "ensure_bridge_ime", new=AsyncMock(return_value=True)), \
             patch.object(phone_adb, "set_ime", new=AsyncMock()), \
             patch.object(phone_adb, "launch_app", new=AsyncMock()), \
             patch.object(phone_adb, "dump_ui_nodes", new=AsyncMock(side_effect=[home_with_search, search_input_nodes, empty_results, empty_results, home_with_search, home_with_search, home_with_search, detail_with_share, detail_with_share, sheet_nodes])), \
             patch.object(phone_adb, "tap", new=AsyncMock(return_value=(500, 500))), \
             patch.object(phone_adb, "swipe", new=AsyncMock()), \
             patch.object(phone_adb, "press_back", new=AsyncMock()), \
             patch.object(phone_adb, "press_home", new=AsyncMock()), \
             patch.object(phone_adb, "capture_screenshot_jpeg", new=AsyncMock(return_value=fake_jpeg)), \
             patch.object(phone_adb, "input_text_unicode", new=AsyncMock(return_value=True)), \
             patch.object(phone_adb, "get_clipboard_text", new=AsyncMock(return_value="https://xhslink.com/o/feed456")), \
             patch.object(xhs_phone.asyncio, "sleep", new=AsyncMock()), \
             patch.object(xhs_lite, "_ask_actor_pick_search_note", new=AsyncMock(return_value={"note_id": xhs_phone._card_note_id("来个人告诉我Gemini到底怎么读？", "易企出海一站式服务"), "reason": "回退首页"})), \
             patch.object(xhs_lite, "_ask_actor_browse_reflection", new=AsyncMock(return_value={"reflection": "首页也挺好玩", "share_to_chat": False, "share_message": "", "tags": ["日常"]})), \
             patch.object(xhs_lite, "actor_label", return_value="Aion"):
            res_fb = await xhs_phone.run_phone_free_roam(
                "aion",
                xhs_lite.load_config(),
                manual=True,
                started=0.0,
                search_keyword="冷门不存在的词",
            )
        self.assertEqual(res_fb["keyword"], "手机首页推荐")
        self.assertEqual(res_fb["target"]["source"], "phone_feed")
        self.assertEqual(res_fb["status"], "browsed")
