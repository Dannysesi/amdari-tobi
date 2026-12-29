from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Call, Event, Lead, Payment
from app.schemas import (
    CrmFollowupDoneEvent,
    CrmLeadCreatedEvent,
    CrmLeadDncEvent,
    CrmLeadObject,
    CrmPaymentConfirmedEvent,
    IntakeResponse,
)
from app.security import mask_phone
from app.services.eligibility import can_call, get_or_create_settings
from app.services.outcomes import (
    cancel_queued_for_lead,
    clean_form_name,
    suppress_and_cancel_queued,
)
from app.services.scheduling import parse_phone

DUPLICATE_RESULT = "Received again. Ignored, already handled"


def _to_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)


def _upsert_lead(db: Session, payload: CrmLeadObject) -> Lead:
    parsed = parse_phone(payload.phone, payload.country)
    lead = db.query(Lead).filter(Lead.external_id == payload.leadId).first()
    if lead is None:
        lead = Lead(external_id=payload.leadId, first_name=payload.firstName.strip())
        db.add(lead)

    region = parsed.region
    if not parsed.country and payload.region:
        raw_reg = payload.region.strip().upper()
        if raw_reg in {"EU", "NA", "OTHER"}:
            region = raw_reg

    lead.first_name = payload.firstName.strip()
    lead.last_name = payload.lastName.strip() if payload.lastName else None
    lead.phone_e164 = parsed.e164
    lead.email = payload.email.strip() if payload.email else None
    lead.country = parsed.country
    lead.region = region
    lead.timezones = parsed.timezones
    lead.programme = payload.path.strip() if payload.path else None
    lead.source = payload.src.strip() if payload.src else None
    lead.form_name = clean_form_name(payload.formName or payload.src)
    lead.crm_created_at = _to_utc(payload.submittedAt or payload.eligibleAt)
    lead.eligible_at = _to_utc(payload.eligibleAt or payload.submittedAt)
    lead.held = bool(payload.held)
    # Strict rule: call ONLY when noConsent is explicitly false. Missing/empty/true => False.
    lead.consent = payload.noConsent is False
    lead.consent_wording = payload.consentWording
    lead.consent_at = _to_utc(payload.consentAt)
    lead.consent_source = payload.consentSource
    db.flush()
    return lead


def _safe_event_payload(lead: CrmLeadObject, *, extra: dict | None = None) -> dict:
    data: dict = {
        "leadId": lead.leadId,
        "masked_phone": mask_phone(lead.phone),
        "country": lead.country,
        "region": lead.region,
        "path": lead.path,
        "src": lead.src,
        "formName": lead.formName,
        "held": lead.held,
        "consent": lead.noConsent is False,
    }
    if extra:
        data.update(extra)
    return data


def _log_duplicate_event(
    db: Session,
    *,
    direction: str,
    name: str,
    person: str | None,
) -> None:
    db.add(
        Event(
            direction=direction,
            name=name,
            external_event_id=None,
            person=person,
            result=DUPLICATE_RESULT,
            is_problem=False,
        )
    )
    db.commit()


def _create_call_with_dedupe(
    db: Session,
    *,
    lead: Lead,
    call_type: str,
    dedupe_key: str,
    payment_id: uuid.UUID | None,
    direction: str,
    event_name: str,
    external_event_id: str,
    safe_payload: dict,
    now: datetime,
) -> IntakeResponse:
    settings_row = get_or_create_settings(db)
    person = f"{lead.first_name} {lead.last_name or ''}".strip()

    candidate = Call(
        lead_id=lead.id,
        payment_id=payment_id,
        type=call_type,
        attempt=1,
        dedupe_key=dedupe_key,
        status="queued",
        scheduled_at=now,
        created_at=now,
    )
    eligibility = can_call(db, candidate, lead, settings_row, now)
    if eligibility.decision == "blocked":
        candidate.status = "blocked"
        candidate.block_reason = eligibility.reason
        candidate.summary = eligibility.reason
        result_text = f"Not called. {eligibility.reason}"
        is_problem = True
    elif eligibility.decision == "wait":
        candidate.status = "queued"
        candidate.scheduled_at = eligibility.wait_until or now
        result_text = (
            "Saved until calls resume"
            if settings_row.paused
            else "Accepted (waiting for calling hours)"
        )
        is_problem = False
    else:
        result_text = "Accepted"
        is_problem = False

    try:
        with db.begin_nested():
            db.add(
                Event(
                    direction=direction,
                    name=event_name,
                    external_event_id=external_event_id,
                    person=person,
                    payload=safe_payload,
                    result=result_text,
                    is_problem=is_problem,
                )
            )
            db.add(candidate)
            db.flush()
    except IntegrityError:
        db.rollback()
        _log_duplicate_event(db, direction=direction, name=event_name, person=person)
        existing = db.query(Call).filter(Call.dedupe_key == dedupe_key).first()
        return IntakeResponse(
            call_id=existing.id if existing else None,
            status="ignored",
            deduplicated=True,
            reason=DUPLICATE_RESULT,
        )

    db.commit()
    return IntakeResponse(
        call_id=candidate.id,
        status=candidate.status,
        deduplicated=False,
        reason=candidate.block_reason,
    )


