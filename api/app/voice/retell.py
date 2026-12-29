from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from retell import APIConnectionError, APIStatusError, APITimeoutError, Retell

from app.voice.base import (
    VoiceCallSnapshot,
    VoiceCallStartResult,
    VoiceClientError,
    VoiceRateLimitError,
    VoiceTransientError,
)


@dataclass(frozen=True)
class WebCallStartResult:
    provider_call_id: str
    access_token: str
    transport: str | None = None
    ice_servers: list[dict[str, Any]] | None = None


def _parse_ts_ms(value: object) -> datetime | None:
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000.0, tz=UTC)
    return None


def _map_api_error(exc: Exception) -> Exception:
    if isinstance(exc, APIStatusError):
        code = getattr(exc, "status_code", 500)
        if code == 429:
            return VoiceRateLimitError(f"Retell 429: {exc.message}")
        if 400 <= code < 500:
            return VoiceClientError(f"Retell {code}: {exc.message}")
        return VoiceTransientError(f"Retell {code}: {exc.message}")
    if isinstance(exc, (APITimeoutError, APIConnectionError)):
        return VoiceTransientError(f"Retell network error: {exc}")
    return VoiceTransientError(f"Retell unexpected error: {exc}")


class RetellVoiceProvider:
    """Real Retell AI provider. Only module (with setup_retell.py and webhook verify)
    allowed to import `retell`."""

    def __init__(self, api_key: str) -> None:
        self._api_key = api_key
        self._client = Retell(api_key=api_key)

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
        try:
            response = self._client.call.create_phone_call(
                from_number=from_number,
                to_number=to_number,
                override_agent_id=agent_id,
                idempotency_key=idempotency_key,
                metadata=metadata,
                retell_llm_dynamic_variables=dynamic_variables,
            )
        except Exception as exc:
            raise _map_api_error(exc) from exc
        return VoiceCallStartResult(provider_call_id=str(response.call_id))

    def create_web_call(
        self,
        *,
        agent_id: str,
        metadata: dict[str, str],
        dynamic_variables: dict[str, str],
    ) -> WebCallStartResult:
        try:
            response = self._client.call.create_web_call(
                agent_id=agent_id,
                metadata=metadata,
                retell_llm_dynamic_variables=dynamic_variables,
            )
        except Exception as exc:
            raise _map_api_error(exc) from exc
        raw_ice = getattr(response, "ice_servers", None)
        ice_servers: list[dict[str, Any]] | None = None
        if isinstance(raw_ice, list):
            ice_servers = [
                item.model_dump() if hasattr(item, "model_dump") else dict(item)
                for item in raw_ice
            ]
        return WebCallStartResult(
            provider_call_id=str(response.call_id),
            access_token=str(response.access_token),
            transport=str(response.transport) if getattr(response, "transport", None) else None,
            ice_servers=ice_servers,
        )

    def get_call(self, provider_call_id: str) -> VoiceCallSnapshot:
        try:
            raw = self._client.call.retrieve(provider_call_id)
        except Exception as exc:
            raise _map_api_error(exc) from exc

        data: dict[str, Any] = raw.model_dump() if hasattr(raw, "model_dump") else dict(raw)
        start_ts = _parse_ts_ms(data.get("start_timestamp"))
        end_ts = _parse_ts_ms(data.get("end_timestamp"))
        duration_s: int | None = None
        if isinstance(data.get("duration_ms"), (int, float)):
            duration_s = max(0, int(round(data["duration_ms"] / 1000.0)))
        elif start_ts and end_ts:
            duration_s = max(0, int(round((end_ts - start_ts).total_seconds())))

        raw_transcript = data.get("transcript_object")
        transcript = None
        if isinstance(raw_transcript, list):
            transcript = [
                {
                    "speaker": str(item.get("role") or ""),
                    "text": str(item.get("content") or ""),
                }
                for item in raw_transcript
                if isinstance(item, dict)
            ]

        analysis_raw = data.get("call_analysis") or {}
        custom = analysis_raw.get("custom_analysis_data") or {}
        analysis = dict(custom) if isinstance(custom, dict) else {}
        if analysis_raw.get("call_summary") and "summary" not in analysis:
            analysis["summary"] = analysis_raw["call_summary"]
        if analysis_raw.get("in_voicemail") is not None:
            analysis["in_voicemail"] = bool(analysis_raw["in_voicemail"])

        call_cost = data.get("call_cost") or {}
        combined_cost = call_cost.get("combined_cost")
        cost_usd = float(combined_cost) / 100.0 if isinstance(combined_cost, (int, float)) else None

        return VoiceCallSnapshot(
            provider_call_id=str(data.get("call_id") or provider_call_id),
            status=str(data.get("call_status") or "ended"),
            disconnection_reason=data.get("disconnection_reason"),
            started_at=start_ts,
            ended_at=end_ts,
            duration_seconds=duration_s,
            cost_usd=cost_usd,
            transcript=transcript,
            recording_url=data.get("recording_url"),
            analysis=analysis,
        )
