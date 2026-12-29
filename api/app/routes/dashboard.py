from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.constants import CRM_SYNC_STATUSES, FIRST_CALL_OUTCOMES, FOLLOWUP_PRIORITY_ORDER
from app.db import get_db
from app.models import Call, Event, Lead
from app.schemas import (
    CallDetailOut,
    CallSummaryOut,
    CrmLeadCreatedEvent,
    CrmLeadObject,
    CrmPaymentConfirmedEvent,
    DemoLeadRequest,
    PauseRequest,
    PaymentPayload,
    SettingsUpdate,
)
from app.security import verify_internal_api_key
from app.services.eligibility import get_or_create_settings
from app.services.intake import ingest_lead_created, ingest_payment_confirmed
from app.services.outcomes import (
    build_dynamic_variables,
    cancel_queued_for_lead,
    clean_form_name,
    next_step_for_call,
)
from app.voice.retell import RetellVoiceProvider

PAGE_SIZE = 50


def require_internal_auth(request: Request) -> str:
    settings = get_settings()
    provided = request.headers.get("X-Internal-Api-Key") or ""
    if not verify_internal_api_key(settings.internal_api_key, provided):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")
    return (request.headers.get("X-User-Email") or "system").strip()


router = APIRouter(
    prefix="/internal",
    tags=["dashboard"],
    dependencies=[Depends(require_internal_auth)],
)


def _to_summary(call: Call, lead: Lead) -> CallSummaryOut:
    return CallSummaryOut(
        id=call.id,
        lead_id=lead.id,
        external_id=lead.external_id,
        lead_name=f"{lead.first_name} {lead.last_name or ''}".strip(),
        phone_e164=lead.phone_e164,
        email=lead.email,
        country=lead.country,
        region=lead.region,
        programme=lead.programme,
        source=lead.source,
        type=call.type,
        attempt=call.attempt,
        status=call.status,
        scheduled_at=call.scheduled_at,
        started_at=call.started_at,
        ended_at=call.ended_at,
        block_reason=call.block_reason,
        outcome=call.outcome,
        summary=call.summary,
        main_concern=call.main_concern,
        start_timeline=call.start_timeline,
        next_step=next_step_for_call(call),
        duration_seconds=call.duration_seconds,
        cost_usd=float(call.cost_usd) if call.cost_usd is not None else None,
        followed_up_at=call.followed_up_at,
        followed_up_by=call.followed_up_by,
        crm_synced_at=call.crm_synced_at,
        crm_attempts=call.crm_attempts,
        crm_last_error=call.crm_last_error,
    )


def _build_health(db: Session) -> dict[str, object]:
    settings = get_settings()
    settings_row = get_or_create_settings(db)
    now = datetime.now(UTC)
    db_ok = True
    try:
        db.execute(text("SELECT 1"))
    except Exception:
        db_ok = False

    last_crm_in = (
        db.query(Event.created_at)
        .filter(Event.direction == "CRM → Calls")
        .order_by(Event.created_at.desc())
        .first()
    )
    last_crm_out = (
        db.query(Call.crm_synced_at)
        .filter(Call.crm_synced_at.is_not(None))
        .order_by(Call.crm_synced_at.desc())
        .first()
    )
    crm_pending = (
        db.query(Call.id)
        .filter(
            Call.status.in_(CRM_SYNC_STATUSES),
            Call.type != "browser_test",
            Call.crm_synced_at.is_(None),
        )
        .count()
    )
    crm_configured = bool(settings.crm_webhook_url.strip())
    last_payment = (
        db.query(Event.created_at)
        .filter(Event.name == "payment.confirmed")
        .order_by(Event.created_at.desc())
        .first()
    )
    last_retell = (
        db.query(Event.created_at)
        .filter(Event.direction == "Retell → Calls")
        .order_by(Event.created_at.desc())
        .first()
    )
    heartbeat = settings_row.worker_heartbeat_at
    worker_ok = bool(heartbeat and (now - heartbeat) <= timedelta(seconds=60))

    return {
        "call_mode": settings.call_mode,
        "paused": settings_row.paused,
        "pause_reason": settings_row.pause_reason,
        "database": {"ok": db_ok},
        "worker": {
            "ok": worker_ok,
            "last_heartbeat_at": heartbeat.isoformat() if heartbeat else None,
        },
        "crm_inbound": {
            "last_event_at": last_crm_in[0].isoformat() if last_crm_in else None,
        },
        "crm_outbound": {
            "configured": crm_configured,
            "status": "connected" if crm_configured and last_crm_out else (
                "waiting" if crm_configured else "not_connected"
            ),
            "last_delivered_at": last_crm_out[0].isoformat() if last_crm_out else None,
            "pending_count": crm_pending,
        },
        "payments": {
            "last_event_at": last_payment[0].isoformat() if last_payment else None,
        },
        "retell": {
            "last_event_at": last_retell[0].isoformat() if last_retell else None,
        },
    }