def ingest_lead_created(
    db: Session,
    event: CrmLeadCreatedEvent,
    *,
    now: datetime | None = None,
) -> IntakeResponse:
    current = _to_utc(now) or datetime.now(UTC)

    person = f"{event.lead.firstName} {event.lead.lastName or ''}".strip()
    if (
        db.query(Event.id)
        .filter(Event.external_event_id == event.event_id)
        .first()
        is not None
    ):
        _log_duplicate_event(db, direction="CRM → Calls", name="lead.created", person=person)
        return IntakeResponse(status="ignored", deduplicated=True, reason=DUPLICATE_RESULT)

    lead = _upsert_lead(db, event.lead)
    dedupe_key = (
        f"first:{lead.phone_e164}:1"
        if lead.phone_e164
        else f"first:invalid:{lead.external_id}:1"
    )
    return _create_call_with_dedupe(
        db,
        lead=lead,
        call_type="first_call",
        dedupe_key=dedupe_key,
        payment_id=None,
        direction="CRM → Calls",
        event_name="lead.created",
        external_event_id=event.event_id,
        safe_payload=_safe_event_payload(event.lead),
        now=current,
    )


def ingest_crm_followup_done(
    db: Session,
    event: CrmFollowupDoneEvent,
    *,
    now: datetime | None = None,
) -> tuple[int, dict[str, object]]:
    current = _to_utc(now) or datetime.now(UTC)
    if (
        db.query(Event.id)
        .filter(Event.external_event_id == event.event_id)
        .first()
        is not None
    ):
        _log_duplicate_event(db, direction="CRM → Calls", name="followup.done", person=None)
        return 200, {"status": "ignored", "deduplicated": True, "reason": DUPLICATE_RESULT}

    lead_ext_id = event.resolved_lead_id
    lead = db.query(Lead).filter(Lead.external_id == lead_ext_id).first()
    if lead is None:
        return 404, {"detail": f"Unknown leadId: {lead_ext_id}"}

    person = f"{lead.first_name} {lead.last_name or ''}".strip()
    advisor = (event.advisor or "crm").strip()
    updated = (
        db.query(Call)
        .filter(
            Call.lead_id == lead.id,
            Call.status == "done",
            Call.followed_up_at.is_(None),
        )
        .update(
            {"followed_up_at": current, "followed_up_by": advisor},
            synchronize_session=False,
        )
    )
    cancelled = cancel_queued_for_lead(db, lead.id, "Advisor followed up")
    db.add(
        Event(
            direction="CRM → Calls",
            name="followup.done",
            external_event_id=event.event_id,
            person=person,
            payload={"leadId": lead_ext_id, "advisor": advisor},
            result="Advisor followed up",
            is_problem=False,
        )
    )
    db.commit()
    return 202, {"status": "accepted", "updated": updated, "cancelled_calls": cancelled}


