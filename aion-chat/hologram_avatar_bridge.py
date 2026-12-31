"""Optional, fail-open relay from AionsHome TTS events to standalone AionAvatar."""

from __future__ import annotations

import asyncio
import math
import os
import time
from typing import Any, Awaitable, Callable, Literal

import httpx
from fastapi import APIRouter
from pydantic import BaseModel, Field

DEFAULT_AVATAR_URL = "http://127.0.0.1:5173"
OFFLINE_COOLDOWN_SECONDS = 3.0
MIN_DURATION_MS = 150
MAX_DURATION_MS = 120_000
MAX_PENDING_EVENTS = 16


def _resolve_avatar_url(raw: str | None) -> str:
    value = DEFAULT_AVATAR_URL if raw is None else raw.strip()
    if not value or value.lower() in {"off", "0", "false", "disabled", "none"}:
        return ""
    return value.rstrip("/")


def _dedup_names(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        clean = str(item or "").strip()
        if not clean:
            continue
        key = clean.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(clean)
    return out


def build_speaker_payload(speaker: str = "aion", speaker_name: str = "") -> dict[str, Any]:
    normalized = "connor" if str(speaker or "").strip().lower() == "connor" else "aion"
    if normalized == "connor":
        return {
            "character": "connor",
            "candidates": _dedup_names([speaker_name, "Connor", "connor", "康纳"]),
            "fallbackSlot": 2,
        }
    return {
        "character": "aion",
        "candidates": _dedup_names([speaker_name, "Aion", "aion", "艾昂"]),
        "fallbackSlot": 1,
    }


def build_avatar_request(
    event: str,
    *,
    speaker: str = "aion",
    speaker_name: str = "",
    text: str = "",
    duration_ms: float | None = None,
) -> tuple[str, dict[str, Any]]:
    if event == "stop":
        return "/api/stop", {"disperse": True, "clearSubtitle": True}

    payload: dict[str, Any] = {
        **build_speaker_payload(speaker, speaker_name),
        "skipIfSame": True,
    }
    clean_speaker_name = str(speaker_name or "").strip()
    if clean_speaker_name:
        payload["speaker"] = clean_speaker_name

    clean_text = str(text or "").strip()
    if clean_text:
        payload["text"] = clean_text
        payload["subtitle"] = clean_text
        payload["useVoice"] = False
        if duration_ms is not None and math.isfinite(duration_ms) and duration_ms > 0:
            clamped = max(MIN_DURATION_MS, min(MAX_DURATION_MS, int(round(duration_ms))))
            payload["durationMs"] = clamped
        return "/api/speak", payload

    payload["active"] = True
    return "/api/speak", payload


SenderCallable = Callable[[str, dict[str, Any]], Awaitable[bool]]


class HologramAvatarBridge:
    """Non-blocking relay with short timeout, offline cooldown, and ordered delivery."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        cooldown_seconds: float = OFFLINE_COOLDOWN_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        sender: SenderCallable | None = None,
    ) -> None:
        if base_url is None:
            env_val = os.environ.get("AION_HOLOGRAM_AVATAR_URL")
            self.base_url = _resolve_avatar_url(env_val)
        else:
            self.base_url = _resolve_avatar_url(base_url)

        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self._clock = clock
        self._sender = sender or self._http_post
        self._online = False
        self._last_error = ""
        self._offline_until = 0.0
        self._lock = asyncio.Lock()
        self._pending_count = 0
        self._tasks: set[asyncio.Task[Any]] = set()

    @property
    def enabled(self) -> bool:
        return bool(self.base_url)

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "online": self._online,
            "base_url": self.base_url,
            "last_error": self._last_error,
        }

    async def _http_post(self, path: str, payload: dict[str, Any]) -> bool:
        url = f"{self.base_url}{path}"
        timeout = httpx.Timeout(connect=0.35, read=1.0, write=0.5, pool=0.35)
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            resp = await client.post(url, json=payload)
            if 200 <= resp.status_code < 300:
                self._last_error = ""
                return True
            self._last_error = f"HTTP {resp.status_code}"
            return False

    async def _deliver(self, path: str, payload: dict[str, Any]) -> None:
        try:
            async with self._lock:
                if not self.enabled or self._clock() < self._offline_until:
                    return
                ok = False
                err_msg = ""
                try:
                    ok = bool(await self._sender(path, payload))
                except Exception as exc:
                    ok = False
                    err_msg = f"{type(exc).__name__}: {exc}"[:160]
                if ok:
                    self._online = True
                    self._last_error = ""
                    self._offline_until = 0.0
                else:
                    self._online = False
                    if err_msg:
                        self._last_error = err_msg
                    self._offline_until = self._clock() + self.cooldown_seconds
        finally:
            self._pending_count = max(0, self._pending_count - 1)

    def dispatch_async(
        self,
        event: str,
        *,
        speaker: str = "aion",
        speaker_name: str = "",
        text: str = "",
        duration_ms: float | None = None,
    ) -> dict[str, Any]:
        if not self.enabled:
            return {"ok": True, "forwarded": False, "online": False}
        if self._clock() < self._offline_until:
            return {"ok": True, "forwarded": False, "online": False}
        if self._pending_count >= MAX_PENDING_EVENTS:
            return {"ok": True, "forwarded": False, "online": self._online}

        path, payload = build_avatar_request(
            event,
            speaker=speaker,
            speaker_name=speaker_name,
            text=text,
            duration_ms=duration_ms,
        )
        self._pending_count += 1
        task = asyncio.create_task(self._deliver(path, payload))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return {"ok": True, "forwarded": True, "online": self._online}


class HologramTtsEvent(BaseModel):
    event: Literal["start", "stop"]
    speaker: str = Field(default="aion", max_length=40)
    speaker_name: str = Field(default="", max_length=80)
    text: str = Field(default="", max_length=4000)
    duration_ms: float | None = None


bridge = HologramAvatarBridge()
router = APIRouter(prefix="/api/hologram-avatar", tags=["hologram-avatar"])


@router.get("/status")
async def hologram_avatar_status():
    return bridge.status()


@router.post("/tts")
async def hologram_avatar_tts(body: HologramTtsEvent):
    return bridge.dispatch_async(
        body.event,
        speaker=body.speaker,
        speaker_name=body.speaker_name,
        text=body.text,
        duration_ms=body.duration_ms,
    )
