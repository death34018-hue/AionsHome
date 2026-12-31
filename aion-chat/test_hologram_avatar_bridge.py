from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import hologram_avatar_bridge as hab


def test_build_avatar_request_aion_and_connor_with_text():
    path_a, payload_a = hab.build_avatar_request(
        "start",
        speaker="assistant",
        speaker_name="Aion",
        text="我在听。",
        duration_ms=2345.6,
    )
    assert path_a == "/api/speak"
    assert payload_a["character"] == "aion"
    assert payload_a["fallbackSlot"] == 1
    assert payload_a["candidates"][0] == "Aion"
    assert payload_a["skipIfSame"] is True
    assert payload_a["useVoice"] is False
    assert payload_a["text"] == "我在听。"
    assert payload_a["subtitle"] == "我在听。"
    assert payload_a["durationMs"] == 2346
    assert "audioUrl" not in payload_a

    path_c, payload_c = hab.build_avatar_request(
        "start",
        speaker="connor",
        speaker_name="康纳",
        text="收到。",
        duration_ms=50,
    )
    assert path_c == "/api/speak"
    assert payload_c["character"] == "connor"
    assert payload_c["fallbackSlot"] == 2
    assert payload_c["candidates"][:2] == ["康纳", "Connor"]
    assert payload_c["durationMs"] == hab.MIN_DURATION_MS


def test_build_avatar_request_textless_and_stop():
    path_start, payload_start = hab.build_avatar_request("start", speaker="connor", text="   ")
    assert path_start == "/api/speak"
    assert payload_start["active"] is True
    assert payload_start["character"] == "connor"
    assert "text" not in payload_start

    path_stop, payload_stop = hab.build_avatar_request("stop")
    assert path_stop == "/api/stop"
    assert payload_stop == {"disperse": True, "clearSubtitle": True}


def test_bridge_offline_cooldown_and_recovery():
    async def run():
        now = 100.0
        calls: list[tuple[str, dict]] = []
        should_fail = True

        async def fake_sender(path: str, payload: dict) -> bool:
            calls.append((path, payload))
            if should_fail:
                raise ConnectionRefusedError("offline")
            return True

        bridge = hab.HologramAvatarBridge(
            base_url="http://127.0.0.1:5173",
            cooldown_seconds=3.0,
            clock=lambda: now,
            sender=fake_sender,
        )

        # First call attempts delivery and enters cooldown after failure.
        r1 = bridge.dispatch_async("start", speaker="aion", text="第一句")
        assert r1["forwarded"] is True
        await asyncio.gather(*list(bridge._tasks))
        assert len(calls) == 1
        assert bridge.status()["online"] is False

        # During cooldown, skips network call immediately.
        now = 101.0
        r2 = bridge.dispatch_async("start", speaker="aion", text="第二句")
        assert r2["forwarded"] is False
        assert r2["online"] is False
        assert len(calls) == 1

        # After cooldown expires and avatar starts, recovers automatically.
        now = 104.0
        should_fail = False
        r3 = bridge.dispatch_async("start", speaker="connor", text="恢复了")
        assert r3["forwarded"] is True
        await asyncio.gather(*list(bridge._tasks))
        assert len(calls) == 2
        assert bridge.status()["online"] is True

    asyncio.run(run())


def test_bridge_disabled_via_empty_or_off_url():
    for val in ("", "off", "0", "false"):
        bridge = hab.HologramAvatarBridge(base_url=val)
        assert bridge.enabled is False
        res = bridge.dispatch_async("start", speaker="aion", text="hello")
        assert res == {"ok": True, "forwarded": False, "online": False}


def test_fastapi_routes_status_and_tts(monkeypatch):
    app = FastAPI()
    app.include_router(hab.router)

    seen: list[tuple[str, dict]] = []

    async def fake_sender(path: str, payload: dict) -> bool:
        seen.append((path, payload))
        return True

    test_bridge = hab.HologramAvatarBridge(base_url="http://127.0.0.1:5173", sender=fake_sender)
    monkeypatch.setattr(hab, "bridge", test_bridge)

    with TestClient(app) as client:
        status_resp = client.get("/api/hologram-avatar/status")
        assert status_resp.status_code == 200
        assert status_resp.json()["enabled"] is True

        tts_resp = client.post(
            "/api/hologram-avatar/tts",
            json={
                "event": "start",
                "speaker": "connor",
                "speaker_name": "Connor",
                "text": "测试",
                "duration_ms": 1200,
            },
        )
        assert tts_resp.status_code == 200
        assert tts_resp.json()["ok"] is True

    assert len(seen) == 1
    assert seen[0][0] == "/api/speak"
    assert seen[0][1]["character"] == "connor"
    assert seen[0][1]["durationMs"] == 1200


def test_http_post_disables_proxy_env(monkeypatch):
    captured: dict = {}

    class DummyResp:
        status_code = 200

    class DummyClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json=None):
            captured["url"] = url
            captured["json"] = json
            return DummyResp()

    monkeypatch.setattr(hab.httpx, "AsyncClient", DummyClient)
    bridge = hab.HologramAvatarBridge(base_url="http://127.0.0.1:5173")
    ok = asyncio.run(bridge._http_post("/api/stop", {}))
    assert ok is True
    assert captured["trust_env"] is False
    assert captured["url"] == "http://127.0.0.1:5173/api/stop"


def test_synthesize_message_tts_forwards_sender_event_data(tmp_path, monkeypatch):
    import tts

    events: list[dict] = []

    class FakeWS:
        async def send_tts_event(self, payload):
            events.append(payload)
            return payload

        async def broadcast(self, payload):
            events.append(payload)

    async def fake_request(text, voice, *, seq=None):
        return b"ID3fake-mp3"

    monkeypatch.setattr(tts, "TTS_CACHE_DIR", tmp_path)
    monkeypatch.setattr(tts, "_request_tts_audio", fake_request)

    asyncio.run(
        tts.synthesize_message_tts(
            "cm_999_cr",
            "主动唤醒测试。",
            "edge:zh-CN-YunxiNeural",
            FakeWS(),
            event_data={"sender": "connor"},
        )
    )

    chunks = [e for e in events if e.get("type") == "tts_chunk"]
    assert len(chunks) == 1
    assert chunks[0]["data"]["sender"] == "connor"
    assert chunks[0]["data"]["msg_id"] == "cm_999_cr"