def ingest_crm_do_not_call(
    db: Session,
    event: CrmLeadDncEvent,
    *,
    now: datetime | None = None,
) -> tuple[int, dict[str, object]]:
    _ = _to_utc(now) or datetime.now(UTC)
    if (
        db.query(Event.id)
        .filter(Event.external_event_id == event.event_id)
        .first()
        is not None
    ):
        _log_duplicate_event(db, direction="CRM → Calls", name="lead.do_not_call", person=None)
        return 200, {"status": "ignored", "deduplicated": True, "reason": DUPLICATE_RESULT}

    lead_ext_id = event.resolved_lead_id
    lead = db.query(Lead).filter(Lead.external_id == lead_ext_id).first()
    if lead is None:
        return 404, {"detail": f"Unknown leadId: {lead_ext_id}"}

    person = f"{lead.first_name} {lead.last_name or ''}".strip()
    if lead.phone_e164:
        suppress_and_cancel_queued(db, lead.phone_e164, "Opted out in CRM")
    else:
        db.query(Call).filter(Call.lead_id == lead.id, Call.status == "queued").update(
            {"status": "cancelled", "summary": "Cancelled: Opted out in CRM"},
            synchronize_session=False,
        )

    db.add(
        Event(
            direction="CRM → Calls",
            name="lead.do_not_call",
            external_event_id=event.event_id,
            person=person,
            payload={"leadId": lead_ext_id},
            result="Added to do not call list",
            is_problem=False,
        )
    )
    db.commit()
    return 202, {"status": "accepted"}


def ingest_payment_confirmed(
    db: Session,
    event: CrmPaymentConfirmedEvent,
    *,
    now: datetime | None = None,
) -> IntakeResponse:
    current = _to_utc(now) or datetime.now(UTC)

    person = f"{event.lead.firstName} {event.lead.lastName or ''}".strip()
    if (
        db.query(Event.id)
        .filter(Event.external_event_id == event.event_id)
        .first()
        is not None
    ):
        _log_duplicate_event(
            db, direction="CRM → Calls", name="payment.confirmed", person=person
        )
        return IntakeResponse(status="ignored", deduplicated=True, reason=DUPLICATE_RESULT)

    lead = _upsert_lead(db, event.lead)
    payment_status = event.payment.status.strip().lower()
    if payment_status != "successful":
        db.add(
            Event(
                direction="CRM → Calls",
                name="payment.confirmed",
                external_event_id=event.event_id,
                person=person,
                payload=_safe_event_payload(
                    event.lead,
                    extra={"payment_id": event.payment.payment_id, "status": payment_status},
                ),
                result=f"Ignored payment status: {payment_status}",
                is_problem=False,
            )
        )
        db.commit()
        return IntakeResponse(
            status="ignored",
            deduplicated=False,
            reason=f"Payment status is {payment_status}",
        )

    payment = db.query(Payment).filter(Payment.payment_id == event.payment.payment_id).first()
    if payment is None:
        payment = Payment(
            payment_id=event.payment.payment_id,
            lead_id=lead.id,
            programme=lead.programme,
            amount_minor=event.payment.amount_minor,
            currency=event.payment.currency.upper(),
            status=payment_status,
            paid_at=_to_utc(event.payment.paid_at),
        )
        db.add(payment)
        db.flush()

    # Payment arrival cancels queued first calls and callbacks for that phone number.
    if lead.phone_e164:
        same_phone_lead_ids = [
            row[0] for row in db.query(Lead.id).filter(Lead.phone_e164 == lead.phone_e164).all()
        ]
        if same_phone_lead_ids:
            db.query(Call).filter(
                Call.lead_id.in_(same_phone_lead_ids),
                Call.status == "queued",
                Call.type.in_(("first_call", "callback")),
            ).update(
                {"status": "cancelled", "summary": "Cancelled: payment confirmed"},
                synchronize_session=False,
            )
    else:
        db.query(Call).filter(
            Call.lead_id == lead.id,
            Call.status == "queued",
            Call.type.in_(("first_call", "callback")),
        ).update(
            {"status": "cancelled", "summary": "Cancelled: payment confirmed"},
            synchronize_session=False,
        )

    dedupe_key = f"onboarding:{payment.payment_id}:1"
    return _create_call_with_dedupe(
        db,
        lead=lead,
        call_type="onboarding",
        dedupe_key=dedupe_key,
        payment_id=payment.id,
        direction="CRM → Calls",
        event_name="payment.confirmed",
        external_event_id=event.event_id,
        safe_payload=_safe_event_payload(
            event.lead,
            extra={"payment_id": payment.payment_id, "status": payment_status},
        ),
        now=current,
    )
