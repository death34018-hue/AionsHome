"""Best-effort bridge to the adjacent AionsHome process."""

from __future__ import annotations

from collections.abc import AsyncIterator
import json
from pathlib import Path

import httpx

from visitor_lounge.codex_adapter import (
    LOUNGE_DEVELOPER_INSTRUCTIONS,
    MAX_VISIBLE_CHARACTERS,
    _ControlMarkerFilter,
)
from visitor_lounge.models import GenerationChunk


_ALLOWED_CONTEXT_KINDS = frozenset(
    {"persona", "home_chat", "dynamic_state", "memory_summary", "safety"}
)


class HomeContextBridge:
    def __init__(
        self,
        token_path: Path,
        *,
        endpoint: str = "http://127.0.0.1:8080/api/internal/lounge/host-context",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.token_path = token_path
        self.endpoint = endpoint
        self.transport = transport

    async def fetch(
        self,
        query_text: str,
        recent_messages: list[dict],
        *,
        actor_id: str = "connor",
    ) -> list[dict[str, str]]:
        try:
            token = self.token_path.read_text("utf-8").strip()
            if not token:
                return []
            async with httpx.AsyncClient(timeout=5.0, transport=self.transport) as client:
                response = await client.post(
                    self.endpoint,
                    headers={"Authorization": f"Bearer {token}"},
                    json={
                        "actor_id": actor_id,
                        "query_text": str(query_text or "")[:500],
                        "recent_messages": recent_messages[-6:],
                    },
                )
            if response.status_code != 200:
                return []
            raw_blocks = response.json().get("trusted_home_context_blocks")
            if not isinstance(raw_blocks, list):
                return []
            blocks: list[dict[str, str]] = []
            for raw in raw_blocks:
                if not isinstance(raw, dict):
                    continue
                kind = raw.get("kind")
                content = raw.get("content")
                if kind not in _ALLOWED_CONTEXT_KINDS or not isinstance(content, str):
                    continue
                if content:
                    blocks.append({"kind": kind, "content": content[:12000]})
            return blocks
        except Exception:
            return []

    async def stream_host_reply(
        self,
        *,
        actor_id: str,
        prompt: str,
        developer_instructions: str = LOUNGE_DEVELOPER_INSTRUCTIONS,
        timeout: float = 120.0,
    ) -> AsyncIterator[GenerationChunk]:
        try:
            token = self.token_path.read_text("utf-8").strip()
        except OSError as error:
            raise RuntimeError("home bridge token unavailable") from error
        if not token:
            raise RuntimeError("home bridge token unavailable")
        endpoint = self.endpoint.rsplit("/", 1)[0] + "/host-reply"
        marker_filter = _ControlMarkerFilter()
        visible_characters = 0
        emitted_any = False
        async with httpx.AsyncClient(timeout=timeout, transport=self.transport) as client:
            async with client.stream(
                "POST",
                endpoint,
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "actor_id": actor_id,
                    "prompt": prompt,
                    "developer_instructions": developer_instructions,
                },
            ) as response:
                if response.status_code != 200:
                    raise RuntimeError(
                        f"home bridge host-reply failed with HTTP {response.status_code}"
                    )
                async for line in response.aiter_lines():
                    if not line.strip():
                        continue
                    event = json.loads(line)
                    kind = event.get("kind")
                    if kind == "error":
                        raise RuntimeError(
                            str(event.get("detail") or "home host reply failed")
                        )
                    if kind == "text":
                        delta = event.get("text")
                        if not isinstance(delta, str) or not delta:
                            continue
                        visible = marker_filter.feed(delta)
                        if visible:
                            remaining = MAX_VISIBLE_CHARACTERS - visible_characters
                            emitted = visible[:remaining]
                            if emitted:
                                visible_characters += len(emitted)
                                emitted_any = True
                                yield GenerationChunk(kind="text", text=emitted)
                            if visible_characters >= MAX_VISIBLE_CHARACTERS:
                                _, action = marker_filter.finish()
                                yield GenerationChunk(kind="completed", action=action)
                                return
                    elif kind == "usage":
                        raw_usage = event.get("usage")
                        if isinstance(raw_usage, dict):
                            usage: dict[str, int] = {}
                            for key in ("input_tokens", "output_tokens"):
                                value = raw_usage.get(key)
                                if (
                                    isinstance(value, int)
                                    and not isinstance(value, bool)
                                    and value >= 0
                                ):
                                    usage[key] = value
                            if usage:
                                yield GenerationChunk(kind="usage", usage=usage)
                    elif kind == "done":
                        break
        visible, action = marker_filter.finish()
        if visible:
            remaining = MAX_VISIBLE_CHARACTERS - visible_characters
            emitted = visible[:remaining]
            if emitted:
                visible_characters += len(emitted)
                emitted_any = True
                yield GenerationChunk(kind="text", text=emitted)
        if not emitted_any and action not in {"suspend", "safety_lock"}:
            raise RuntimeError("home bridge host-reply produced no visible output")
        yield GenerationChunk(kind="completed", action=action)

    async def publish_reception_report(
        self,
        visitor_name: str,
        messages: list[dict],
        *,
        turn_count: int,
        status: str = "completed",
        reason: str | None = None,
        actor_id: str = "connor",
    ) -> bool:
        try:
            token = self.token_path.read_text("utf-8").strip()
            if not token:
                return False
            endpoint = self.endpoint.rsplit("/", 1)[0] + "/reception-report"
            async with httpx.AsyncClient(timeout=5.0, transport=self.transport) as client:
                response = await client.post(
                    endpoint,
                    headers={"Authorization": f"Bearer {token}"},
                    json={
                        "actor_id": actor_id,
                        "visitor_name": str(visitor_name or "朋友")[:80],
                        "status": status,
                        "reason": reason,
                        "turn_count": max(0, int(turn_count or 0)),
                        "messages": messages[-16:],
                    },
                )
            return response.status_code == 200
        except Exception:
            return False
