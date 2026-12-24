from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.schemas import LeadCreatedEvent, PaymentConfirmedEvent
from app.security import verify_signed_request
from app.services.intake import ingest_lead_created, ingest_payment_confirmed

router = APIRouter(prefix="/v1/events", tags=["events"])


async def _verify_body(request: Request, secret: str) -> bytes:
    raw_body = await request.body()
    ok, reason = verify_signed_request(
        secret=secret,
        timestamp_header=request.headers.get("X-Timestamp"),
        signature_header=request.headers.get("X-Signature"),
        raw_body=raw_body,
    )
    if not ok:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=reason)
    return raw_body


@router.post("/lead-created")
async def lead_created(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    settings = get_settings()
    raw_body = await _verify_body(request, settings.apex_signing_secret)
    try:
        payload = LeadCreatedEvent.model_validate_json(raw_body)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=exc.errors(),
        ) from exc

    result = ingest_lead_created(db, payload)
    code = status.HTTP_200_OK if result.deduplicated else status.HTTP_202_ACCEPTED
    return JSONResponse(status_code=code, content=result.model_dump(mode="json"))


@router.post("/payment-confirmed")
async def payment_confirmed(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    settings = get_settings()
    raw_body = await _verify_body(request, settings.payments_signing_secret)
    try:
        payload = PaymentConfirmedEvent.model_validate_json(raw_body)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=exc.errors(),
        ) from exc

    result = ingest_payment_confirmed(db, payload)
    code = status.HTTP_200_OK if result.deduplicated else status.HTTP_202_ACCEPTED
    return JSONResponse(status_code=code, content=result.model_dump(mode="json"))
