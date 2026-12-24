from __future__ import annotations

from app.voice.base import VoiceCallSnapshot, VoiceCallStartResult


class RetellVoiceProvider:
    """Placeholder seam for Phase 3.

    Implemented against the official `retell-sdk` docs before real calls in test mode.
    """

    def __init__(self, api_key: str) -> None:
        self._api_key = api_key

    def start_call(
        self,
        *,
        from_number: str,
        to_number: str,
        agent_id: str,
        idempotency_key: str,
        metadata: dict[str, str],
        dynamic_variables: dict[str, str],
    ) -> VoiceCallStartResult:
        raise NotImplementedError("RetellVoiceProvider is implemented in Phase 3")

    def get_call(self, provider_call_id: str) -> VoiceCallSnapshot:
        raise NotImplementedError("RetellVoiceProvider is implemented in Phase 3")
