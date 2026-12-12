"""Dependency assembly boundaries for the independent Visitor Lounge apps."""

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import datetime
import os
from typing import Any

from .database import Database, utc_now
from .models import GenerationChunk, GenerationRequest
from .settings import Settings


class RequestScopedCodexAdapter:
    """Create and fully close one real Codex adapter per generation request."""

    def __init__(
        self,
        settings: Settings,
        *,
        model: str,
        factory: Callable[..., Any],
    ) -> None:
        self.settings = settings
        self.model = model
        self._factory = factory

    async def generate(
        self, request: GenerationRequest | str
    ) -> AsyncIterator[GenerationChunk]:
        prompt = request.prompt if isinstance(request, GenerationRequest) else request
        adapter = self._factory(self.settings, model=self.model)
        stream = adapter.generate(prompt)
        try:
            async for chunk in stream:
                yield chunk
        finally:
            close = getattr(stream, "aclose", None)
            if close is not None:
                await close()


async def _generate_summary(
    adapter: RequestScopedCodexAdapter, prompt: str
) -> tuple[str, dict[str, int]]:
    visible: list[str] = []
    usage: dict[str, int] = {}
    async for chunk in adapter.generate(prompt):
        if chunk.kind == "text" and chunk.text:
            visible.append(chunk.text)
        elif chunk.kind == "usage":
            usage = {key: int(value) for key, value in chunk.usage.items()}
    return "".join(visible), usage


async def publish_idle_visit_report(bridge: Any, item: dict[str, object]) -> None:
    """Publish one inbound reception card per host that replied during an idle-ended visit."""
    visitor_name = str(item.get("visitor_name") or "朋友")
    messages = list(item.get("messages") or [])  # type: ignore[arg-type]
    turn_counts: dict[str, int] = dict(item.get("turn_counts") or {})  # type: ignore[arg-type]
    for actor_id in list(item.get("participating_hosts") or []):  # type: ignore[arg-type]
        await bridge.publish_reception_report(
            visitor_name,
            messages,
            turn_count=int(turn_counts.get(str(actor_id), 0)),
            status="completed",
            reason=None,
            actor_id=str(actor_id),
        )


class _HomeBridgeHostAdapter:
    """Stream one non-Codex host reply through the adjacent AionsHome bridge."""

    def __init__(self, bridge: Any, *, actor_id: str) -> None:
        self._bridge = bridge
        self._actor_id = actor_id

    async def generate(self, prompt: str) -> AsyncIterator[GenerationChunk]:
        async for chunk in self._bridge.stream_host_reply(
            actor_id=self._actor_id,
            prompt=prompt,
        ):
            yield chunk


@dataclass
class Container:
    settings: Settings
    database: Database
    codex_adapter: Any | None = None
    aion_adapter: Any | None = None
    clock: Callable[[], datetime] = utc_now
    resource_sampler: Callable[[], Any] | None = None
    visitor_service: Any | None = None
    turn_coordinator: Any | None = None
    background: Any | None = None

    @classmethod
    def build(cls, settings: Settings) -> "Container":
        return cls(settings=settings, database=Database(settings.database_path))

    @classmethod
    def build_admin(cls, settings: Settings) -> "Container":
        """Assemble only the database and management dependencies."""
        return cls.build(settings)

    @classmethod
    def build_visitor(
        cls,
        settings: Settings,
        *,
        model: str | None = None,
        codex_adapter_factory: Callable[..., Any] | None = None,
    ) -> "Container":
        """Assemble the one generation slot and its low-priority coordinator."""
        from .background import BackgroundCoordinator
        from .codex_adapter import CodexAdapter
        from .visitor_service import VisitorService

        adapter = RequestScopedCodexAdapter(
            settings,
            model=model or os.environ.get(
                "VISITOR_LOUNGE_CODEX_MODEL", "gpt-5.6-terra"
            ),
            factory=codex_adapter_factory
            or (
                lambda cfg, *, model: CodexAdapter(
                    cfg, model=model, io_timeout_seconds=45.0
                )
            ),
        )
        container = cls(
            settings=settings,
            database=Database(settings.database_path),
            codex_adapter=adapter,
        )
        service = VisitorService(container)
        if settings.aion_chat_enabled:
            container.aion_adapter = _HomeBridgeHostAdapter(
                service.home_context, actor_id="aion"
            )
        background = BackgroundCoordinator(
            database=container.database,
            prompt_builder=service.prompt_builder,
            scheduler=service.scheduler,
            summary_generator=lambda _job, prompt: _generate_summary(adapter, prompt),
            clock=container.clock,
            on_idle_visit_ended=lambda item: publish_idle_visit_report(
                service.home_context, item
            ),
        )
        container.visitor_service = service
        container.background = background
        return container

    def startup_recovery(self) -> int:
        self.database.initialize()
        return self.database.recover_stale_jobs(self.clock())
