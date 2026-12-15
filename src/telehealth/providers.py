"""VideoProvider interface.

local-webrtc: browsers connect directly (encrypted DTLS-SRTP). PracticeDesk relays only connection messages.
A TURN relay inside South Africa (decision D1) is configured with TURN_URLS / TURN_USERNAME / TURN_CREDENTIAL.
acs: Azure Communication Services. Not connected: its media may leave South Africa, so it needs a section 72
assessment and the practice's approval before use (spec Part 6).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Protocol

COST_PER_PARTICIPANT_MINUTE_USD = 0.004  # ACS published rate; local WebRTC media costs nothing per minute


@dataclass
class ProviderStatus:
    name: str
    connected: bool
    note: str


class VideoProvider(Protocol):
    name: str

    def ice_servers(self) -> list[dict[str, Any]]: ...
    def status(self) -> ProviderStatus: ...


class LocalWebRTCProvider:
    name = "local-webrtc"

    def ice_servers(self) -> list[dict[str, Any]]:
        servers: list[dict[str, Any]] = []
        stun = os.environ.get("STUN_URLS", "")
        if stun:
            servers.append({"urls": [u.strip() for u in stun.split(",") if u.strip()]})
        turn = os.environ.get("TURN_URLS", "")
        if turn:
            servers.append(
                {
                    "urls": [u.strip() for u in turn.split(",") if u.strip()],
                    "username": os.environ.get("TURN_USERNAME", ""),
                    "credential": os.environ.get("TURN_CREDENTIAL", ""),
                }
            )
        return servers

    def status(self) -> ProviderStatus:
        has_turn = bool(os.environ.get("TURN_URLS"))
        return ProviderStatus(
            self.name,
            True,
            "TURN relay connected" if has_turn else "TURN relay not connected: some mobile networks may not connect",
        )


class AcsVideoProvider:
    name = "acs"

    def ice_servers(self) -> list[dict[str, Any]]:
        return []

    def status(self) -> ProviderStatus:
        return ProviderStatus(self.name, False, "Not connected: needs a data-location (section 72) decision first")


@lru_cache(maxsize=1)
def get_video_provider() -> VideoProvider:
    return LocalWebRTCProvider()
