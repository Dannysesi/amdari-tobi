from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import get_session_factory
from app.models import Call, Event, Lead, Suppression
from app.schemas import LeadCreatedEvent, LeadPayload
from app.security import compute_signature, mask_phone, verify_signed_request
from app.services.crm_sync import run_crm_sync_tick
from app.services.eligibility import get_or_create_settings
from app.services.intake import ingest_lead_created
from app.services.outcomes import apply_call_result, build_dynamic_variables
from app.voice.base import VoiceCallSnapshot, VoiceCallStartResult, VoiceTransientError
from app.voice.fake import FakeVoiceProvider
from app.worker import run_stuck_call_cleanup, run_worker_tick
from tests.conftest import json_bytes, signed_headers


def _crm_lead_payload(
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
        "created_at": "2026-12-24T12:00:00Z",
        "consent": True,
        "consent_wording": "I agree to AI calls.",
        "consent_at": "2026-12-24T11:59:00Z",
        "consent_source": "https://example.com/form",
    }
    lead.update(extra)
    return {
        "event": "lead.created",
        "event_id": event_id,
        "occurred_at": "2026-12-24T12:00:00Z",
        "lead": lead,
    }


def _retell_sign(raw: bytes, secret: str) -> str:
    """Sign a Retell webhook payload using the official Retell SDK format (v=<ts>,d=<hex>)."""
    ts_ms = int(time.time() * 1000)
    digest = hmac.new(
        secret.encode("utf-8"),
        raw + str(ts_ms).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"v={ts_ms},d={digest}"


def test_crm_signature_matches_contract_test_vector() -> None:
    sig = compute_signature("test-secret", "1700000000", b'{"event":"ping"}')
    assert sig == "cd7e71ba36756efbc3413b1b978c6d70974f1afd9b6de4693a6d0fc5937eb6f9"


def test_duplicate_event_and_same_phone_create_one_call(
    client: TestClient, db_session: Session
) -> None:
    secret = get_settings().crm_inbound_secret

    body1 = json_bytes(_crm_lead_payload("evt-1", "row-1", "+442079460123"))
    r1 = client.post("/v1/webhooks/crm", content=body1, headers=signed_headers(secret, body1))
    assert r1.status_code == 202
    first_call_id = r1.json()["call_id"]

    # Same event twice -> 200 ignored
    r2 = client.post("/v1/webhooks/crm", content=body1, headers=signed_headers(secret, body1))
    assert r2.status_code == 200
    assert r2.json()["deduplicated"] is True

    # Different event_id and different external_id, SAME phone -> 200 ignored, still 1 call
    body3 = json_bytes(_crm_lead_payload("evt-2", "row-2", "+44 20 7946 0123"))
    r3 = client.post("/v1/webhooks/crm", content=body3, headers=signed_headers(secret, body3))
    assert r3.status_code == 200
    assert r3.json()["deduplicated"] is True
    assert r3.json()["call_id"] == first_call_id

    assert db_session.query(Call).count() == 1
    ignored = db_session.query(Event).filter(
        Event.result == "Received again. Ignored, already handled"
    ).count()
    assert ignored == 2


def test_crm_webhook_validation_and_404_and_dnc(client: TestClient, db_session: Session) -> None:
    secret = get_settings().crm_inbound_secret

    # Bad signature -> 401
    body = json_bytes(_crm_lead_payload("evt-sig", "row-sig"))
    r_bad = client.post(
        "/v1/webhooks/crm",
        content=body,
        headers={"X-Timestamp": str(int(time.time())), "X-Signature": "deadbeef"},
    )
    assert r_bad.status_code == 401

    # Stale timestamp -> 401
    r_old = client.post(
        "/v1/webhooks/crm",
        content=body,
        headers=signed_headers(secret, body, ts=int(time.time()) - 600),
    )
    assert r_old.status_code == 401

    # Missing required field -> 422
    bad_payload = json_bytes({"event": "lead.created", "event_id": "bad-1", "lead": {}})
    r_422 = client.post(
        "/v1/webhooks/crm", content=bad_payload, headers=signed_headers(secret, bad_payload)
    )
    assert r_422.status_code == 422

    # Unknown event type -> 422
    unknown_evt = json_bytes({"event": "lead.updated", "event_id": "u-1"})
    r_unk = client.post(
        "/v1/webhooks/crm", content=unknown_evt, headers=signed_headers(secret, unknown_evt)
    )
    assert r_unk.status_code == 422

    # Unknown lead on followup.done / lead.do_not_call -> 404
    fu_missing = json_bytes(
        {"event": "followup.done", "event_id": "fu-404", "external_id": "nope"}
    )
    assert (
        client.post(
            "/v1/webhooks/crm", content=fu_missing, headers=signed_headers(secret, fu_missing)
        ).status_code
        == 404
    )

    dnc_missing = json_bytes(
        {"event": "lead.do_not_call", "event_id": "dnc-404", "external_id": "nope"}
    )
    assert (
        client.post(
            "/v1/webhooks/crm", content=dnc_missing, headers=signed_headers(secret, dnc_missing)
        ).status_code
        == 404
    )

    # Create lead then send lead.do_not_call -> suppresses and cancels queued call
    lead_body = json_bytes(_crm_lead_payload("evt-dnc-src", "dnc-crm-1", "+442079460333"))
    assert (
        client.post(
            "/v1/webhooks/crm", content=lead_body, headers=signed_headers(secret, lead_body)
        ).status_code
        == 202
    )
    dnc_body = json_bytes(
        {"event": "lead.do_not_call", "event_id": "dnc-ok", "external_id": "dnc-crm-1"}
    )
    r_dnc = client.post(
        "/v1/webhooks/crm", content=dnc_body, headers=signed_headers(secret, dnc_body)
    )
    assert r_dnc.status_code == 202
    assert db_session.query(Suppression).filter_by(phone_e164="+442079460333").count() == 1
    assert db_session.query(Call).one().status == "cancelled"

    # Duplicate lead.do_not_call -> 200
    r_dnc_dup = client.post(
        "/v1/webhooks/crm", content=dnc_body, headers=signed_headers(secret, dnc_body)
    )
    assert r_dnc_dup.status_code == 200


def test_crm_down_calls_continue_and_result_delivered_later_once(
    db_session: Session,
) -> None:
    open_now = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
    ingest_lead_created(
        db_session,
        LeadCreatedEvent(
            event_id="evt-crm-retry",
            lead=LeadPayload(
                external_id="8841",
                first_name="Ada",
                phone="+442079460321",
                country="GB",
                programme="Data Analytics",
                created_at=open_now,
                consent=True,
            ),
        ),
        now=open_now,
    )
    call_id = db_session.query(Call).one().id

    # Calling succeeds even while CRM webhook endpoint returns 500
    claimed = run_worker_tick(
        get_session_factory(), FakeVoiceProvider(), get_settings(), now=open_now
    )
    assert claimed == 1
    db_session.expire_all()
    call = db_session.get(Call, call_id)
    assert call is not None and call.status == "done"
    # Ensure analysis_received_at is populated so CRM sync runs right away
    call.analysis_received_at = open_now
    db_session.commit()

    received: list[tuple[str, dict]] = []
    mode = {"fail": True}

    def handler(request: httpx.Request) -> httpx.Response:
        ok, reason = verify_signed_request(
            secret="test-crm-outbound-secret",
            timestamp_header=request.headers.get("X-Timestamp"),
            signature_header=request.headers.get("X-Signature"),
            raw_body=request.content,
            now_ts=time.time(),
        )
        assert ok, reason
        if mode["fail"]:
            return httpx.Response(503, text="down")
        payload = json.loads(request.content.decode("utf-8"))
        received.append((payload["event_id"], payload))
        return httpx.Response(200, json={"ok": True})

    sync_settings = Settings(
        _env_file=None,
        DATABASE_URL=get_settings().database_url,
        CRM_INBOUND_SECRET="test-crm-inbound-secret",
        CRM_OUTBOUND_SECRET="test-crm-outbound-secret",
        CRM_WEBHOOK_URL="https://crm.example/webhook",
        PAYMENTS_SIGNING_SECRET="test-payments-secret",
        INTERNAL_API_KEY="test-internal-key",
        DASHBOARD_URL="https://dash.example",
    )

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as http_client:
        now_ts = datetime.now(UTC)
        # Attempt 1 fails -> schedules retry +1 min
        assert (
            run_crm_sync_tick(
                get_session_factory(), sync_settings, now=now_ts, http_client=http_client
            )
            == 0
        )
        db_session.expire_all()
        call = db_session.get(Call, call_id)
        assert call is not None
        assert call.crm_attempts == 1
        assert call.crm_synced_at is None
        assert call.crm_next_try_at is not None

        # Before retry time -> skipped
        assert (
            run_crm_sync_tick(
                get_session_factory(),
                sync_settings,
                now=now_ts + timedelta(seconds=30),
                http_client=http_client,
            )
            == 0
        )

        # CRM comes back up at +1 min -> delivers once
        mode["fail"] = False
        assert (
            run_crm_sync_tick(
                get_session_factory(),
                sync_settings,
                now=now_ts + timedelta(minutes=2),
                http_client=http_client,
            )
            == 1
        )
        # Running again does NOT resend
        assert (
            run_crm_sync_tick(
                get_session_factory(),
                sync_settings,
                now=now_ts + timedelta(minutes=10),
                http_client=http_client,
            )
            == 0
        )

    assert len(received) == 1
    event_id, payload = received[0]
    assert event_id == f"call-completed-{call_id}"
    assert payload["event"] == "call.completed"
    assert payload["external_id"] == "8841"
    assert payload["call"]["dashboard_url"] == f"https://dash.example/calls?id={call_id}"
    assert payload["call"]["status"] == "done"
    assert payload["call"]["outcome"] is not None


def test_crm_sync_waits_for_analysis_and_skips_browser_test(db_session: Session) -> None:
    now = datetime.now(UTC)
    lead = Lead(
        external_id="wait-1",
        first_name="Ada",
        phone_e164="+442079460322",
        country="GB",
        region="EU",
        timezones=["Europe/London"],
        consent=True,
    )
    db_session.add(lead)
    db_session.flush()

    done_no_analysis = Call(
        lead_id=lead.id,
        type="first_call",
        attempt=1,
        dedupe_key="first:+442079460322:1",
        status="done",
        outcome="Interested",
        scheduled_at=now,
        ended_at=now,
        analysis_received_at=None,
    )
    browser_call = Call(
        lead_id=lead.id,
        type="browser_test",
        attempt=1,
        dedupe_key="browser:test-1",
        status="done",
        outcome="Interested",
        scheduled_at=now,
        ended_at=now,
        analysis_received_at=now,
    )
    db_session.add_all([done_no_analysis, browser_call])
    db_session.commit()

    sent_ids: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent_ids.append(json.loads(request.content.decode("utf-8"))["call"]["id"])
        return httpx.Response(200)

    sync_settings = Settings(
        _env_file=None,
        DATABASE_URL=get_settings().database_url,
        CRM_INBOUND_SECRET="test-crm-inbound-secret",
        CRM_OUTBOUND_SECRET="test-crm-outbound-secret",
        CRM_WEBHOOK_URL="https://crm.example/webhook",
        PAYMENTS_SIGNING_SECRET="test-payments-secret",
        INTERNAL_API_KEY="test-internal-key",
    )
    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        # 2 minutes later: still waiting for analysis (up to 10 min)
        assert (
            run_crm_sync_tick(
                get_session_factory(),
                sync_settings,
                now=now + timedelta(minutes=2),
                http_client=http_client,
            )
            == 0
        )
        # 11 minutes later: sends done_no_analysis, NEVER sends browser_test
        assert (
            run_crm_sync_tick(
                get_session_factory(),
                sync_settings,
                now=now + timedelta(minutes=11),
                http_client=http_client,
            )
            == 1
        )

    assert sent_ids == [str(done_no_analysis.id)]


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

    assert run_worker_tick(get_session_factory(), provider, get_settings(), now=open_now) == 0
    assert len(provider.seen_keys) == 1

    run_stuck_call_cleanup(
        get_session_factory(), provider, get_settings(), now=open_now + timedelta(minutes=3)
    )
    assert len(provider.seen_keys) == 2
    assert provider.seen_keys[0] == provider.seen_keys[1]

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

    bad_body = json_bytes({"event": "call_ended", "call": {}})
    r_bad = client.post(
        "/v1/webhooks/retell",
        content=bad_body,
        headers={"X-Retell-Signature": "wrong", "Content-Type": "application/json"},
    )
    assert r_bad.status_code == 401

    analyzed_body = json_bytes(
        {
            "event": "call_analyzed",
            "call": {
                "call_id": "rcall_1",
                "metadata": {"call_id": str(call.id)},
                "disconnection_reason": "agent_hangup",
                "call_analysis": {
                    "call_summary": "Wants to start soon.",
                    "custom_analysis_data": {
                        "outcome": "Highly interested",
                        "wants_booking_link": True,
                    },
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

    r_dup = client.post(
        "/v1/webhooks/retell",
        content=analyzed_body,
        headers={
            "X-Retell-Signature": _retell_sign(analyzed_body, retell_secret),
            "Content-Type": "application/json",
        },
    )
    assert r_dup.status_code == 200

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
    assert call.wants_booking_link is True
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
    crm_secret = get_settings().crm_inbound_secret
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

    fu_body = json_bytes(
        {
            "event": "followup.done",
            "event_id": "followup-331",
            "external_id": "na-1",
            "advisor": "advisor@amdari.io",
        }
    )
    r = client.post(
        "/v1/webhooks/crm", content=fu_body, headers=signed_headers(crm_secret, fu_body)
    )
    assert r.status_code == 202
    db_session.expire_all()
    assert db_session.get(Call, retry.id).status == "cancelled"  # type: ignore[union-attr]


def test_payment_cancels_queued_first_call(client: TestClient, db_session: Session) -> None:
    crm_secret = get_settings().crm_inbound_secret
    pay_secret = get_settings().payments_signing_secret

    lead_body = json_bytes(_crm_lead_payload("evt-pc-lead", "pc-1", "+442079460903"))
    r1 = client.post(
        "/v1/webhooks/crm", content=lead_body, headers=signed_headers(crm_secret, lead_body)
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
            "lead": _crm_lead_payload("x", "pc-1", "+442079460903")["lead"],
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
            "lead": _crm_lead_payload("x", "pc-1", "+442079460903")["lead"],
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
    secret = get_settings().crm_inbound_secret
    body = json_bytes(_crm_lead_payload("evt-inv", "inv-1", "not-a-phone"))
    r = client.post("/v1/webhooks/crm", content=body, headers=signed_headers(secret, body))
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
        form_name="Clarity Session",
        crm_created_at=open_now - timedelta(minutes=12),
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
        "form_name",
        "form_time",
        "programme_info",
        "upcoming_sessions",
    }
    assert all(isinstance(v, str) for v in dyn.values())
    assert "Ada" in dyn["opening_line"]
    assert dyn["form_name"] == "Clarity Session"
    assert dyn["form_time"] == "12 minutes ago"
    # Knowledge files only have TODOs right now, so Tobi receives empty strings (never TODO text)
    assert "TODO" not in dyn["programme_info"]
    assert "TODO" not in dyn["upcoming_sessions"]
    assert "secret@example.com" not in str(dyn)
    assert "Secret wording" not in str(dyn)
    assert mask_phone("+447700900123") == "+44******0123"


def test_form_name_persists_from_crm_webhook(client: TestClient, db_session: Session) -> None:
    secret = get_settings().crm_inbound_secret
    body = json_bytes(
        _crm_lead_payload("evt-fn", "row-fn", "+442079460199", form_name="Free Career Call")
    )
    r = client.post("/v1/webhooks/crm", content=body, headers=signed_headers(secret, body))
    assert r.status_code == 202
    lead = db_session.query(Lead).filter_by(external_id="row-fn").one()
    assert lead.form_name == "Free Career Call"


def test_config_validation_for_modes() -> None:
    s_live = Settings(
        _env_file=None,
        DATABASE_URL="postgresql+psycopg://localhost/db",
        CRM_INBOUND_SECRET="a",
        CRM_WEBHOOK_URL="https://crm.example/hook",
        CRM_OUTBOUND_SECRET="",
        PAYMENTS_SIGNING_SECRET="b",
        INTERNAL_API_KEY="c",
        RETELL_API_KEY="",
        CALL_MODE="live",
    )
    with pytest.raises(ValueError, match="CRM_OUTBOUND_SECRET"):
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


def test_simulate_routes_and_resend_to_crm(
    client: TestClient, db_session: Session, monkeypatch
) -> None:
    headers = {"X-Internal-Api-Key": "test-internal-key", "X-User-Email": "admin@amdari.io"}
    open_now = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
    ingest_lead_created(
        db_session,
        LeadCreatedEvent(
            event_id="evt-rs-1",
            lead=LeadPayload(
                external_id="rs-1",
                first_name="Ada",
                phone="+442079460970",
                country="GB",
                consent=True,
            ),
        ),
        now=open_now,
    )
    call = db_session.query(Call).one()
    call.status = "done"
    call.outcome = "Interested"
    call.crm_synced_at = open_now
    call.crm_attempts = 2
    db_session.commit()

    r_resend = client.post(f"/internal/calls/{call.id}/resend-to-crm", headers=headers)
    assert r_resend.status_code == 200
    db_session.expire_all()
    call = db_session.get(Call, call.id)  # type: ignore[assignment]
    assert call.crm_synced_at is None
    assert call.crm_attempts == 0

    monkeypatch.setenv("CALL_MODE", "live")
    get_settings.cache_clear()
    r = client.post("/internal/demo/lead", json={"name": "Ada"}, headers=headers)
    assert r.status_code == 404
    assert client.post("/internal/browser-test", headers=headers).status_code == 404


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
