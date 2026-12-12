"""Configured live-chat host profiles and validation helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from visitor_lounge.settings import Settings


HostId = Literal["connor", "aion"]

CONNORS_AVATAR = "/static/avatars/host.jpg"
AIONS_AVATAR = "/static/avatars/standby.png"


class InvalidHost(ValueError):
    """Raised when a visitor requests an unknown or disabled lounge host."""


@dataclass(frozen=True)
class HostProfile:
    id: HostId
    display_name: str
    avatar: str


def configured_hosts(settings: Settings) -> tuple[HostProfile, ...]:
    """Return available live-chat hosts in display order."""
    connor = HostProfile(
        id="connor",
        display_name=settings.host_display_name,
        avatar=CONNORS_AVATAR,
    )
    if not settings.aion_chat_enabled:
        return (connor,)
    aion = HostProfile(
        id="aion",
        display_name=settings.standby_display_name,
        avatar=AIONS_AVATAR,
    )
    return (connor, aion)


def host_profile(host_id: str | None, settings: Settings) -> HostProfile:
    """Resolve a persisted host ID into its display profile."""
    if host_id == "aion":
        return HostProfile(
            id="aion",
            display_name=settings.standby_display_name,
            avatar=AIONS_AVATAR,
        )
    return HostProfile(
        id="connor",
        display_name=settings.host_display_name,
        avatar=CONNORS_AVATAR,
    )


def normalize_host_id(
    raw: str | None,
    settings: Settings,
    *,
    default: HostId = "connor",
) -> HostId:
    """Normalize an optional host ID or display name against active settings."""
    if raw is None:
        return default
    if not isinstance(raw, str):
        raise InvalidHost("host must be text")
    cleaned = raw.strip()
    if not cleaned:
        return default
    lowered = cleaned.casefold()
    if lowered == "connor" or lowered == settings.host_display_name.strip().casefold():
        return "connor"
    if lowered == "aion" or lowered == settings.standby_display_name.strip().casefold():
        if not settings.aion_chat_enabled:
            raise InvalidHost("selected host is currently disabled")
        return "aion"
    raise InvalidHost(f"unknown host: {cleaned[:40]}")
