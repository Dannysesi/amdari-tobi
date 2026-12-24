from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol


class VoiceProviderError(Exception):
    """Base error for voice provider failures."""


class VoiceRateLimitError(VoiceProviderError):
    """HTTP 429 from voice provider — safe to retry later."""


class VoiceClientError(VoiceProviderError):
    """Clear 4xx error — no call was placed."""


class VoiceTransientError(VoiceProviderError):
    """Timeout or 5xx — uncertain whether a call was placed; do not redial blindly."""


@dataclass(frozen=True)
class VoiceCallStartResult:
    provider_call_id: str


@dataclass(frozen=True)
class VoiceCallSnapshot:
    provider_call_id: str
    status: str  # "registered" | "ongoing" | "ended" | "error"
    disconnection_reason: str | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    duration_seconds: int | None = None
    cost_usd: float | None = None
    transcript: list[dict[str, Any]] | None = None
    recording_url: str | None = None
    analysis: dict[str, Any] = field(default_factory=dict)


class VoiceProvider(Protocol):
    def start_call(
        self,
        *,
        from_number: str,
        to_number: str,
        agent_id: str,
        idempotency_key: str,
        metadata: dict[str, str],
        dynamic_variables: dict[str, str],
    ) -> VoiceCallStartResult: ...

    def get_call(self, provider_call_id: str) -> VoiceCallSnapshot: ...
