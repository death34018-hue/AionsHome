import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import config
import context_builder
import user_mood_status
from routes.mood_status import router as mood_status_router


@pytest.fixture
def isolated_mood_env(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "mood_test.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    monkeypatch.setattr(user_mood_status, "DB_PATH", db_file)
    fake_settings = {}
    monkeypatch.setattr(user_mood_status, "SETTINGS", fake_settings)
    monkeypatch.setattr(user_mood_status, "save_settings", lambda data: fake_settings.update(data))
    return db_file, fake_settings


def test_mood_status_lifecycle_duration_and_history_cap(isolated_mood_env):
    _, fake_settings = isolated_mood_env
    base_ts = 1_700_000_000.0

    # Emoji-only status is allowed and updates default duration.
    snap = asyncio.run(
        user_mood_status.set_mood_status(
            emoji="🌧️",
            mood_label="",
            text="",
            duration_hours=6,
            now=base_ts,
        )
    )
    assert snap["active"] is not None
    assert snap["active"]["emoji"] == "🌧️"
    assert snap["active"]["duration_hours"] == 6.0
    assert snap["default_duration_hours"] == 6.0
    assert fake_settings[user_mood_status.DEFAULT_HOURS_SETTING_KEY] == 6.0

    # Expired status automatically vanishes.
    expired_snap = asyncio.run(user_mood_status.get_mood_status_snapshot(now=base_ts + 6 * 3600 + 1))
    assert expired_snap["active"] is None
    assert len(expired_snap["history"]) == 1

    # Inserting 25 entries keeps only the latest 20.
    for idx in range(25):
        asyncio.run(
            user_mood_status.set_mood_status(
                emoji="✨",
                mood_label="很开心",
                text=f"状态 {idx}",
                duration_hours=12,
                now=base_ts + 100 + idx,
            )
        )
    capped = asyncio.run(user_mood_status.get_mood_status_snapshot(now=base_ts + 200))
    assert len(capped["history"]) == 20
    assert capped["active"]["text"] == "状态 24"
    assert capped["history"][-1]["text"] == "状态 5"

    # Manual clear removes active status while keeping history.
    cleared = asyncio.run(user_mood_status.clear_mood_status(now=base_ts + 250))
    assert cleared["active"] is None
    assert len(cleared["history"]) == 20


def test_mood_status_validation(isolated_mood_env):
    with pytest.raises(ValueError):
        asyncio.run(user_mood_status.set_mood_status(emoji="", mood_label="", text=""))
    with pytest.raises(ValueError):
        asyncio.run(user_mood_status.set_mood_status(emoji="🌧️", duration_hours=0.1))
    with pytest.raises(ValueError):
        asyncio.run(user_mood_status.set_mood_status(emoji="🌧️", duration_hours=200))


def test_mood_status_prompt_blocks_and_chat_injection(isolated_mood_env):
    base_ts = 1_700_000_000.0
    asyncio.run(
        user_mood_status.set_mood_status(
            emoji="🌧️",
            mood_label="心情不好",
            text="有点累，不想说话",
            duration_hours=12,
            now=base_ts,
        )
    )

    chat_block = asyncio.run(
        user_mood_status.build_mood_status_prompt_block(now=base_ts + 18 * 60)
    )
    assert "[用户当前状态]" in chat_block
    assert "🌧️ 心情不好 · 有点累，不想说话" in chat_block
    assert "18分钟前更新" in chat_block

    autonomy_block = asyncio.run(
        user_mood_status.build_mood_status_prompt_block(now=base_ts + 18 * 60, for_autonomy=True)
    )
    assert "private_chat" in autonomy_block

    # Sentinel sees unresponded before wakeup/chat.
    sentinel_unresponded = asyncio.run(
        user_mood_status.build_mood_status_prompt_block(
            now=base_ts + 18 * 60,
            for_sentinel=True,
            last_user_chat_at=base_ts - 600,
        )
    )
    assert "尚未回应" in sentinel_unresponded

    # User chatting after status creation counts as responded for sentinel.
    sentinel_chatted = asyncio.run(
        user_mood_status.build_mood_status_prompt_block(
            now=base_ts + 18 * 60,
            for_sentinel=True,
            last_user_chat_at=base_ts + 60,
        )
    )
    assert "此前已回应过" in sentinel_chatted

    # Explicit wakeup response flag also marks responded.
    assert asyncio.run(user_mood_status.mark_mood_status_responded(now=base_ts + 120)) is True
    sentinel_woken = asyncio.run(
        user_mood_status.build_mood_status_prompt_block(
            now=base_ts + 18 * 60,
            for_sentinel=True,
            last_user_chat_at=base_ts - 600,
        )
    )
    assert "此前已回应过" in sentinel_woken

    # context_builder.build_memory_blocks injects active status into time_block.
    with patch.object(context_builder, "build_health_summary", new=AsyncMock(return_value="")):
        with patch.object(user_mood_status.time, "time", return_value=base_ts + 60):
            blocks = asyncio.run(context_builder.build_memory_blocks("hi", skip_digest=True))
    assert "[用户当前状态]" in blocks["time_block"]
    assert "有点累，不想说话" in blocks["time_block"]

    # After clearing, context_builder no longer injects it.
    asyncio.run(user_mood_status.clear_mood_status(now=base_ts + 120))
    with patch.object(context_builder, "build_health_summary", new=AsyncMock(return_value="")):
        with patch.object(user_mood_status.time, "time", return_value=base_ts + 180):
            blocks_after = asyncio.run(context_builder.build_memory_blocks("hi", skip_digest=True))
    assert "[用户当前状态]" not in blocks_after["time_block"]


def test_mood_status_routes(isolated_mood_env):
    app = FastAPI()
    app.include_router(mood_status_router)
    client = TestClient(app)

    res = client.get("/api/mood-status")
    assert res.status_code == 200
    assert res.json()["active"] is None
    assert res.json()["default_duration_hours"] == 12.0

    bad = client.post("/api/mood-status", json={"emoji": "", "mood_label": "", "text": ""})
    assert bad.status_code == 422

    created = client.post(
        "/api/mood-status",
        json={"emoji": "🫂", "mood_label": "求抱抱", "text": "今天好累", "duration_hours": 8},
    )
    assert created.status_code == 200
    body = created.json()
    assert body["active"]["emoji"] == "🫂"
    assert body["active"]["text"] == "今天好累"
    assert body["default_duration_hours"] == 8.0

    updated_cfg = client.put("/api/mood-status/settings", json={"default_duration_hours": 16})
    assert updated_cfg.status_code == 200
    assert updated_cfg.json()["default_duration_hours"] == 16.0

    deleted = client.delete("/api/mood-status")
    assert deleted.status_code == 200
    assert deleted.json()["active"] is None


async def _async_value(val):
    return val
