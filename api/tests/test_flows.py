from __future__ import annotations

import hashlib
import hmac
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import get_session_factory
from app.models import Call, Event, Lead, Suppression
from app.schemas import LeadCreatedEvent, LeadPayload
from app.security import mask_phone
from app.services.eligibility import get_or_create_settings
from app.services.intake import ingest_lead_created
from app.services.outcomes import apply_call_result, build_dynamic_variables
from app.voice.base import VoiceCallSnapshot, VoiceCallStartResult, VoiceTransientError
from app.voice.fake import FakeVoiceProvider
from app.worker import run_stuck_call_cleanup, run_worker_tick
from tests.conftest import json_bytes, signed_headers


def _lead_payload(
    event_id: str, external_id: str, phone: str = "+442079460123", **extra: object
) -> dict:
    lead = {
        "external_id": external_id,
        "first_name": "Ada",
        "last_name": "Marsh",
        "phone": phone,
        "email": "ada@example.com",
        "country": "GB",
        "programme": "Data Analytics",
        "source": "Organic",
        "consent": True,
        "consent_wording": "I agree to AI calls.",
        "consent_at": "2026-12-24T11:59:00Z",
        "consent_source": "https://example.com/form",
    }
    lead.update(extra)
    return {"event_id": event_id, "occurred_at": "2026-12-24T12:00:00Z", "lead": lead}


