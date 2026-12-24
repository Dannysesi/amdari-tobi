from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import or_
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.constants import (
    CRM_ANALYSIS_WAIT_MINUTES,
    CRM_RETRY_DELAYS_MINUTES,
    CRM_SYNC_STATUSES,
)
from app.models import Call, Event, Lead
from app.security import compute_signature
from app.services.outcomes import next_step_for_call

logger = logging.getLogger(__name__)

MAX_CRM_ATTEMPTS = len(CRM_RETRY_DELAYS_MINUTES) + 1  # initial send + 5 retries


def _iso_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    val = dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
    return val.strftime("%Y-%m-%dT%H:%M:%SZ")


def build_call_completed_payload(
    call: Call,
    lead: Lead,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    occurred = now or call.ended_at or call.updated_at or datetime.now(UTC)
    base_url = settings.dashboard_url.rstrip("/")
    dashboard_url = f"{base_url}/calls?id={call.id}" if base_url else f"/calls?id={call.id}"

    return {
        "event": "call.completed",
        "event_id": f"call-completed-{call.id}",
        "occurred_at": _iso_utc(occurred),
        "external_id": lead.external_id,
        "call": {
            "id": str(call.id),
            "type": call.type,
            "attempt": call.attempt,
            "status": call.status,
            "outcome": call.outcome if call.status == "done" else None,
            "summary": call.summary,
            "main_concern": call.main_concern,
            "wants_booking_link": call.wants_booking_link,
            "next_step": next_step_for_call(call),
            "callback_at": call.callback_at,
            "do_not_call": bool(call.do_not_call),
            "block_reason": call.block_reason,
            "started_at": _iso_utc(call.started_at),
            "duration_seconds": call.duration_seconds,
            "dashboard_url": dashboard_url,
        },
    }


def _ready_for_crm(call: Call, now: datetime) -> bool:
    if call.status == "done" and call.analysis_received_at is None:
        ref = call.ended_at or call.updated_at or call.created_at
        if ref is not None:
            ref_utc = ref.astimezone(UTC) if ref.tzinfo else ref.replace(tzinfo=UTC)
            if (now - ref_utc) < timedelta(minutes=CRM_ANALYSIS_WAIT_MINUTES):
                return False
    return True


def _post_signed(
    url: str,
    secret: str,
    body_bytes: bytes,
    *,
    client: httpx.Client | None = None,
    now_ts: float | None = None,
) -> tuple[bool, str]:
    ts = str(int(time.time() if now_ts is None else now_ts))
    sig = compute_signature(secret, ts, body_bytes)
    headers = {
        "Content-Type": "application/json",
        "X-Timestamp": ts,
        "X-Signature": sig,
    }
    try:
        if client is not None:
            resp = client.post(url, content=body_bytes, headers=headers, timeout=10.0)
        else:
            with httpx.Client(timeout=10.0) as tmp:
                resp = tmp.post(url, content=body_bytes, headers=headers)
    except Exception as exc:
        return False, f"Network error: {type(exc).__name__}"

    if 200 <= resp.status_code < 300:
        return True, f"HTTP {resp.status_code}"
    return False, f"HTTP {resp.status_code}"


def _record_delivery_failure(
    db: Session,
    call: Call,
    person: str,
    error: str,
    now: datetime,
) -> None:
    attempts = (call.crm_attempts or 0) + 1
    call.crm_attempts = attempts
    call.crm_last_error = error
    if attempts < MAX_CRM_ATTEMPTS:
        delay_minutes = CRM_RETRY_DELAYS_MINUTES[attempts - 1]
        call.crm_next_try_at = now + timedelta(minutes=delay_minutes)
        logger.warning(
            "CRM delivery failed for call %s (attempt %d/%d): %s; retrying in %dm",
            call.id,
            attempts,
            MAX_CRM_ATTEMPTS,
            error,
            delay_minutes,
        )
    else:
        call.crm_next_try_at = None
        db.add(
            Event(
                direction="Calls → CRM",
                name="call.completed",
                person=person,
                result=f"CRM delivery failed after {attempts} attempts ({error})",
                is_problem=True,
            )
        )


def run_crm_sync_tick(
    session_factory: sessionmaker[Session],
    settings: Settings,
    *,
    now: datetime | None = None,
    http_client: httpx.Client | None = None,
    batch_size: int = 20,
) -> int:
    """Deliver pending call.completed webhooks to the CRM.

    Returns the number of calls successfully delivered in this tick.
    Never raises, so CRM problems never delay or stop phone calls.
    """
    url = settings.crm_webhook_url.strip()
    secret = settings.crm_outbound_secret.strip()
    if not url or not secret:
        return 0

    current = now.astimezone(UTC) if now and now.tzinfo else (now or datetime.now(UTC))
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)

    jobs: list[tuple[object, str, bytes]] = []
    try:
        with session_factory() as db:
            rows = (
                db.query(Call, Lead)
                .join(Lead, Lead.id == Call.lead_id)
                .filter(
                    Call.status.in_(CRM_SYNC_STATUSES),
                    Call.type != "browser_test",
                    Call.crm_synced_at.is_(None),
                    Call.crm_attempts < MAX_CRM_ATTEMPTS,
                    or_(Call.crm_next_try_at.is_(None), Call.crm_next_try_at <= current),
                )
                .order_by(Call.updated_at.asc())
                .limit(batch_size)
                .all()
            )
            for call, lead in rows:
                if not _ready_for_crm(call, current):
                    continue
                payload = build_call_completed_payload(call, lead, settings, now=current)
                body_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")
                person = f"{lead.first_name} {lead.last_name or ''}".strip()
                jobs.append((call.id, person, body_bytes))
    except Exception:
        logger.exception("Failed to query pending CRM deliveries")
        return 0

    delivered = 0
    for call_id, person, body_bytes in jobs:
        ok, detail = _post_signed(
            url,
            secret,
            body_bytes,
            client=http_client,
            now_ts=current.timestamp(),
        )
        try:
            with session_factory() as db:
                call = db.get(Call, call_id)
                if call is None or call.crm_synced_at is not None:
                    continue
                if ok:
                    call.crm_attempts = (call.crm_attempts or 0) + 1
                    call.crm_synced_at = current
                    call.crm_next_try_at = None
                    call.crm_last_error = None
                    db.add(
                        Event(
                            direction="Calls → CRM",
                            name="call.completed",
                            person=person,
                            result=f"Delivered ({detail})",
                            is_problem=False,
                        )
                    )
                    delivered += 1
                else:
                    _record_delivery_failure(db, call, person, detail, current)
                db.commit()
        except Exception:
            logger.exception("Failed to record CRM delivery state for call %s", call_id)

    return delivered