@router.get("/overview")
def overview(db: Session = Depends(get_db)) -> dict[str, object]:
    now = datetime.now(UTC)
    since = now - timedelta(days=7)
    done_calls = (
        db.query(Call)
        .filter(
            Call.status == "done",
            Call.type != "browser_test",
            Call.ended_at >= since,
        )
        .all()
    )
    connected = [c for c in done_calls if c.outcome not in {"No answer", "Wrong number", None}]
    first_calls = [c for c in done_calls if c.type != "onboarding"]
    total_seconds = sum((c.duration_seconds or 0) for c in connected)
    total_cost = sum((float(c.cost_usd) for c in done_calls if c.cost_usd is not None), 0.0)
    followups_waiting = sum(
        1
        for c in first_calls
        if c.followed_up_at is None and c.outcome not in {"Not interested", None}
    )
    interested = sum(
        1 for c in first_calls if c.outcome in {"Interested", "Highly interested"}
    )
    asked_person = sum(1 for c in first_calls if c.outcome == "Asked for a person")

    outcome_counts = {o: sum(1 for c in first_calls if c.outcome == o) for o in FIRST_CALL_OUTCOMES}
    queue_count = (
        db.query(Call.id)
        .filter(Call.status.in_(("queued", "dialing", "in_call")))
        .count()
    )
    settings_row = get_or_create_settings(db)
    settings = get_settings()

    return {
        "call_mode": settings.call_mode,
        "paused": settings_row.paused,
        "pause_reason": settings_row.pause_reason,
        "queue_count": queue_count,
        "kpis": {
            "calls_made": len(done_calls),
            "connected_count": len(connected),
            "connected_pct": (
                round(len(connected) / len(done_calls) * 100) if done_calls else None
            ),
            "interested_count": interested,
            "asked_person_count": asked_person,
            "avg_connected_minutes": (
                round((total_seconds / 60.0) / len(connected), 1) if connected else None
            ),
            "followups_waiting": followups_waiting,
            "cost_per_call_usd": round(total_cost / len(done_calls), 2) if done_calls else None,
            "cost_per_connected_usd": round(total_cost / len(connected), 2) if connected else None,
        },
        "outcomes": [
            {"outcome": name, "count": outcome_counts[name]} for name in FIRST_CALL_OUTCOMES
        ],
        "health": _build_health(db),
    }