def _retell_sign(raw: bytes, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()


def test_duplicate_event_and_same_phone_create_one_call(
    client: TestClient, db_session: Session
) -> None:
    secret = get_settings().apex_signing_secret

    body1 = json_bytes(_lead_payload("evt-1", "row-1", "+442079460123"))
    r1 = client.post(
        "/v1/events/lead-created", content=body1, headers=signed_headers(secret, body1)
    )
    assert r1.status_code == 202
    first_call_id = r1.json()["call_id"]

    # Same event twice -> 200 ignored
    r2 = client.post(
        "/v1/events/lead-created", content=body1, headers=signed_headers(secret, body1)
    )
    assert r2.status_code == 200
    assert r2.json()["deduplicated"] is True

    # Different event_id and different external_id, SAME phone -> 200 ignored, still 1 call
    body3 = json_bytes(_lead_payload("evt-2", "row-2", "+44 20 7946 0123"))
    r3 = client.post(
        "/v1/events/lead-created", content=body3, headers=signed_headers(secret, body3)
    )
    assert r3.status_code == 200
    assert r3.json()["deduplicated"] is True
    assert r3.json()["call_id"] == first_call_id

    assert db_session.query(Call).count() == 1
    ignored = db_session.query(Event).filter(
        Event.result == "Received again. Ignored, already handled"
    ).count()
    assert ignored == 2


def test_bad_signature_and_stale_timestamp_rejected(client: TestClient) -> None:
    secret = get_settings().apex_signing_secret
    body = json_bytes(_lead_payload("evt-sig", "row-sig"))

    r_bad = client.post(
        "/v1/events/lead-created",
        content=body,
        headers={"X-Timestamp": str(int(time.time())), "X-Signature": "deadbeef"},
    )
    assert r_bad.status_code == 401

    stale_ts = int(time.time()) - 600
    r_old = client.post(
        "/v1/events/lead-created",
        content=body,
        headers=signed_headers(secret, body, ts=stale_ts),
    )
    assert r_old.status_code == 401


def test_end_to_end_signed_event_to_outbox_ack(client: TestClient, db_session: Session) -> None:
    secret = get_settings().apex_signing_secret
    body = json_bytes(_lead_payload("evt-e2e", "row-e2e", "+442079460321"))
    r = client.post("/v1/events/lead-created", content=body, headers=signed_headers(secret, body))
    assert r.status_code == 202

    # Force scheduled_at to an open UK/WAT time (13:00 UTC == 14:00 WAT)
    open_now = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
    call = db_session.query(Call).one()
    call.scheduled_at = open_now
    db_session.commit()

    call_id = call.id
    claimed = run_worker_tick(
        get_session_factory(), FakeVoiceProvider(), get_settings(), now=open_now
    )
    assert claimed == 1

    db_session.expire_all()
    call = db_session.get(Call, call_id)  # type: ignore[assignment]
    assert call.status == "done"
    assert call.outcome is not None

    # Signed GET /v1/crm/outbox with empty body
    outbox_resp = client.get("/v1/crm/outbox", headers=signed_headers(secret, b""))
    assert outbox_resp.status_code == 200
    items = outbox_resp.json()
    assert len(items) == 1
    assert items[0]["external_id"] == "row-e2e"
    assert items[0]["call_id"] == str(call.id)

    ack_body = json_bytes({"call_ids": [str(call.id)]})
    ack_resp = client.post(
        "/v1/crm/outbox/ack", content=ack_body, headers=signed_headers(secret, ack_body)
    )
    assert ack_resp.status_code == 200
    assert ack_resp.json()["acknowledged"] == 1

    outbox_after = client.get("/v1/crm/outbox", headers=signed_headers(secret, b""))
    assert outbox_after.json() == []


def test_two_workers_at_once_claim_only_one_call(db_session: Session) -> None:
    open_now = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
    ingest_lead_created(
        db_session,
        LeadCreatedEvent(
            event_id="evt-race",
            lead=LeadPayload(
                external_id="race-1",
                first_name="Ada",
                phone="+442079460444",
                country="GB",
                consent=True,
            ),
        ),
        now=open_now,
    )

    class SlowFakeProvider(FakeVoiceProvider):
        def __init__(self) -> None:
            super().__init__()
            self.start_count = 0
            self.lock = threading.Lock()

        def start_call(self, **kwargs):  # type: ignore[override]
            with self.lock:
                self.start_count += 1
            time.sleep(0.05)
            return super().start_call(**kwargs)

    provider = SlowFakeProvider()
    results: list[int] = []
    barrier = threading.Barrier(2)

    def worker() -> None:
        barrier.wait()
        n = run_worker_tick(get_session_factory(), provider, get_settings(), now=open_now)
        results.append(n)

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert sum(results) == 1
    assert provider.start_count == 1


def test_crash_after_claim_uses_same_idempotency_key_and_marks_needs_review(
    db_session: Session,
) -> None:
    open_now = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
    ingest_lead_created(
        db_session,
        LeadCreatedEvent(
            event_id="evt-crash",
            lead=LeadPayload(
                external_id="crash-1",
                first_name="Ada",
                phone="+442079460777",
                country="GB",
                consent=True,
            ),
        ),
        now=open_now,
    )

    class FailingProvider:
        def __init__(self) -> None:
            self.seen_keys: list[str] = []

        def start_call(self, *, idempotency_key: str, **kwargs):  # type: ignore[override]
            self.seen_keys.append(idempotency_key)
            raise VoiceTransientError("simulated timeout")

        def get_call(self, provider_call_id: str) -> VoiceCallSnapshot:
            return VoiceCallSnapshot(provider_call_id=provider_call_id, status="ongoing")

    provider = FailingProvider()
    claimed = run_worker_tick(get_session_factory(), provider, get_settings(), now=open_now)
    assert claimed == 1
    assert len(provider.seen_keys) == 1

    db_session.expire_all()
    call = db_session.query(Call).one()
    assert call.status == "dialing"
    assert call.provider_call_id is None

    # Another tick before 2 minutes must NOT redial
    assert run_worker_tick(get_session_factory(), provider, get_settings(), now=open_now) == 0
    assert len(provider.seen_keys) == 1

    # After 3 minutes (< 30 min): cleanup retries with the EXACT same idempotency_key
    run_stuck_call_cleanup(
        get_session_factory(), provider, get_settings(), now=open_now + timedelta(minutes=3)
    )
    assert len(provider.seen_keys) == 2
    assert provider.seen_keys[0] == provider.seen_keys[1]

    # If still no provider_call_id after 31 min -> needs_review, never redials again
    run_stuck_call_cleanup(
        get_session_factory(), provider, get_settings(), now=open_now + timedelta(minutes=31)
    )
    db_session.expire_all()
    call = db_session.query(Call).one()
    assert call.status == "needs_review"
    assert len(provider.seen_keys) == 2


def test_webhook_bad_sig_repeated_out_of_order_and_no_call_started(
    client: TestClient, db_session: Session
) -> None:
    retell_secret = get_settings().retell_api_key
    open_now = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
    ingest_lead_created(
        db_session,
        LeadCreatedEvent(
            event_id="evt-wh",
            lead=LeadPayload(
                external_id="wh-1",
                first_name="Ada",
                phone="+442079460888",
                country="GB",
                consent=True,
            ),
        ),
        now=open_now,
    )
    call = db_session.query(Call).one()

    # Bad signature -> 401
    bad_body = json_bytes({"event": "call_ended", "call": {}})
    r_bad = client.post(
        "/v1/webhooks/retell",
        content=bad_body,
        headers={"X-Retell-Signature": "wrong", "Content-Type": "application/json"},
    )
    assert r_bad.status_code == 401

    # Out of order: call_analyzed arrives first (no call_started ever!)
    analyzed_body = json_bytes(
        {
            "event": "call_analyzed",
            "call": {
                "call_id": "rcall_1",
                "metadata": {"call_id": str(call.id)},
                "disconnection_reason": "agent_hangup",
                "call_analysis": {
                    "call_summary": "Wants to start soon.",
                    "custom_analysis_data": {"outcome": "Highly interested"},
                },
            },
        }
    )
    r1 = client.post(
        "/v1/webhooks/retell",
        content=analyzed_body,
        headers={
            "X-Retell-Signature": _retell_sign(analyzed_body, retell_secret),
            "Content-Type": "application/json",
        },
    )
    assert r1.status_code == 200

    # Duplicate call_analyzed is ignored
    r_dup = client.post(
        "/v1/webhooks/retell",
        content=analyzed_body,
        headers={
            "X-Retell-Signature": _retell_sign(analyzed_body, retell_secret),
            "Content-Type": "application/json",
        },
    )
    assert r_dup.status_code == 200

    # Late call_ended enriches duration without overwriting outcome
    ended_body = json_bytes(
        {
            "event": "call_ended",
            "call": {
                "call_id": "rcall_1",
                "metadata": {"call_id": str(call.id)},
                "disconnection_reason": "agent_hangup",
                "duration_ms": 125000,
                "call_cost": {"combined_cost": 18.0},
            },
        }
    )
    r2 = client.post(
        "/v1/webhooks/retell",
        content=ended_body,
        headers={
            "X-Retell-Signature": _retell_sign(ended_body, retell_secret),
            "Content-Type": "application/json",
        },
    )
    assert r2.status_code == 200

    db_session.expire_all()
    call = db_session.query(Call).one()
    assert call.status == "done"
    assert call.outcome == "Highly interested"
    assert call.duration_seconds == 125
    assert call.started_at is None
    assert float(call.cost_usd or 0) > 0


def test_not_interested_suppresses_and_cancels_queued(
    client: TestClient, db_session: Session
) -> None:
    retell_secret = get_settings().retell_api_key
    open_now = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
    ingest_lead_created(
        db_session,
        LeadCreatedEvent(
            event_id="evt-dnc-1",
            lead=LeadPayload(
                external_id="dnc-1",
                first_name="Ada",
                phone="+442079460901",
                country="GB",
                consent=True,
            ),
        ),
        now=open_now,
    )
    call1 = db_session.query(Call).one()
    lead = db_session.query(Lead).one()

    cb = Call(
        lead_id=lead.id,
        type="callback",
        attempt=1,
        parent_call_id=call1.id,
        dedupe_key=f"callback:{call1.id}:1",
        status="queued",
        scheduled_at=open_now + timedelta(days=1),
    )
    db_session.add(cb)
    db_session.commit()

    body = json_bytes(
        {
            "event": "call_analyzed",
            "call": {
                "call_id": "rcall_dnc",
                "metadata": {"call_id": str(call1.id)},
                "disconnection_reason": "user_hangup",
                "call_analysis": {
                    "custom_analysis_data": {"outcome": "Not interested", "do_not_call": True}
                },
            },
        }
    )
    client.post(
        "/v1/webhooks/retell",
        content=body,
        headers={
            "X-Retell-Signature": _retell_sign(body, retell_secret),
            "Content-Type": "application/json",
        },
    )

    db_session.expire_all()
    assert db_session.query(Suppression).filter_by(phone_e164="+442079460901").count() == 1
    assert db_session.get(Call, cb.id).status == "cancelled"  # type: ignore[union-attr]

    pay_body = json_bytes(
        {
            "event_id": "evt-dnc-pay",
            "payment": {
                "payment_id": "pay-dnc",
                "status": "successful",
                "amount_minor": 50000,
                "currency": "GBP",
            },
            "lead": {
                "external_id": "dnc-1",
                "first_name": "Ada",
                "phone": "+442079460901",
                "country": "GB",
                "consent": True,
            },
        }
    )
    pay_secret = get_settings().payments_signing_secret
    r_pay = client.post(
        "/v1/events/payment-confirmed",
        content=pay_body,
        headers=signed_headers(pay_secret, pay_body),
    )
    assert r_pay.status_code == 202
    assert r_pay.json()["status"] == "blocked"
    assert r_pay.json()["reason"] == "On the do not call list"


def test_followup_cancels_queued_retry(client: TestClient, db_session: Session) -> None:
    retell_secret = get_settings().retell_api_key
    apex_secret = get_settings().apex_signing_secret
    open_now = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
    ingest_lead_created(
        db_session,
        LeadCreatedEvent(
            event_id="evt-na-1",
            lead=LeadPayload(
                external_id="na-1",
                first_name="Ada",
                phone="+442079460902",
                country="GB",
                consent=True,
            ),
        ),
        now=open_now,
    )
    call1 = db_session.query(Call).one()

    ended_body = json_bytes(
        {
            "event": "call_ended",
            "call": {
                "call_id": "rcall_na",
                "metadata": {"call_id": str(call1.id)},
                "disconnection_reason": "dial_no_answer",
            },
        }
    )
    client.post(
        "/v1/webhooks/retell",
        content=ended_body,
        headers={
            "X-Retell-Signature": _retell_sign(ended_body, retell_secret),
            "Content-Type": "application/json",
        },
    )

    db_session.expire_all()
    retry = db_session.query(Call).filter(Call.attempt == 2).one()
    assert retry.status == "queued"

    fu_body = json_bytes({"external_ids": ["na-1"]})
    r = client.post(
        "/v1/crm/followups", content=fu_body, headers=signed_headers(apex_secret, fu_body)
    )
    assert r.status_code == 200
    db_session.expire_all()
    assert db_session.get(Call, retry.id).status == "cancelled"  # type: ignore[union-attr]


def test_payment_cancels_queued_first_call(client: TestClient, db_session: Session) -> None:
    apex_secret = get_settings().apex_signing_secret
    pay_secret = get_settings().payments_signing_secret

    lead_body = json_bytes(_lead_payload("evt-pc-lead", "pc-1", "+442079460903"))
    r1 = client.post(
        "/v1/events/lead-created", content=lead_body, headers=signed_headers(apex_secret, lead_body)
    )
    assert r1.status_code == 202
    first_id = r1.json()["call_id"]

    pending_body = json_bytes(
        {
            "event_id": "evt-pc-pending",
            "payment": {
                "payment_id": "pay-pending",
                "status": "pending",
                "amount_minor": 50000,
                "currency": "GBP",
            },
            "lead": _lead_payload("x", "pc-1", "+442079460903")["lead"],
        }
    )
    r_pending = client.post(
        "/v1/events/payment-confirmed",
        content=pending_body,
        headers=signed_headers(pay_secret, pending_body),
    )
    assert r_pending.status_code == 202
    assert r_pending.json()["status"] == "ignored"

    db_session.expire_all()
    assert db_session.get(Call, first_id).status == "queued"  # type: ignore[union-attr]

    pay_body = json_bytes(
        {
            "event_id": "evt-pc-ok",
            "payment": {
                "payment_id": "pay-ok",
                "status": "successful",
                "amount_minor": 50000,
                "currency": "GBP",
            },
            "lead": _lead_payload("x", "pc-1", "+442079460903")["lead"],
        }
    )
    r_ok = client.post(
        "/v1/events/payment-confirmed",
        content=pay_body,
        headers=signed_headers(pay_secret, pay_body),
    )
    assert r_ok.status_code == 202
    db_session.expire_all()
    assert db_session.get(Call, first_id).status == "cancelled"  # type: ignore[union-attr]
    onb = db_session.query(Call).filter_by(type="onboarding").one()
    assert onb.id is not None


def test_credit_exhausted_pauses_system(client: TestClient, db_session: Session) -> None:
    retell_secret = get_settings().retell_api_key
    open_now = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
    ingest_lead_created(
        db_session,
        LeadCreatedEvent(
            event_id="evt-ce",
            lead=LeadPayload(
                external_id="ce-1",
                first_name="Ada",
                phone="+442079460904",
                country="GB",
                consent=True,
            ),
        ),
        now=open_now,
    )
    call = db_session.query(Call).one()
    body = json_bytes(
        {
            "event": "call_ended",
            "call": {
                "call_id": "rcall_ce",
                "metadata": {"call_id": str(call.id)},
                "disconnection_reason": "credit_exhausted",
            },
        }
    )
    r = client.post(
        "/v1/webhooks/retell",
        content=body,
        headers={
            "X-Retell-Signature": _retell_sign(body, retell_secret),
            "Content-Type": "application/json",
        },
    )
    assert r.status_code == 200
    db_session.expire_all()
    settings_row = get_or_create_settings(db_session)
    assert settings_row.paused is True
    assert "credit_exhausted" in (settings_row.pause_reason or "")
    assert db_session.get(Call, call.id).status == "failed"  # type: ignore[union-attr]


def test_invalid_phone_creates_blocked_call(client: TestClient) -> None:
    secret = get_settings().apex_signing_secret
    body = json_bytes(_lead_payload("evt-inv", "inv-1", "not-a-phone"))
    r = client.post("/v1/events/lead-created", content=body, headers=signed_headers(secret, body))
    assert r.status_code == 202
    assert r.json()["status"] == "blocked"
    assert r.json()["reason"] == "Invalid phone number"


def test_three_consecutive_failures_pause_system(client: TestClient, db_session: Session) -> None:
    retell_secret = get_settings().retell_api_key
    open_now = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
    for i in range(3):
        ingest_lead_created(
            db_session,
            LeadCreatedEvent(
                event_id=f"evt-f-{i}",
                lead=LeadPayload(
                    external_id=f"f-{i}",
                    first_name="Ada",
                    phone=f"+44207946095{i}",
                    country="GB",
                    consent=True,
                ),
            ),
            now=open_now,
        )
    calls = db_session.query(Call).order_by(Call.created_at.asc()).all()
    for idx, call in enumerate(calls):
        body = json_bytes(
            {
                "event": "call_ended",
                "call": {
                    "call_id": f"rcall_fail_{idx}",
                    "metadata": {"call_id": str(call.id)},
                    "disconnection_reason": "sip_routing_error",
                },
            }
        )
        r = client.post(
            "/v1/webhooks/retell",
            content=body,
            headers={
                "X-Retell-Signature": _retell_sign(body, retell_secret),
                "Content-Type": "application/json",
            },
        )
        assert r.status_code == 200

    db_session.expire_all()
    settings_row = get_or_create_settings(db_session)
    assert settings_row.paused is True
    assert settings_row.consecutive_failures == 3


def test_concurrency_limit_requeues_up_to_three_times(db_session: Session) -> None:
    open_now = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
    ingest_lead_created(
        db_session,
        LeadCreatedEvent(
            event_id="evt-cc-1",
            lead=LeadPayload(
                external_id="cc-1",
                first_name="Ada",
                phone="+442079460960",
                country="GB",
                consent=True,
            ),
        ),
        now=open_now,
    )
    current_call = db_session.query(Call).one()
    for i in range(3):
        apply_call_result(
            db_session,
            current_call,
            VoiceCallSnapshot(
                provider_call_id=f"rcall_cc_{i}",
                status="ended",
                disconnection_reason="concurrency_limit_reached",
                started_at=None,
            ),
            now=open_now + timedelta(minutes=i),
        )
        db_session.commit()
        next_call = db_session.query(Call).filter_by(status="queued").one()
        assert next_call.dedupe_key.endswith(f":c{i + 1}")
        current_call = next_call

    apply_call_result(
        db_session,
        current_call,
        VoiceCallSnapshot(
            provider_call_id="rcall_cc_3",
            status="ended",
            disconnection_reason="concurrency_limit_reached",
            started_at=None,
        ),
        now=open_now + timedelta(minutes=4),
    )
    db_session.commit()
    assert db_session.query(Call).filter_by(status="queued").count() == 0
    assert db_session.get(Call, current_call.id).status == "failed"  # type: ignore[union-attr]


def test_missing_analysis_uses_fallback_and_flags_problem(db_session: Session) -> None:
    open_now = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
    ingest_lead_created(
        db_session,
        LeadCreatedEvent(
            event_id="evt-ma-1",
            lead=LeadPayload(
                external_id="ma-1",
                first_name="Ada",
                phone="+442079460961",
                country="GB",
                consent=True,
            ),
        ),
        now=open_now,
    )
    call = db_session.query(Call).one()
    apply_call_result(
        db_session,
        call,
        VoiceCallSnapshot(
            provider_call_id="rcall_ma",
            status="ended",
            disconnection_reason="agent_hangup",
            analysis={"outcome": "Made Up Label"},
        ),
        now=open_now,
    )
    db_session.commit()
    assert call.outcome == "Undecided"
    problem = db_session.query(Event).filter(Event.is_problem.is_(True)).first()
    assert problem is not None


def test_dynamic_variables_and_phone_masking(db_session: Session) -> None:
    open_now = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
    lead = Lead(
        external_id="dv-1",
        first_name="Ada",
        email="secret@example.com",
        phone_e164="+442079460123",
        country="GB",
        region="EU",
        timezones=["Europe/London"],
        programme="Data Analytics",
        consent=True,
        consent_wording="Secret wording",
    )
    db_session.add(lead)
    db_session.flush()
    call = Call(
        lead_id=lead.id,
        type="first_call",
        attempt=1,
        dedupe_key="first:+442079460123:1",
        status="queued",
        scheduled_at=open_now,
    )
    settings_row = get_or_create_settings(db_session)
    dyn = build_dynamic_variables(lead, call, settings_row, open_now)
    assert set(dyn.keys()) == {
        "first_name",
        "programme",
        "opening_line",
        "local_time_now",
        "call_type",
    }
    assert all(isinstance(v, str) for v in dyn.values())
    assert "Ada" in dyn["opening_line"]
    assert "secret@example.com" not in str(dyn)
    assert mask_phone("+447700900123") == "+44******0123"


def test_config_validation_for_modes() -> None:
    s_live = Settings(
        _env_file=None,
        DATABASE_URL="postgresql+psycopg://localhost/db",
        APEX_SIGNING_SECRET="a",
        PAYMENTS_SIGNING_SECRET="b",
        INTERNAL_API_KEY="c",
        RETELL_API_KEY="",
        CALL_MODE="live",
    )
    with pytest.raises(ValueError, match="RETELL_API_KEY"):
        s_live.validate_for_mode()


def test_test_mode_never_dials_unlisted_number(db_session: Session, monkeypatch) -> None:
    monkeypatch.setenv("CALL_MODE", "test")
    monkeypatch.setenv("TEST_NUMBERS", "+442079460111")
    monkeypatch.setenv("RETELL_API_KEY", "test-key")
    monkeypatch.setenv("RETELL_FROM_NUMBER", "+442079460000")
    monkeypatch.setenv("RETELL_ADMISSIONS_AGENT_ID", "agent_adm")
    monkeypatch.setenv("RETELL_ONBOARDING_AGENT_ID", "agent_onb")
    get_settings.cache_clear()

    open_now = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
    res = ingest_lead_created(
        db_session,
        LeadCreatedEvent(
            event_id="evt-tm-unlisted",
            lead=LeadPayload(
                external_id="tm-1",
                first_name="Ada",
                phone="+442079460222",
                country="GB",
                consent=True,
            ),
        ),
        now=open_now,
    )
    assert res.status == "blocked"
    assert res.reason == "Not a test number"

    call = db_session.query(Call).one()
    call.status = "queued"
    call.scheduled_at = open_now
    db_session.commit()

    dialed = False

    class GuardProvider:
        def start_call(self, **kwargs):  # type: ignore[override]
            nonlocal dialed
            dialed = True
            return VoiceCallStartResult(provider_call_id="should_not_happen")

        def get_call(self, provider_call_id: str) -> VoiceCallSnapshot:
            raise AssertionError("Should never be called")

    claimed = run_worker_tick(
        get_session_factory(), GuardProvider(), get_settings(), now=open_now
    )
    assert claimed == 0
    assert dialed is False
    db_session.expire_all()
    assert db_session.get(Call, call.id).status == "blocked"  # type: ignore[union-attr]
    assert db_session.get(Call, call.id).block_reason == "Not a test number"  # type: ignore[union-attr]


def test_simulate_routes_absent_outside_simulate_mode(client: TestClient, monkeypatch) -> None:
    monkeypatch.setenv("CALL_MODE", "live")
    get_settings.cache_clear()
    r = client.post(
        "/internal/demo/lead",
        json={"name": "Ada"},
        headers={"X-Internal-Api-Key": "test-internal-key"},
    )
    assert r.status_code == 404


def test_opening_line_and_na_start_validation(client: TestClient) -> None:
    headers = {"X-Internal-Api-Key": "test-internal-key"}
    r_bad_line = client.put(
        "/internal/settings",
        json={"opening_line": "Hi there, do you have two minutes?"},
        headers=headers,
    )
    assert r_bad_line.status_code == 422

    r_bad_na = client.put(
        "/internal/settings",
        json={"na_start": "14:00:00"},
        headers=headers,
    )
    assert r_bad_na.status_code == 422

    r_ok = client.put(
        "/internal/settings",
        json={
            "na_start": "17:00:00",
            "opening_line": "Hi {name}, Amdari's AI assistant here, this call is recorded.",
        },
        headers=headers,
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["na_start"] == "17:00"
