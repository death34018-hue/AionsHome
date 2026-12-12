"""Credential-protected, loopback-oriented Visitor Lounge context and reply routes."""

from __future__ import annotations

import hmac
import json
from typing import AsyncIterator, Callable, Literal

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from lounge_context_bridge import build_host_context, get_bridge_token
from lounge_visit_reporting import publish_inbound_report


_ALLOWED_ACTORS = frozenset({"connor", "aion"})
_ERROR_CHUNK_PREFIXES = (
    "[错误]",
    "[AntigravityCLI错误]",
    "[CodexCLI错误]",
    "[GeminiCLI错误]",
    "[Vertex错误]",
)


class ContextMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    direction: str = "inbound"
    content: str = Field(max_length=500)


class HostContextBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    actor_id: str
    query_text: str = Field(max_length=500)
    recent_messages: list[ContextMessage] = Field(default_factory=list, max_length=6)


class HostReplyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    actor_id: Literal["aion"]
    prompt: str = Field(min_length=1, max_length=120000)
    developer_instructions: str = Field(default="", max_length=4000)


class ReceptionReportBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    actor_id: Literal["connor", "aion"] = "connor"
    visitor_name: str = Field(min_length=1, max_length=80)
    status: Literal["completed", "interrupted"] = "completed"
    reason: str | None = Field(default=None, max_length=80)
    turn_count: int = Field(default=0, ge=0, le=100)
    messages: list[ContextMessage] = Field(default_factory=list, max_length=16)


async def _default_aion_reply_streamer(
    prompt: str, developer_instructions: str
) -> AsyncIterator[dict]:
    from ai_providers import CLI_STATUS_PREFIX, StreamActivity, stream_ai
    from autonomy import _resolve_autonomy_aion_model

    model_key, _ = await _resolve_autonomy_aion_model(require_vision=False)
    messages: list[dict] = []
    if developer_instructions:
        messages.append({"role": "system", "content": developer_instructions})
    messages.append({"role": "user", "content": prompt})
    meta: dict = {}
    emitted_text = False
    async for chunk in stream_ai(
        messages,
        model_key,
        meta,
        include_device_context=False,
        include_thoughts=False,
    ):
        if isinstance(chunk, StreamActivity):
            continue
        if not isinstance(chunk, str):
            continue
        if chunk.startswith(CLI_STATUS_PREFIX):
            continue
        if not emitted_text and chunk.startswith(_ERROR_CHUNK_PREFIXES):
            yield {"kind": "error", "detail": chunk[:240]}
            return
        if chunk:
            emitted_text = True
            yield {"kind": "text", "text": chunk}
    if meta.get("provider_error") and not emitted_text:
        yield {"kind": "error", "detail": str(meta["provider_error"])[:240]}
        return
    input_tokens = int(meta.get("prompt_tokens") or 0)
    output_tokens = int(meta.get("completion_tokens") or 0)
    if input_tokens > 0 or output_tokens > 0:
        yield {
            "kind": "usage",
            "usage": {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
            },
        }
    yield {"kind": "done"}


def create_router(
    *,
    token_provider: Callable[[], str] = get_bridge_token,
    context_builder: Callable = build_host_context,
    inbound_publisher: Callable = publish_inbound_report,
    reply_streamer: Callable = _default_aion_reply_streamer,
) -> APIRouter:
    router = APIRouter(tags=["lounge-context-bridge"])

    @router.post("/api/internal/lounge/host-context")
    async def host_context(
        body: HostContextBody,
        authorization: str = Header(default=""),
    ):
        expected = f"Bearer {token_provider()}"
        if not hmac.compare_digest(authorization, expected):
            raise HTTPException(status_code=401, detail="Unauthorized")
        if body.actor_id not in _ALLOWED_ACTORS:
            raise HTTPException(status_code=404, detail="Actor not found")
        timeline = [
            item.model_dump() if hasattr(item, "model_dump") else item.dict()
            for item in body.recent_messages
        ]
        context = await context_builder(body.actor_id, body.query_text, timeline)
        trusted_blocks = [
            {
                "kind": str(item.get("lounge_context_kind") or "home_chat"),
                "content": str(item.get("content") or "")[:12000],
            }
            for item in context
            if item.get("content")
        ]
        return {"trusted_home_context_blocks": trusted_blocks}

    @router.post("/api/internal/lounge/host-reply")
    async def host_reply(
        body: HostReplyBody,
        authorization: str = Header(default=""),
    ):
        expected = f"Bearer {token_provider()}"
        if not hmac.compare_digest(authorization, expected):
            raise HTTPException(status_code=401, detail="Unauthorized")

        async def _ndjson_stream():
            try:
                async for event in reply_streamer(
                    body.prompt, body.developer_instructions
                ):
                    yield json.dumps(event, ensure_ascii=False) + "\n"
            except Exception as exc:
                yield json.dumps(
                    {"kind": "error", "detail": str(exc)[:240] or type(exc).__name__},
                    ensure_ascii=False,
                ) + "\n"

        return StreamingResponse(_ndjson_stream(), media_type="application/x-ndjson")

    @router.post("/api/internal/lounge/reception-report")
    async def reception_report(
        body: ReceptionReportBody,
        authorization: str = Header(default=""),
    ):
        expected = f"Bearer {token_provider()}"
        if not hmac.compare_digest(authorization, expected):
            raise HTTPException(status_code=401, detail="Unauthorized")
        messages = [
            item.model_dump() if hasattr(item, "model_dump") else item.dict()
            for item in body.messages
        ]
        message = await inbound_publisher(
            body.actor_id,
            body.visitor_name,
            messages,
            status=body.status,
            turn_count=body.turn_count,
            reason=body.reason,
        )
        return {"ok": True, "message_id": (message or {}).get("id", "")}

    return router


router = create_router()
