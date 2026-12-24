from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.constants import OUTBOX_STATUSES
from app.db import get_db
from app.models import Call, Event, Lead
from app.schemas import FollowupsSyncRequest, OutboxAckRequest, OutboxItem
from app.security import verify_signed_request
from app.services.outcomes import cancel_queued_for_lead, next_step_for_call

router = APIRouter(prefix="/v1/crm", tags=["crm"])


async def _verify_apex_signature(request: Request) -> bytes:
    settings = get_settings()
    raw_body = await request.body()
    ok, reason = verify_signed_request(
        secret=settings.apex_signing_secret,
        timestamp_header=request.headers.get("X-Timestamp"),
        signature_header=request.headers.get("X-Signature"),
        raw_body=raw_body,
    )
    if not ok:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=reason)
    return raw_body


@router.get("/outbox", response_model=list[OutboxItem])
async def get_outbox(request: Request, db: Session = Depends(get_db)) -> list[OutboxItem]:
    await _verify_apex_signature(request)
    rows = (
        db.query(Call, Lead)
        .join(Lead, Lead.id == Call.lead_id)
        .filter(Call.status.in_(OUTBOX_STATUSES), Call.crm_synced_at.is_(None))
        .order_by(Call.updated_at.asc())
        .limit(50)
        .all()
    )
    return [
        OutboxItem(
            call_id=call.id,
            external_id=lead.external_id,
            status=call.status,
            outcome=call.outcome,
            summary=call.summary,
            next_step=next_step_for_call(call),
            call_time=call.ended_at or call.started_at or call.updated_at,
            block_reason=call.block_reason,
        )
        for call, lead in rows
    ]


@router.post("/outbox/ack")
async def ack_outbox(request: Request, db: Session = Depends(get_db)) -> dict[str, int]:
    raw_body = await _verify_apex_signature(request)
    try:
        payload = OutboxAckRequest.model_validate_json(raw_body)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=exc.errors(),
        ) from exc

    if not payload.call_ids:
        return {"acknowledged": 0}

    now = datetime.now(UTC)
    updated = (
        db.query(Call)
        .filter(Call.id.in_(payload.call_ids))
        .update({"crm_synced_at": now}, synchronize_session=False)
    )
    db.commit()
    return {"acknowledged": updated}


@router.post("/followups")
async def sync_followups(request: Request, db: Session = Depends(get_db)) -> dict[str, int]:
    raw_body = await _verify_apex_signature(request)
    try:
        payload = FollowupsSyncRequest.model_validate_json(raw_body)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=exc.errors(),
        ) from exc

    if not payload.external_ids:
        return {"updated": 0}

    now = datetime.now(UTC)
    leads = db.query(Lead).filter(Lead.external_id.in_(payload.external_ids)).all()
    total_updated = 0
    for lead in leads:
        updated = (
            db.query(Call)
            .filter(
                Call.lead_id == lead.id,
                Call.status == "done",
                Call.followed_up_at.is_(None),
            )
            .update(
                {"followed_up_at": now, "followed_up_by": "apex"},
                synchronize_session=False,
            )
        )
        cancelled = cancel_queued_for_lead(db, lead.id, "Advisor followed up")
        total_updated += updated
        if updated or cancelled:
            db.add(
                Event(
                    direction="CRM → Calls",
                    name="followup.done",
                    person=f"{lead.first_name} {lead.last_name or ''}".strip(),
                    result="Advisor followed up",
                    is_problem=False,
                )
            )
    db.commit()
    return {"updated": total_updated}
