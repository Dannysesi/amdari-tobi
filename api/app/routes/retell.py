from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import Call
from app.services.outcomes import apply_call_result, apply_call_started
from app.voice.base import VoiceCallSnapshot

router = APIRouter(prefix="/v1/webhooks", tags=["webhooks"])


def _verify_retell_signature(raw_body: bytes, signature: str | None, api_key: str) -> bool:
    """Verify X-Retell-Signature against the raw request body using the official Retell SDK."""
    if not api_key or not signature:
        return False
    try:
        from retell import Retell

        return bool(
            Retell(api_key=api_key).verify(
                raw_body.decode("utf-8"),
                api_key=api_key,
                signature=signature.strip(),
            )
        )
    except Exception:
        return False


def _parse_ts_ms(value: object) -> datetime | None:
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000.0, tz=UTC)
    return None


@router.post("/retell")
async def retell_webhook(request: Request, db: Session = Depends(get_db)) -> dict[str, object]:
    settings = get_settings()
    raw_body = await request.body()
    signature = request.headers.get("X-Retell-Signature")
    if not _verify_retell_signature(raw_body, signature, settings.retell_api_key):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid signature")

    try:
        data = json.loads(raw_body.decode("utf-8"))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON") from exc

    event_name = str(data.get("event") or "").strip()
    call_obj = data.get("call") or {}
    provider_call_id = str(call_obj.get("call_id") or "").strip()
    metadata = call_obj.get("metadata") or {}
    call_id_str = str(metadata.get("call_id") or "").strip()

    call: Call | None = None
    if call_id_str:
        try:
            call = db.get(Call, uuid.UUID(call_id_str))
        except ValueError:
            call = None
    if call is None and provider_call_id:
        call = db.query(Call).filter(Call.provider_call_id == provider_call_id).first()

    if call is None:
        return {"ok": True, "ignored": "call_not_found"}

    external_event_id = (
        f"retell:{event_name}:{provider_call_id}" if event_name and provider_call_id else None
    )

    if event_name == "call_started":
        apply_call_started(
            db,
            call,
            provider_call_id=provider_call_id or None,
            started_at=_parse_ts_ms(call_obj.get("start_timestamp")),
            external_event_id=external_event_id,
            direction="Retell → Calls",
        )
        db.commit()
        return {"ok": True}

    if event_name in {"call_ended", "call_analyzed"}:
        start_ts = _parse_ts_ms(call_obj.get("start_timestamp"))
        end_ts = _parse_ts_ms(call_obj.get("end_timestamp"))
        duration_s: int | None = None
        if isinstance(call_obj.get("duration_ms"), (int, float)):
            duration_s = max(0, int(round(call_obj["duration_ms"] / 1000.0)))
        elif start_ts and end_ts:
            duration_s = max(0, int(round((end_ts - start_ts).total_seconds())))

        raw_transcript = call_obj.get("transcript_object")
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

        analysis_raw = call_obj.get("call_analysis") or {}
        custom = analysis_raw.get("custom_analysis_data") or {}
        analysis = dict(custom) if isinstance(custom, dict) else {}
        if analysis_raw.get("call_summary") and "summary" not in analysis:
            analysis["summary"] = analysis_raw["call_summary"]
        if analysis_raw.get("in_voicemail") is not None:
            analysis["in_voicemail"] = bool(analysis_raw["in_voicemail"])

        call_cost = call_obj.get("call_cost") or {}
        combined_cost = call_cost.get("combined_cost")
        cost_usd = float(combined_cost) / 100.0 if isinstance(combined_cost, (int, float)) else None

        snapshot = VoiceCallSnapshot(
            provider_call_id=provider_call_id,
            status="ended",
            disconnection_reason=call_obj.get("disconnection_reason"),
            started_at=start_ts,
            ended_at=end_ts,
            duration_seconds=duration_s,
            cost_usd=cost_usd,
            transcript=transcript,
            recording_url=call_obj.get("recording_url"),
            analysis=analysis,
        )
        apply_call_result(
            db,
            call,
            snapshot,
            event_name=event_name,
            external_event_id=external_event_id,
            direction="Retell → Calls",
            finalize_if_missing_analysis=(event_name == "call_analyzed"),
        )
        db.commit()
        return {"ok": True}

    return {"ok": True, "ignored": event_name}
