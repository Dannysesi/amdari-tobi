from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.schemas import (
    CrmFollowupDoneEvent,
    CrmLeadCreatedEvent,
    CrmLeadDncEvent,
    CrmPaymentConfirmedEvent,
)
from app.security import verify_signed_request
from app.services.intake import (
    ingest_crm_do_not_call,
    ingest_crm_followup_done,
    ingest_lead_created,
    ingest_payment_confirmed,
)

router = APIRouter(prefix="/v1/webhooks", tags=["crm"])
logger = logging.getLogger(__name__)


async def _verify_crm_signature(request: Request) -> bytes:
    settings = get_settings()
    raw_body = await request.body()
    ok, reason = verify_signed_request(
        secret=settings.crm_inbound_secret,
        timestamp_header=request.headers.get("X-Timestamp"),
        signature_header=request.headers.get("X-Signature"),
        raw_body=raw_body,
    )
    if not ok:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=reason)
    return raw_body


@router.post("/crm")
async def crm_webhook(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    raw_body = await _verify_crm_signature(request)
    try:
        envelope = json.loads(raw_body.decode("utf-8"))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid JSON body",
        ) from exc

    if not isinstance(envelope, dict) or not envelope.get("event"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Missing required field: event",
        )

    event_type = str(envelope["event"]).strip()

    try:
        if event_type == "lead.created":
            parsed = CrmLeadCreatedEvent.model_validate(envelope)
            res = ingest_lead_created(db, parsed)
            code = status.HTTP_200_OK if res.deduplicated else status.HTTP_202_ACCEPTED
            return JSONResponse(status_code=code, content=res.model_dump(mode="json"))

        if event_type == "payment.confirmed":
            parsed_pay = CrmPaymentConfirmedEvent.model_validate(envelope)
            res = ingest_payment_confirmed(db, parsed_pay)
            code = status.HTTP_200_OK if res.deduplicated else status.HTTP_202_ACCEPTED
            return JSONResponse(status_code=code, content=res.model_dump(mode="json"))

        if event_type == "followup.done":
            parsed_fu = CrmFollowupDoneEvent.model_validate(envelope)
            code, content = ingest_crm_followup_done(db, parsed_fu)
            return JSONResponse(status_code=code, content=content)

        if event_type == "lead.do_not_call":
            parsed_dnc = CrmLeadDncEvent.model_validate(envelope)
            code, content = ingest_crm_do_not_call(db, parsed_dnc)
            return JSONResponse(status_code=code, content=content)
    except (ValidationError, ValueError) as exc:
        if isinstance(exc, ValidationError):
            detail = exc.errors()
            err_fields = [
                f"{'.'.join(str(p) for p in err.get('loc', ()))}:{err.get('type')}"
                for err in detail
            ]
            logger.warning("Rejected CRM webhook %s (422): %s", event_type, err_fields)
        else:
            detail = str(exc)
            logger.warning("Rejected CRM webhook %s (422): %s", event_type, detail)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=detail,
        ) from exc

    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail=f"Unsupported event type: {event_type}",
    )
