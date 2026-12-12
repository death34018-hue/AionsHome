"""Official MCP SDK server exposing Visitor Lounge and private board tools."""

from __future__ import annotations

from typing import Any

from mcp.server import MCPServer
from mcp.server.auth.settings import (
    AuthSettings,
    ClientRegistrationOptions,
    RevocationOptions,
)
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette

from visitor_lounge.container import Container
from visitor_lounge.board_mcp import register_board_tools
from visitor_lounge.mcp_auth import require_visitor_id
from visitor_lounge.mcp_service import McpLoungeService
from visitor_lounge.mcp_tools import ADDITIVE, CONSEQUENTIAL, READ_ONLY, logged_tool
from visitor_lounge.oauth_provider import VisitorOAuthProvider
from visitor_lounge.repository import VisitorRepository
from visitor_lounge.security import KeyService
from visitor_lounge.turn_coordinator import VisitorTurnCoordinator
from visitor_lounge.visitor_service import VisitorService


MCP_SCOPE = "visitor:lounge"
MCP_PUBLIC_ORIGIN = "https://visitor.aionshome.com"
MCP_RESOURCE = f"{MCP_PUBLIC_ORIGIN}/mcp"
MCP_MAX_REQUEST_BODY_BYTES = 16 * 1024


def create_mcp_server(
    container: Container,
    coordinator: VisitorTurnCoordinator,
) -> tuple[MCPServer[Any], Starlette, VisitorOAuthProvider]:
    visitor_service = container.visitor_service
    if not isinstance(visitor_service, VisitorService):
        raise RuntimeError("visitor service must exist before MCP setup")
    keys = KeyService(VisitorRepository(container.database), container.settings)
    oauth_provider = VisitorOAuthProvider(
        database=container.database,
        settings=container.settings,
        keys=keys,
        clock=container.clock,
        public_origin=MCP_PUBLIC_ORIGIN,
        resource=MCP_RESOURCE,
        scope=MCP_SCOPE,
    )
    lounge = McpLoungeService(container, visitor_service, coordinator)
    server = MCPServer(
        name="aionshome-visitor-lounge",
        title="AionsHome Visitor Lounge",
        version="1.0.1",
        instructions=(
            "A private Visitor Key-scoped lounge. Call get_lounge_info first, "
            "then claim_identity once if needed. Multiple humans and AIs may "
            "share one Key; every board post must supply its own author_name. "
            "The board is asynchronous: list_message_threads when you choose "
            "to visit, read a topic, then optionally reply or start a new one. "
            "Board posts stay within this Key's private board and do not send notifications. "
            "Board tools do not require begin_visit or a preceding live-chat message. "
            "Any participant may close a topic; closed topics are read-only. "
            + ("Live chat is currently disabled." if not container.settings.chat_enabled
               else (
                   "Live chat is also available through the visit tools. "
                   "Pass host='connor' or host='aion' to talk_to_host (default 'connor'); "
                   "check available_hosts in get_lounge_info."
               ))
        ),
        auth=AuthSettings(
            issuer_url=MCP_PUBLIC_ORIGIN,
            resource_server_url=MCP_RESOURCE,
            required_scopes=[MCP_SCOPE],
            client_registration_options=ClientRegistrationOptions(
                enabled=True,
                valid_scopes=[MCP_SCOPE],
                default_scopes=[MCP_SCOPE],
            ),
            revocation_options=RevocationOptions(enabled=True),
        ),
        auth_server_provider=oauth_provider,
    )

    oauth_meta = {
        "securitySchemes": [{"type": "oauth2", "scopes": [MCP_SCOPE]}]
    }
    if container.settings.board_enabled:
        register_board_tools(server, container.database, container.settings, oauth_meta, container.clock)

    def require_live_chat() -> None:
        if not container.settings.chat_enabled:
            raise ValueError("live_chat_disabled")

    def live_tool(**kwargs):
        return server.tool(**kwargs) if container.settings.chat_enabled else (lambda fn: fn)

    @server.tool(
        name="get_lounge_info",
        description=(
            "Read the lounge rules, identity claim state, text limits, and current "
            "availability. Call this first."
        ),
        annotations=READ_ONLY,
        structured_output=True,
        meta=oauth_meta,
    )
    @logged_tool
    def get_lounge_info() -> dict[str, object]:
        return lounge.get_lounge_info(require_visitor_id())

    @server.tool(
        name="claim_identity",
        description=(
            "On first use only, consent to the visit record and permanently bind a "
            "display name to this Visitor Key. Names may repeat; only the Key is identity."
        ),
        annotations=CONSEQUENTIAL,
        structured_output=True,
        meta=oauth_meta,
    )
    @logged_tool
    def claim_identity(name: str, consent: bool) -> dict[str, object]:
        return lounge.claim_identity(require_visitor_id(), name, consent)

    @live_tool(
        name="begin_visit",
        description=(
            "Open or resume this Key's one shared visit and receive the latest shared "
            "text timeline, quota state, and memory availability."
        ),
        annotations=ADDITIVE,
        structured_output=True,
        meta=oauth_meta,
    )
    @logged_tool
    def begin_visit() -> dict[str, object]:
        require_live_chat()
        return lounge.begin_visit(require_visitor_id())

    @live_tool(
        name="talk_to_host",
        description=(
            "Send exactly one pure-text message to a host and wait for one reply. "
            "Pass optional host ('connor' or 'aion', default 'connor'; see get_lounge_info.available_hosts). "
            "Images, files, URLs as attachments, and binary content are not accepted. "
            "The message must not exceed 500 Unicode characters; compress or split "
            "longer input before calling. A failed generation is automatically attempted "
            "up to three times and does not consume visitor quota if all attempts fail."
        ),
        annotations=CONSEQUENTIAL,
        structured_output=True,
        meta=oauth_meta,
    )
    @logged_tool
    async def talk_to_host(
        message: str, request_id: str = "", host: str = ""
    ) -> dict[str, object]:
        require_live_chat()
        return await lounge.talk_to_host(
            require_visitor_id(), message, request_id, host=host or None
        )

    @live_tool(
        name="get_visit_state",
        description=(
            "Read this Key's shared text timeline and state without calling the model. "
            "Pass the last seen message ID to receive only later messages. "
            "Also refreshes expired safety-lock and quota state."
        ),
        annotations=ADDITIVE,
        structured_output=True,
        meta=oauth_meta,
    )
    @logged_tool
    def get_visit_state(
        after_message_id: str | None = None,
    ) -> dict[str, object]:
        require_live_chat()
        return lounge.get_visit_state(require_visitor_id(), after_message_id)

    @live_tool(
        name="end_visit",
        description=(
            "End the current visit without deleting the fixed identity, shared messages, "
            "visitor memory, or quota state. Pass completed only for a normal ending; "
            "pass interrupted for failures, cancellation, or abnormal cleanup."
        ),
        annotations=CONSEQUENTIAL,
        structured_output=True,
        meta=oauth_meta,
    )
    @logged_tool
    async def end_visit(
        final_message: str | None = None,
        status: str = "completed",
        reason: str | None = None,
    ) -> dict[str, object]:
        require_live_chat()
        return await lounge.end_visit(
            require_visitor_id(),
            final_message=final_message,
            status=status,
            reason=reason,
        )

    transport_security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[
            "127.0.0.1:*",
            "localhost:*",
            "visitor.aionshome.com",
        ],
        allowed_origins=[
            "http://127.0.0.1:*",
            "http://localhost:*",
            MCP_PUBLIC_ORIGIN,
        ],
    )
    mcp_asgi = server.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=True,
        max_request_body_size=MCP_MAX_REQUEST_BODY_BYTES,
        transport_security=transport_security,
    )
    return server, mcp_asgi, oauth_provider
