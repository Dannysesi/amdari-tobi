from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any

from app.models import Call, Lead

VALID_WORRIES = frozenset({"price", "time", "info", "visa"})


def crm_call_type(call_type: str) -> str:
    if call_type == "onboarding":
        return "Onboarding call"
    return "First call"


def normalize_worry(raw: str | None) -> str:
    if not raw:
        return ""
    val = raw.strip().lower()
    if val in VALID_WORRIES:
        return val
    if any(k in val for k in ("price", "cost", "fee", "money", "afford", "budget", "pay")):
        return "price"
    if any(k in val for k in ("time", "hour", "shift", "busy", "schedule", "work")):
        return "time"
    if any(k in val for k in ("visa", "sponsor", "permit", "relocat")):
        return "visa"
    if any(k in val for k in ("info", "question", "detail", "know", "curriculum")):
        return "info"
    return ""


def crm_duration_minutes(duration_seconds: int | None, outcome: str | None) -> int:
    if outcome == "No answer" or not duration_seconds or duration_seconds <= 0:
        return 0
    return math.ceil(duration_seconds / 60.0)


def crm_transcript(transcript: list[dict[str, Any]] | None) -> list[list[str]]:
    if not transcript:
        return []
    lines: list[list[str]] = []
    for item in transcript:
        if not isinstance(item, dict):
            continue
        speaker_raw = str(item.get("speaker") or "").strip().lower()
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        if speaker_raw in {"agent", "amdari", "assistant", "tobi", "ai"}:
            speaker = "Amdari"
        elif speaker_raw in {"system", ""}:
            speaker = ""
        else:
            speaker = "Prospect"
        lines.append([speaker, text])
    return lines


def _iso_ms_utc(dt: datetime | None) -> str:
    val = dt or datetime.now(UTC)
    if val.tzinfo is None:
        val = val.replace(tzinfo=UTC)
    else:
        val = val.astimezone(UTC)
    return val.strftime("%Y-%m-%dT%H:%M:%S.") + f"{val.microsecond // 1000:03d}Z"


def build_crm_call_completed(call: Call, lead: Lead) -> dict[str, Any]:
    """Convert internal Call + Lead into the exact flat §6 CRM call.completed payload."""
    called_at = call.ended_at or call.started_at or call.updated_at or datetime.now(UTC)
    return {
        "event": "call.completed",
        "event_id": f"call-completed-{call.id}",
        "callId": str(call.id),
        "leadId": lead.external_id,
        "email": lead.email or "",
        "phone": lead.phone_e164 or "",
        "callType": crm_call_type(call.type),
        "attempt": call.attempt,
        "outcome": call.outcome or "",
        "summary": call.summary or "",
        "worry": normalize_worry(call.main_concern),
        "duration": crm_duration_minutes(call.duration_seconds, call.outcome),
        "calledAt": _iso_ms_utc(called_at),
        "doNotCall": bool(call.do_not_call),
        "callbackAt": call.callback_at or None,
        "hasRecording": bool(call.recording_url),
        "transcript": crm_transcript(call.transcript),
    }
