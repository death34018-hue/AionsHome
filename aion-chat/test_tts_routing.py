import asyncio
import json
import unittest
from unittest.mock import AsyncMock

from ws import ConnectionManager
from tts import TTSStreamer
from generation_control import Generation


class TTSRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.manager = ConnectionManager()
        self.phone = AsyncMock()
        self.desktop = AsyncMock()
        for client, client_id, active_at in (
            (self.phone, "phone", 20), (self.desktop, "desktop", 10)
        ):
            await self.manager.connect(client)
            self.manager.register_client_id(client, client_id)
            self.manager.set_tts_state(client, True, "voice", active_at=active_at)

    async def emit(self, kind, msg_id="message", seq=None):
        data = {"msg_id": msg_id}
        if seq is not None:
            data["seq"] = seq
        await self.manager.send_tts_event({"type": kind, "data": data})

    async def test_focus_change_keeps_chunks_and_done_on_same_device(self):
        # Synthesis may finish seq 1 before seq 0.
        await self.emit("tts_chunk", seq=1)
        self.manager.set_tts_state(self.desktop, True, "voice", active_at=30)
        await self.emit("tts_chunk", seq=0)
        await self.emit("tts_done")
        events = [json.loads(call.args[0]) for call in self.phone.send_text.call_args_list]
        self.assertEqual([e["type"] for e in events], ["tts_chunk", "tts_chunk", "tts_done"])
        self.assertTrue(all(e["data"]["target_client_id"] == "phone" for e in events))
        self.desktop.send_text.assert_not_awaited()
        await self.emit("tts_chunk", msg_id="next", seq=0)
        self.desktop.send_text.assert_awaited_once()

    async def test_disconnected_owner_falls_back_to_available_device(self):
        await self.emit("tts_chunk", seq=0)
        self.manager.disconnect(self.phone)
        await self.emit("tts_chunk", seq=1)
        await self.emit("tts_done")
        self.assertEqual(self.desktop.send_text.await_count, 2)

    async def test_waking_page_does_not_split_native_message_when_it_reports_tts_off(self):
        service = AsyncMock()
        await self.manager.connect(service)
        self.manager.register_client_id(service, "android-push:phone")
        self.manager.set_tts_state(service, True, "voice", active_at=30)
        await self.emit("tts_chunk", seq=0)
        # The returning page mirrors its own setting while native playback is draining.
        self.manager.set_tts_state(service, False, "", can_play=True, active_at=31)
        await self.emit("tts_chunk", seq=1)
        await self.emit("tts_done")
        await self.emit("tts_chunk", msg_id="next", seq=0)
        events = [json.loads(call.args[0]) for call in service.send_text.call_args_list]
        self.assertEqual([e["type"] for e in events], ["tts_chunk", "tts_chunk", "tts_done"])
        self.assertEqual(json.loads(self.phone.send_text.call_args.args[0])["data"]["msg_id"], "next")

    async def test_app_switch_between_speakers_keeps_the_whole_turn_on_one_queue(self):
        service = AsyncMock()
        await self.manager.connect(service)
        self.manager.register_client_id(service, "android-push:phone")
        self.manager.set_tts_state(service, True, "voice", can_play=False, active_at=10)

        async def reply_turn():
            await self.emit("tts_chunk", "speaker-one", 0)
            # All audio has been synthesized, but the phone is still playing it.
            await self.emit("tts_done", "speaker-one")
            self.manager.set_tts_state(service, True, "voice", active_at=30)
            await self.emit("tts_chunk", "speaker-two", 0)
            await self.emit("tts_done", "speaker-two")

        await Generation("chatroom", "room", "turn-one").start(reply_turn())
        events = [json.loads(call.args[0]) for call in self.phone.send_text.call_args_list]
        self.assertEqual([event["data"]["msg_id"] for event in events],
                         ["speaker-one", "speaker-one", "speaker-two", "speaker-two"])
        service.send_text.assert_not_awaited()

        # A later turn can select the now-active background service normally.
        await Generation("chatroom", "room", "turn-two").start(
            self.emit("tts_chunk", "later-message", 0))
        self.assertEqual(json.loads(service.send_text.call_args.args[0])["data"]["msg_id"],
                         "later-message")

    async def test_return_to_app_keeps_second_speaker_behind_background_speech(self):
        service = AsyncMock()
        await self.manager.connect(service)
        self.manager.register_client_id(service, "android-push:phone")
        self.manager.set_tts_state(service, True, "voice", active_at=30)

        async def reply_turn():
            await self.emit("tts_chunk", "speaker-one", 0)
            await self.emit("tts_done", "speaker-one")
            # Touching the page can make it newer than the draining service.
            self.manager.set_tts_state(self.phone, True, "voice", active_at=40)
            await self.emit("tts_chunk", "speaker-two", 0)
            await self.emit("tts_done", "speaker-two")

        await Generation("chatroom", "room", "return-turn").start(reply_turn())
        events = [json.loads(call.args[0]) for call in service.send_text.call_args_list]
        self.assertEqual([event["data"]["msg_id"] for event in events],
                         ["speaker-one", "speaker-one", "speaker-two", "speaker-two"])
        self.phone.send_text.assert_not_awaited()

    async def test_turn_owner_disconnect_allows_second_speaker_to_fall_back(self):
        async def reply_turn():
            await self.emit("tts_chunk", "speaker-one", 0)
            await self.emit("tts_done", "speaker-one")
            self.manager.disconnect(self.phone)
            await self.emit("tts_chunk", "speaker-two", 0)
            await self.emit("tts_done", "speaker-two")

        await Generation("chatroom", "room", "disconnect-turn").start(reply_turn())
        events = [json.loads(call.args[0]) for call in self.desktop.send_text.call_args_list]
        self.assertEqual([event["type"] for event in events], ["tts_chunk", "tts_done"])

    async def test_failed_owner_falls_back_to_available_device(self):
        await self.emit("tts_chunk", seq=0)
        self.phone.send_text.side_effect = RuntimeError("connection lost")
        await self.emit("tts_done")
        self.desktop.send_text.assert_awaited_once()

    async def test_sse_copy_uses_the_same_target_as_websocket(self):
        queue = asyncio.Queue()
        streamer = TTSStreamer("message", "voice", self.manager, sse_queue=queue)
        await streamer._notify({"type": "tts_chunk", "data": {"msg_id": "message", "seq": 0}})
        ws_event = json.loads(self.phone.send_text.call_args.args[0])
        self.assertEqual(await queue.get(), ws_event)
        self.assertEqual(ws_event["data"]["target_client_id"], "phone")

    async def test_proactive_speech_reaches_native_service_without_page_connections(self):
        self.manager.disconnect(self.phone)
        self.manager.disconnect(self.desktop)
        service = AsyncMock()
        await self.manager.connect(service)
        self.manager.register_client_id(service, "android-push:phone")
        self.manager.set_tts_state(service, True, "voice", can_play=True, active_at=30)
        for msg_id in ("msg_checkpoint_sa", "msg_sentinel_cr", "msg_monitor_sm"):
            streamer = TTSStreamer(msg_id, "voice", self.manager)
            await streamer._notify({"type": "tts_chunk", "data": {"msg_id": msg_id, "seq": 0}})
            await streamer._notify({"type": "tts_done", "data": {"msg_id": msg_id}})
        events = [json.loads(call.args[0]) for call in service.send_text.call_args_list]
        self.assertEqual(len(events), 6)
        self.assertTrue(all(event["data"]["target_client_id"] == "android-push:phone" for event in events))

    async def test_group_chat_background_handoff_keeps_order_and_remaps_seq(self):
        service = AsyncMock()
        await self.manager.connect(service)
        self.manager.register_client_id(service, "android-push:phone")
        self.manager.set_tts_state(service, True, "voice", can_play=False, active_at=10)

        async def reply_turn():
            for seq in range(4):
                await self.emit("tts_chunk", "aion-msg", seq)
            await self.emit("tts_done", "aion-msg")

            # WebView goes to background while playing seq=0; hands off seq=1..3 before service's Intent arrives.
            ok = await self.manager.handoff_tts_to_background(self.phone, [{
                "msg_id": "aion-msg",
                "base_seq": 1,
                "finished": True,
                "chunks": [
                    {"seq": 1, "url": "/api/tts/audio/aion-msg_s1", "text": "s1"},
                    {"seq": 2, "url": "/api/tts/audio/aion-msg_s2", "text": "s2"},
                    {"seq": 3, "url": "/api/tts/audio/aion-msg_s3", "text": "s3"},
                ],
            }])
            self.assertTrue(ok)
            self.manager.set_tts_state(self.phone, True, "voice", can_play=False, active_at=25)

            await self.emit("tts_chunk", "connor-msg", 0)
            await self.emit("tts_chunk", "connor-msg", 1)
            await self.emit("tts_done", "connor-msg")

        await Generation("chatroom", "room", "group-handoff").start(reply_turn())

        service_events = [json.loads(call.args[0]) for call in service.send_text.call_args_list]
        self.assertEqual(
            [(e["type"], e["data"]["msg_id"], e["data"].get("seq")) for e in service_events],
            [
                ("tts_chunk", "aion-msg", 0),
                ("tts_chunk", "aion-msg", 1),
                ("tts_chunk", "aion-msg", 2),
                ("tts_done", "aion-msg", None),
                ("tts_chunk", "connor-msg", 0),
                ("tts_chunk", "connor-msg", 1),
                ("tts_done", "connor-msg", None),
            ],
        )
        self.assertTrue(all(e["data"]["expressive"] for e in service_events if e["type"] == "tts_chunk" and e["data"]["msg_id"] == "aion-msg"))
        self.desktop.send_text.assert_not_awaited()

    async def test_midstream_handoff_remaps_subsequent_chunks_and_deduplicates(self):
        service = AsyncMock()
        await self.manager.connect(service)
        self.manager.register_client_id(service, "android-push:phone")
        self.manager.set_tts_state(service, True, "voice", can_play=False, active_at=10)

        async def reply_turn():
            await self.emit("tts_chunk", "aion-msg", 0)
            await self.emit("tts_chunk", "aion-msg", 1)
            ok = await self.manager.handoff_tts_to_background(self.phone, [{
                "msg_id": "aion-msg",
                "base_seq": 1,
                "finished": False,
                "chunks": [{"seq": 1, "url": "/api/tts/audio/aion-msg_s1", "text": "s1"}],
            }])
            self.assertTrue(ok)
            # Duplicate/already-played chunk forwarded late by WebView must be ignored.
            await self.manager.handoff_tts_to_background(self.phone, [{
                "msg_id": "aion-msg",
                "base_seq": 0,
                "finished": False,
                "chunks": [
                    {"seq": 0, "url": "/api/tts/audio/aion-msg_s0", "text": "s0"},
                    {"seq": 1, "url": "/api/tts/audio/aion-msg_s1", "text": "s1"},
                ],
            }])
            # Live chunk seq=2 & tts_done from TTSStreamer route to service and remap seq=2 -> 1.
            await self.emit("tts_chunk", "aion-msg", 2)
            await self.emit("tts_done", "aion-msg")

        await Generation("chatroom", "room", "midstream-handoff").start(reply_turn())

        service_events = [json.loads(call.args[0]) for call in service.send_text.call_args_list]
        self.assertEqual(
            [(e["type"], e["data"]["msg_id"], e["data"].get("seq")) for e in service_events],
            [
                ("tts_chunk", "aion-msg", 0),
                ("tts_chunk", "aion-msg", 1),
                ("tts_done", "aion-msg", None),
            ],
        )

    async def test_pending_handoff_flushes_when_push_service_registers(self):
        ok = await self.manager.handoff_tts_to_background(self.phone, [{
            "msg_id": "aion-msg",
            "base_seq": 1,
            "finished": True,
            "chunks": [{"seq": 1, "url": "/api/tts/audio/aion-msg_s1", "text": "s1"}],
        }])
        self.assertFalse(ok)

        service = AsyncMock()
        await self.manager.connect(service)
        self.manager.register_client_id(service, "android-push:phone")
        await self.manager.flush_pending_background_handoff(service)

        service_events = [json.loads(call.args[0]) for call in service.send_text.call_args_list]
        self.assertEqual(
            [(e["type"], e["data"]["msg_id"], e["data"].get("seq")) for e in service_events],
            [
                ("tts_chunk", "aion-msg", 0),
                ("tts_done", "aion-msg", None),
            ],
        )