@router.get("/calls")
def list_calls(
    outcome: str | None = None,
    page: int = Query(default=1, ge=1),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    query = (
        db.query(Call, Lead)
        .join(Lead, Lead.id == Call.lead_id)
        .filter(Call.status == "done", Call.type.notin_(("onboarding", "browser_test")))
    )
    if outcome:
        query = query.filter(Call.outcome == outcome)
    total = query.count()
    rows = (
        query.order_by(Call.ended_at.desc().nullslast(), Call.created_at.desc())
        .offset((page - 1) * PAGE_SIZE)
        .limit(PAGE_SIZE)
        .all()
    )
    return {
        "page": page,
        "page_size": PAGE_SIZE,
        "total": total,
        "items": [_to_summary(c, lead).model_dump(mode="json") for c, lead in rows],
    }


@router.get("/calls/{call_id}", response_model=CallDetailOut)
def get_call_detail(call_id: uuid.UUID, db: Session = Depends(get_db)) -> CallDetailOut:
    row = (
        db.query(Call, Lead)
        .join(Lead, Lead.id == Call.lead_id)
        .filter(Call.id == call_id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Call not found")
    call, lead = row
    base = _to_summary(call, lead)
    return CallDetailOut(
        **base.model_dump(),
        transcript=call.transcript,
        has_recording=bool(call.recording_url),
        disconnection_reason=call.disconnection_reason,
        provider_call_id=call.provider_call_id,
        wants_booking_link=call.wants_booking_link,
        callback_at=call.callback_at,
        do_not_call=call.do_not_call,
    )


@router.get("/calls/{call_id}/recording")
async def stream_call_recording(
    call_id: uuid.UUID, db: Session = Depends(get_db)
) -> StreamingResponse:
    call = db.get(Call, call_id)
    if call is None or not call.recording_url:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No recording available")

    client = httpx.AsyncClient(timeout=30.0)
    try:
        upstream_req = client.build_request("GET", call.recording_url)
        upstream_resp = await client.send(upstream_req, stream=True)
    except Exception as exc:
        await client.aclose()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail="Recording unavailable"
        ) from exc

    if upstream_resp.status_code >= 400:
        await upstream_resp.aclose()
        await client.aclose()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail="Recording unavailable"
        )

    content_type = upstream_resp.headers.get("content-type", "audio/mpeg")

    async def _iter():
        try:
            async for chunk in upstream_resp.aiter_bytes():
                yield chunk
        finally:
            await upstream_resp.aclose()
            await client.aclose()

    return StreamingResponse(
        _iter(),
        media_type=content_type,
        headers={"Cache-Control": "private, no-store"},
    )


@router.get("/followups")
def list_followups(
    page: int = Query(default=1, ge=1),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    rows = (
        db.query(Call, Lead)
        .join(Lead, Lead.id == Call.lead_id)
        .filter(
            Call.status == "done",
            Call.type.notin_(("onboarding", "browser_test")),
            Call.outcome != "Not interested",
        )
        .all()
    )

    def _sort_key(item: tuple[Call, Lead]) -> tuple[int, int, float]:
        call = item[0]
        followed = 1 if call.followed_up_at else 0
        try:
            prio = FOLLOWUP_PRIORITY_ORDER.index(call.outcome or "")
        except ValueError:
            prio = len(FOLLOWUP_PRIORITY_ORDER)
        ts = -(call.ended_at or call.created_at).timestamp()
        return (followed, prio, ts)

    rows.sort(key=_sort_key)
    total = len(rows)
    sliced = rows[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]
    return {
        "page": page,
        "page_size": PAGE_SIZE,
        "total": total,
        "items": [_to_summary(c, lead).model_dump(mode="json") for c, lead in sliced],
    }


@router.get("/onboarding")
def list_onboarding(
    page: int = Query(default=1, ge=1),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    query = (
        db.query(Call, Lead)
        .join(Lead, Lead.id == Call.lead_id)
        .filter(Call.status == "done", Call.type == "onboarding")
    )
    total = query.count()
    rows = (
        query.order_by(Call.ended_at.desc().nullslast(), Call.created_at.desc())
        .offset((page - 1) * PAGE_SIZE)
        .limit(PAGE_SIZE)
        .all()
    )
    return {
        "page": page,
        "page_size": PAGE_SIZE,
        "total": total,
        "items": [_to_summary(c, lead).model_dump(mode="json") for c, lead in rows],
    }


@router.get("/queue")
def list_queue(db: Session = Depends(get_db)) -> dict[str, object]:
    settings_row = get_or_create_settings(db)
    active = (
        db.query(Call, Lead)
        .join(Lead, Lead.id == Call.lead_id)
        .filter(Call.status.in_(("dialing", "in_call", "queued", "needs_review")))
        .order_by(Call.scheduled_at.asc(), Call.created_at.asc())
        .limit(200)
        .all()
    )
    blocked = (
        db.query(Call, Lead)
        .join(Lead, Lead.id == Call.lead_id)
        .filter(Call.status.in_(("blocked", "failed")))
        .order_by(Call.created_at.desc())
        .limit(50)
        .all()
    )
    return {
        "paused": settings_row.paused,
        "max_lines": settings_row.max_lines,
        "active": [_to_summary(c, lead).model_dump(mode="json") for c, lead in active],
        "blocked": [_to_summary(c, lead).model_dump(mode="json") for c, lead in blocked],
    }


@router.get("/events")
def list_events(
    page: int = Query(default=1, ge=1),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    query = db.query(Event)
    total = query.count()
    rows = (
        query.order_by(Event.created_at.desc())
        .offset((page - 1) * PAGE_SIZE)
        .limit(PAGE_SIZE)
        .all()
    )
    return {
        "page": page,
        "page_size": PAGE_SIZE,
        "total": total,
        "items": [
            {
                "id": str(e.id),
                "direction": e.direction,
                "name": e.name,
                "person": e.person,
                "result": e.result,
                "is_problem": e.is_problem,
                "created_at": e.created_at.isoformat(),
            }
            for e in rows
        ],
    }


@router.get("/settings")
def get_settings_endpoint(db: Session = Depends(get_db)) -> dict[str, object]:
    row = get_or_create_settings(db)
    db.commit()
    app_settings = get_settings()
    return {
        "call_mode": app_settings.call_mode,
        "paused": row.paused,
        "pause_reason": row.pause_reason,
        "max_lines": row.max_lines,
        "eu_start": row.eu_start.strftime("%H:%M"),
        "eu_end": row.eu_end.strftime("%H:%M"),
        "na_start": row.na_start.strftime("%H:%M"),
        "na_end": row.na_end.strftime("%H:%M"),
        "enabled_countries": row.enabled_countries,
        "max_attempts": row.max_attempts,
        "phone_rates": row.phone_rates,
        "opening_line": row.opening_line,
        "programme_info": row.programme_info or {},
        "upcoming_sessions": row.upcoming_sessions or [],
    }


@router.put("/settings")
def update_settings_endpoint(
    payload: SettingsUpdate,
    user_email: str = Depends(require_internal_auth),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    row = get_or_create_settings(db)
    for field_name in (
        "max_lines",
        "eu_start",
        "eu_end",
        "na_start",
        "na_end",
        "enabled_countries",
        "max_attempts",
        "phone_rates",
        "opening_line",
        "programme_info",
        "upcoming_sessions",
    ):
        val = getattr(payload, field_name)
        if val is not None:
            if field_name == "upcoming_sessions":
                val = [item.model_dump(exclude_none=True) for item in val]
            setattr(row, field_name, val)

    db.add(
        Event(
            direction="Calls",
            name="settings.updated",
            person=user_email,
            result="Updated calling rules",
            is_problem=False,
        )
    )
    db.commit()
    return get_settings_endpoint(db)


@router.get("/health")
def health(db: Session = Depends(get_db)) -> dict[str, object]:
    return _build_health(db)


@router.post("/calls/{call_id}/follow-up")
def mark_follow_up(
    call_id: uuid.UUID,
    user_email: str = Depends(require_internal_auth),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    call = db.get(Call, call_id)
    if call is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Call not found")
    lead = db.get(Lead, call.lead_id)
    now = datetime.now(UTC)
    call.followed_up_at = now
    call.followed_up_by = user_email
    cancelled = cancel_queued_for_lead(db, call.lead_id, "Advisor followed up")
    db.add(
        Event(
            direction="CRM → Calls",
            name="followup.done",
            person=f"{lead.first_name} {lead.last_name or ''}".strip() if lead else None,
            result=f"Advisor followed up ({user_email})",
            is_problem=False,
        )
    )
    db.commit()
    return {"ok": True, "cancelled_retries": cancelled}


@router.post("/calls/{call_id}/cancel")
def cancel_call(
    call_id: uuid.UUID,
    user_email: str = Depends(require_internal_auth),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    call = db.get(Call, call_id)
    if call is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Call not found")
    if call.status != "queued":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot cancel call in status {call.status}",
        )
    lead = db.get(Lead, call.lead_id)
    call.status = "cancelled"
    call.summary = f"Cancelled by {user_email}"
    db.add(
        Event(
            direction="Calls",
            name="call.cancelled",
            person=f"{lead.first_name} {lead.last_name or ''}".strip() if lead else None,
            result=f"Cancelled by {user_email}",
            is_problem=False,
        )
    )
    db.commit()
    return {"ok": True}


@router.post("/pause")
def pause_system(
    payload: PauseRequest | None = None,
    user_email: str = Depends(require_internal_auth),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    row = get_or_create_settings(db)
    reason = (payload.reason if payload and payload.reason else "Paused by an admin").strip()
    row.paused = True
    row.pause_reason = reason
    db.add(
        Event(
            direction="Calls",
            name="system.paused",
            person=user_email,
            result=f"Paused: {reason}",
            is_problem=True,
        )
    )
    db.commit()
    return {"ok": True, "paused": True, "pause_reason": reason}


@router.post("/resume")
def resume_system(
    user_email: str = Depends(require_internal_auth),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    row = get_or_create_settings(db)
    row.paused = False
    row.pause_reason = None
    row.consecutive_failures = 0
    db.add(
        Event(
            direction="Calls",
            name="system.resumed",
            person=user_email,
            result="Saved calls are going out",
            is_problem=False,
        )
    )
    db.commit()
    return {"ok": True, "paused": False}


@router.post("/calls/{call_id}/resend-to-crm")
def resend_to_crm(
    call_id: uuid.UUID,
    user_email: str = Depends(require_internal_auth),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    call = db.get(Call, call_id)
    if call is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Call not found")
    if call.type == "browser_test":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Browser test calls are never sent to the CRM",
        )
    if call.status not in CRM_SYNC_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Call in status {call.status} is not ready to send to the CRM",
        )
    lead = db.get(Lead, call.lead_id)
    call.crm_synced_at = None
    call.crm_attempts = 0
    call.crm_next_try_at = datetime.now(UTC)
    call.crm_last_error = None
    db.add(
        Event(
            direction="Calls → CRM",
            name="call.completed.retry_requested",
            person=f"{lead.first_name} {lead.last_name or ''}".strip() if lead else None,
            result=f"Queued resend to CRM ({user_email})",
            is_problem=False,
        )
    )
    db.commit()
    return {"ok": True}


def _require_browser_test_mode() -> None:
    if get_settings().call_mode not in {"simulate", "test"}:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


@router.post("/browser-test", dependencies=[Depends(_require_browser_test_mode)])
async def browser_test(
    request: Request,
    user_email: str = Depends(require_internal_auth),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    app_settings = get_settings()
    if not app_settings.retell_api_key.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="RETELL_API_KEY is not configured",
        )

    body = await request.json() if await request.body() else {}
    agent_kind = str(body.get("agent") or "admissions").strip().lower()
    agent_id = (
        app_settings.retell_onboarding_agent_id
        if agent_kind == "onboarding"
        else app_settings.retell_admissions_agent_id
    ).strip()
    if not agent_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Retell agent ID is not configured yet. "
                "Run api/scripts/setup_retell.py first."
            ),
        )

    first_name = str(body.get("first_name") or user_email.split("@")[0].title()).strip()
    programme = str(body.get("programme") or "Data Analytics").strip()
    form_name = clean_form_name(str(body.get("form_name") or "Clarity Session"))
    now = datetime.now(UTC)

    ext_id = f"browser-test:{user_email}"
    lead = db.query(Lead).filter(Lead.external_id == ext_id).first()
    if lead is None:
        lead = Lead(
            external_id=ext_id,
            first_name=first_name,
            country="GB",
            region="EU",
            timezones=["Europe/London"],
            programme=programme,
            source="Browser Test",
            form_name=form_name,
            crm_created_at=now,
            consent=True,
        )
        db.add(lead)
    else:
        lead.first_name = first_name
        lead.programme = programme
        lead.form_name = form_name
        lead.crm_created_at = now
    db.flush()

    call = Call(
        lead_id=lead.id,
        type="browser_test",
        attempt=1,
        dedupe_key=f"browser:{uuid.uuid4()}",
        status="dialing",
        scheduled_at=now,
        claimed_at=now,
    )
    db.add(call)
    db.flush()

    settings_row = get_or_create_settings(db)
    dyn_vars = build_dynamic_variables(lead, call, settings_row, now)
    dyn_vars["call_type"] = "onboarding" if agent_kind == "onboarding" else "first_call"

    provider = RetellVoiceProvider(api_key=app_settings.retell_api_key)
    try:
        web_call = provider.create_web_call(
            agent_id=agent_id,
            metadata={"call_id": str(call.id)},
            dynamic_variables=dyn_vars,
        )
    except Exception as exc:
        call.status = "failed"
        call.summary = f"Failed to start browser test: {exc}"
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    call.provider_call_id = web_call.provider_call_id
    db.add(
        Event(
            direction="Calls",
            name="browser_test.started",
            person=user_email,
            result=f"Started {agent_kind} browser test",
            is_problem=False,
        )
    )
    db.commit()
    return {
        "call_id": str(call.id),
        "provider_call_id": web_call.provider_call_id,
        "access_token": web_call.access_token,
        "transport": web_call.transport,
        "ice_servers": web_call.ice_servers,
    }


def _require_simulate_mode() -> None:
    if get_settings().call_mode != "simulate":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


@router.post("/demo/lead", dependencies=[Depends(_require_simulate_mode)])
def demo_lead(payload: DemoLeadRequest, db: Session = Depends(get_db)) -> dict[str, object]:
    suffix = uuid.uuid4().hex[:8]
    full_name = (payload.name or "Ada Marsh").strip()
    parts = full_name.split(" ", 1)
    country = payload.country or ("US" if payload.region == "NA" else "GB")
    phone = payload.phone or (
        f"+1212555{int(suffix[:4], 16) % 9000 + 1000}"
        if payload.region == "NA"
        else f"+44207946{int(suffix[:4], 16) % 9000 + 1000:04d}"
    )
    evt = CrmLeadCreatedEvent(
        event="lead.created",
        event_id=f"demo-lead-{suffix}",
        lead=CrmLeadObject(
            leadId=f"demo-{suffix}",
            firstName=parts[0],
            lastName=parts[1] if len(parts) > 1 else None,
            phone=phone,
            country=country,
            region=payload.region,
            path=payload.programme or "Data Analytics",
            src=payload.source or "Organic",
            formName=payload.source or "Organic",
            submittedAt=datetime.now(UTC),
            eligibleAt=datetime.now(UTC),
            held=False,
            noConsent=not payload.consent,
            consentWording="Demo consent text" if payload.consent else None,
            consentAt=datetime.now(UTC) if payload.consent else None,
            consentSource="https://demo.local/form" if payload.consent else None,
        ),
    )
    res = ingest_lead_created(db, evt)
    return res.model_dump(mode="json")


@router.post("/demo/payment", dependencies=[Depends(_require_simulate_mode)])
def demo_payment(db: Session = Depends(get_db)) -> dict[str, object]:
    suffix = uuid.uuid4().hex[:8]
    evt = CrmPaymentConfirmedEvent(
        event="payment.confirmed",
        event_id=f"demo-pay-{suffix}",
        payment=PaymentPayload(
            payment_id=f"pay-demo-{suffix}",
            status="successful",
            amount_minor=50000,
            currency="GBP",
            paid_at=datetime.now(UTC),
        ),
        lead=CrmLeadObject(
            leadId=f"demo-onb-{suffix}",
            firstName="Clara",
            lastName="Boyd",
            phone=f"+44207946{int(suffix[:4], 16) % 9000 + 1000:04d}",
            country="GB",
            region="EU",
            path="Data Analytics",
            src="Organic",
            formName="Organic",
            submittedAt=datetime.now(UTC),
            eligibleAt=datetime.now(UTC),
            held=False,
            noConsent=False,
            consentWording="Demo consent text",
            consentAt=datetime.now(UTC),
            consentSource="https://demo.local/form",
        ),
    )
    res = ingest_payment_confirmed(db, evt)
    return res.model_dump(mode="json")


@router.post("/demo/burst", dependencies=[Depends(_require_simulate_mode)])
def demo_burst(db: Session = Depends(get_db)) -> dict[str, object]:
    names = [
        "Ada Marsh", "Tobi Lark", "Priya Holt", "Musa Fenn",
        "Clara Boyd", "Femi Stone", "Nora Quill", "Ivan Reed",
        "Zainab Cole", "Leo Hart", "Ruth Vale", "Kofi Dunn",
    ]
    created = 0
    for idx, name in enumerate(names):
        res = demo_lead(
            DemoLeadRequest(
                name=name,
                region="EU",
                country="GB",
                phone=f"+442079461{idx:03d}",
                consent=True,
            ),
            db=db,
        )
        if not res.get("deduplicated"):
            created += 1
    return {"ok": True, "created": created}


@router.post("/demo/repeat", dependencies=[Depends(_require_simulate_mode)])
def demo_repeat(db: Session = Depends(get_db)) -> dict[str, object]:
    last = (
        db.query(Event)
        .filter(Event.name == "lead.created", Event.external_event_id.is_not(None))
        .order_by(Event.created_at.desc())
        .first()
    )
    if last is None:
        return demo_lead(DemoLeadRequest(name="Ada Marsh", region="EU"), db=db)
    ext_id = (last.payload or {}).get("leadId", "demo-repeat")
    evt = CrmLeadCreatedEvent(
        event="lead.created",
        event_id=last.external_event_id or f"demo-repeat-{ext_id}",
        lead=CrmLeadObject(
            leadId=str(ext_id),
            firstName=(last.person or "Ada").split(" ")[0],
            phone="+442079460123",
            country="GB",
            submittedAt=datetime.now(UTC),
            eligibleAt=datetime.now(UTC),
            held=False,
            noConsent=False,
        ),
    )
    res = ingest_lead_created(db, evt)
    return res.model_dump(mode="json")


@router.post("/demo/calls/{call_id}/call-now", dependencies=[Depends(_require_simulate_mode)])
def demo_call_now(call_id: uuid.UUID, db: Session = Depends(get_db)) -> dict[str, object]:
    call = db.get(Call, call_id)
    if call is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Call not found")
    if call.status != "queued":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Call is in status {call.status}",
        )
    call.scheduled_at = datetime.now(UTC)
    db.commit()
    return {"ok": True}
