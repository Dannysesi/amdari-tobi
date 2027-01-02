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
from app.models import Call, Lead, Suppression
from app.schemas import CrmLeadCreatedEvent, CrmLeadObject
from app.security import compute_signature, mask_phone, verify_signed_request
from app.services.crm_convert import (
    build_crm_call_completed,
    crm_call_type,
    crm_duration_minutes,
    crm_transcript,
    normalize_worry,
)
from app.services.crm_sync import run_crm_sync_tick
from app.services.eligibility import can_call, get_or_create_settings
from app.services.intake import ingest_lead_created
from app.services.outcomes import build_dynamic_variables
from app.voice.base import VoiceCallSnapshot, VoiceTransientError
from app.voice.fake import FakeVoiceProvider
from app.worker import run_stuck_call_cleanup, run_worker_tick
from tests.conftest import json_bytes, signed_headers


def _crm_lead_payload(
    event_id: str, lead_id: str, phone: str = "+442079460123", **extra: object
) -> dict:
    lead: dict[str, object] = {
        "leadId": lead_id,
        "firstName": "Ada",
        "lastName": "Marsh",
        "email": "ada@example.com",
        "phone": phone,
        "country": "GB",
        "region": "EU",
        "src": "Job Lab",
        "formName": "Job Lab",
        "path": "Data Analytics",
        "timeline": "As soon as possible",
        "submittedAt": "2026-12-24T12:00:00Z",
        "eligibleAt": "2026-12-24T12:00:00Z",
        "held": False,
        "noConsent": False,
        "consentWording": "I agree to AI calls.",
        "consentAt": "2026-12-24T11:59:00Z",
        "consentSource": "https://example.com/form",
    }
    lead.update(extra)
    return {
        "event": "lead.created",
        "event_id": event_id,
        "occurred_at": "2026-12-24T12:00:00Z",
        "lead": lead,
    }


def _lead_evt(
    event_id: str, lead_id: str, phone: str = "+442079460123", **extra: object
) -> CrmLeadCreatedEvent:
    return CrmLeadCreatedEvent.model_validate(_crm_lead_payload(event_id, lead_id, phone, **extra))


def _retell_sign(raw: bytes, secret: str) -> str:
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


def test_crm_convert_helpers_and_flat_payload(db_session: Session) -> None:
    assert crm_call_type("first_call") == "First call"
    assert crm_call_type("callback") == "First call"
    assert crm_call_type("onboarding") == "Onboarding call"
    assert normalize_worry("The cost is high") == "price"
    assert normalize_worry("I work long shifts") == "time"
    assert normalize_worry("Need visa sponsorship") == "visa"
    assert normalize_worry("More curriculum info") == "info"
    assert normalize_worry("price") == "price"
    assert normalize_worry("") == ""
    assert crm_duration_minutes(0, "No answer") == 0
    assert crm_duration_minutes(125, "No answer") == 0
    assert crm_duration_minutes(61, "Interested") == 2
    assert crm_transcript(
        [{"speaker": "agent", "text": "Hi"}, {"speaker": "user", "text": "Hey"}]
    ) == [
        ["Amdari", "Hi"],
        ["Prospect", "Hey"],
    ]

    lead = Lead(
        external_id="L-CONVERT",
        first_name="Ada",
        phone_e164="+442079460123",
        email="ada@example.com",
    )
    db_session.add(lead)
    db_session.flush()
    call = Call(
        lead_id=lead.id,
        type="first_call",
        attempt=1,
        dedupe_key="first:+442079460123:1",
        status="done",
        outcome="Highly interested",
        summary="Wants to start soon.",
        main_concern="The cost is tight",
        duration_seconds=125,
        recording_url="https://retell.example/rec.mp3",
        transcript=[{"speaker": "agent", "text": "Hi"}, {"speaker": "user", "text": "Yes"}],
        scheduled_at=datetime(2026, 12, 24, 13, 0, tzinfo=UTC),
        ended_at=datetime(2026, 12, 24, 13, 3, tzinfo=UTC),
    )
    db_session.add(call)
    db_session.flush()

    payload = build_crm_call_completed(call, lead)
    assert payload["event"] == "call.completed"
    assert payload["event_id"] == f"call-completed-{call.id}"
    assert payload["leadId"] == "L-CONVERT"
    assert payload["callType"] == "First call"
    assert payload["worry"] == "price"
    assert payload["duration"] == 3
    assert payload["hasRecording"] is True
    assert payload["transcript"] == [["Amdari", "Hi"], ["Prospect", "Yes"]]
    assert "recording_url" not in json.dumps(payload)


def test_duplicate_event_and_same_phone_create_one_call(
    client: TestClient, db_session: Session
) -> None:
    secret = get_settings().crm_inbound_secret
    body1 = json_bytes(_crm_lead_payload("evt-1", "L-1", "+442079460123"))
    r1 = client.post("/v1/webhooks/crm", content=body1, headers=signed_headers(secret, body1))
    assert r1.status_code == 202
    first_call_id = r1.json()["call_id"]

    r2 = client.post("/v1/webhooks/crm", content=body1, headers=signed_headers(secret, body1))
    assert r2.status_code == 200
    assert r2.json()["deduplicated"] is True

    body3 = json_bytes(_crm_lead_payload("evt-2", "L-2", "+44 20 7946 0123"))
    r3 = client.post("/v1/webhooks/crm", content=body3, headers=signed_headers(secret, body3))
    assert r3.status_code == 200
    assert r3.json()["deduplicated"] is True
    assert r3.json()["call_id"] == first_call_id
    assert db_session.query(Call).count() == 1


def test_strict_no_consent_and_held_lead_and_eligible_at(
    client: TestClient, db_session: Session
) -> None:
    secret = get_settings().crm_inbound_secret

    # noConsent missing -> blocked
    b_missing = json_bytes(_crm_lead_payload("evt-nc-1", "L-NC-1", "+442079460131", noConsent=None))
    r1 = client.post(
        "/v1/webhooks/crm", content=b_missing, headers=signed_headers(secret, b_missing)
    )
    assert r1.status_code == 202
    assert r1.json()["status"] == "blocked"
    assert r1.json()["reason"] == "Did not agree to be called"

    # noConsent true -> blocked
    b_true = json_bytes(_crm_lead_payload("evt-nc-2", "L-NC-2", "+442079460132", noConsent=True))
    r2 = client.post("/v1/webhooks/crm", content=b_true, headers=signed_headers(secret, b_true))
    assert r2.status_code == 202
    assert r2.json()["status"] == "blocked"

    # held: true -> blocked
    b_held = json_bytes(_crm_lead_payload("evt-held", "L-HELD-1", "+442079460133", held=True))
    r3 = client.post("/v1/webhooks/crm", content=b_held, headers=signed_headers(secret, b_held))
    assert r3.status_code == 202
    assert r3.json()["status"] == "blocked"
    assert r3.json()["reason"] == "Lead is held"

    # Released later: submittedAt 8 days ago, eligibleAt NOW -> NOT blocked as Old lead!
    now = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
    evt_rel = _lead_evt(
        "evt-rel",
        "L-REL-1",
        "+442079460134",
        submittedAt=(now - timedelta(days=8)).isoformat(),
        eligibleAt=now.isoformat(),
        held=False,
    )
    ingest_lead_created(db_session, evt_rel, now=now)
    lead = db_session.query(Lead).filter_by(external_id="L-REL-1").one()
    call = db_session.query(Call).filter_by(lead_id=lead.id).one()
    res = can_call(db_session, call, lead, get_or_create_settings(db_session), now, mode="live")
    assert res.decision == "ok"


def test_crm_webhook_validation_404_and_dnc(client: TestClient, db_session: Session) -> None:
    secret = get_settings().crm_inbound_secret
    body = json_bytes(_crm_lead_payload("evt-sig", "L-SIG"))

    assert (
        client.post(
            "/v1/webhooks/crm",
            content=body,
            headers={"X-Timestamp": str(int(time.time())), "X-Signature": "deadbeef"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/v1/webhooks/crm",
            content=body,
            headers=signed_headers(secret, body, ts=int(time.time()) - 600),
        ).status_code
        == 401
    )

    bad_payload = json_bytes({"event": "lead.created", "event_id": "bad-1", "lead": {}})
    assert (
        client.post(
            "/v1/webhooks/crm", content=bad_payload, headers=signed_headers(secret, bad_payload)
        ).status_code
        == 422
    )

    fu_missing = json_bytes({"event": "followup.done", "event_id": "fu-404", "leadId": "nope"})
    assert (
        client.post(
            "/v1/webhooks/crm", content=fu_missing, headers=signed_headers(secret, fu_missing)
        ).status_code
        == 404
    )

    lead_body = json_bytes(_crm_lead_payload("evt-dnc-src", "L-DNC-CRM", "+442079460333"))
    assert (
        client.post(
            "/v1/webhooks/crm", content=lead_body, headers=signed_headers(secret, lead_body)
        ).status_code
        == 202
    )
    dnc_body = json_bytes(
        {"event": "lead.do_not_call", "event_id": "dnc-ok", "leadId": "L-DNC-CRM"}
    )
    assert (
        client.post(
            "/v1/webhooks/crm", content=dnc_body, headers=signed_headers(secret, dnc_body)
        ).status_code
        == 202
    )
    assert db_session.query(Suppression).filter_by(phone_e164="+442079460333").count() == 1
    assert db_session.query(Call).one().status == "cancelled"
    assert (
        client.post(
            "/v1/webhooks/crm", content=dnc_body, headers=signed_headers(secret, dnc_body)
        ).status_code
        == 200
    )


def test_crm_sync_sends_only_done_calls_and_retries(db_session: Session) -> None:
    open_now = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
    ingest_lead_created(
        db_session, _lead_evt("evt-crm-retry", "L-8841", "+442079460321"), now=open_now
    )
    call_id = db_session.query(Call).one().id

    # Add a blocked call and browser_test call — neither must EVER be sent to CRM
    b_lead = Lead(external_id="L-BLK", first_name="Sam", phone_e164=None)
    db_session.add(b_lead)
    db_session.flush()
    db_session.add_all(
        [
            Call(
                lead_id=b_lead.id,
                type="first_call",
                attempt=1,
                dedupe_key="first:invalid:L-BLK:1",
                status="blocked",
                block_reason="Invalid phone number",
                scheduled_at=open_now,
            ),
            Call(
                lead_id=b_lead.id,
                type="browser_test",
                attempt=1,
                dedupe_key="browser:test-1",
                status="done",
                outcome="Interested",
                scheduled_at=open_now,
                ended_at=open_now,
                analysis_received_at=open_now,
            ),
        ]
    )
    db_session.commit()

    assert (
        run_worker_tick(get_session_factory(), FakeVoiceProvider(), get_settings(), now=open_now)
        == 1
    )
    db_session.expire_all()
    call = db_session.get(Call, call_id)
    assert call is not None and call.status == "done"
    call.analysis_received_at = open_now
    db_session.commit()

    received: list[dict] = []
    mode = {"fail": True}

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://crm.example/api/webhooks/ai-calls"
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
        received.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"ok": True})

    sync_settings = Settings(
        _env_file=None,
        DATABASE_URL=get_settings().database_url,
        CRM_INBOUND_SECRET="test-crm-inbound-secret",
        CRM_OUTBOUND_SECRET="test-crm-outbound-secret",
        CRM_URL="https://crm.example",
        INTERNAL_API_KEY="test-internal-key",
    )

    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        now_ts = datetime.now(UTC)
        assert (
            run_crm_sync_tick(
                get_session_factory(), sync_settings, now=now_ts, http_client=http_client
            )
            == 0
        )
        db_session.expire_all()
        assert db_session.get(Call, call_id).crm_attempts == 1  # type: ignore[union-attr]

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
        # Never resends twice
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
    assert received[0]["leadId"] == "L-8841"
    assert received[0]["callId"] == str(call_id)
    assert received[0]["callType"] == "First call"


def test_two_workers_at_once_claim_only_one_call(db_session: Session) -> None:
    open_now = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
    ingest_lead_created(db_session, _lead_evt("evt-race", "L-RACE", "+442079460444"), now=open_now)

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
        results.append(
            run_worker_tick(get_session_factory(), provider, get_settings(), now=open_now)
        )

    t1, t2 = threading.Thread(target=worker), threading.Thread(target=worker)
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
        db_session, _lead_evt("evt-crash", "L-CRASH", "+442079460777"), now=open_now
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
    assert run_worker_tick(get_session_factory(), provider, get_settings(), now=open_now) == 1
    assert len(provider.seen_keys) == 1
    assert run_worker_tick(get_session_factory(), provider, get_settings(), now=open_now) == 0
    run_stuck_call_cleanup(
        get_session_factory(), provider, get_settings(), now=open_now + timedelta(minutes=3)
    )
    assert len(provider.seen_keys) == 2
    assert provider.seen_keys[0] == provider.seen_keys[1]
    run_stuck_call_cleanup(
        get_session_factory(), provider, get_settings(), now=open_now + timedelta(minutes=31)
    )
    db_session.expire_all()
    assert db_session.query(Call).one().status == "needs_review"


def test_payment_confirmed_via_crm_webhook_cancels_first_call(
    client: TestClient, db_session: Session
) -> None:
    secret = get_settings().crm_inbound_secret
    lead_body = json_bytes(_crm_lead_payload("evt-pc-lead", "L-PC-1", "+442079460903"))
    r1 = client.post(
        "/v1/webhooks/crm", content=lead_body, headers=signed_headers(secret, lead_body)
    )
    assert r1.status_code == 202
    first_id = r1.json()["call_id"]

    # Old /v1/events/payment-confirmed route is gone!
    assert client.post("/v1/events/payment-confirmed", content=b"{}").status_code == 404

    pay_body = json_bytes(
        {
            "event": "payment.confirmed",
            "event_id": "evt-pc-ok",
            "payment": {
                "payment_id": "pay-ok",
                "status": "successful",
                "amount_minor": 50000,
                "currency": "GBP",
            },
            "lead": _crm_lead_payload("x", "L-PC-1", "+442079460903")["lead"],
        }
    )
    r_ok = client.post(
        "/v1/webhooks/crm", content=pay_body, headers=signed_headers(secret, pay_body)
    )
    assert r_ok.status_code == 202
    db_session.expire_all()
    assert db_session.get(Call, first_id).status == "cancelled"  # type: ignore[union-attr]
    assert db_session.query(Call).filter_by(type="onboarding").count() == 1


def test_dynamic_variables_filter_out_past_sessions(db_session: Session) -> None:
    open_now = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
    lead = Lead(
        external_id="L-DV",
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
    settings_row.programme_info = {"Data Analytics": "Hands-on mentor-led projects."}
    settings_row.upcoming_sessions = [
        {"title": "Old Session", "start_at": "2026-12-20T18:00:00Z", "label": "Past"},
        {
            "title": "Next Clarity",
            "start_at": "2026-12-28T18:00:00Z",
            "label": "Mon 28 Dec 18:00 UTC",
        },
    ]
    dyn = build_dynamic_variables(lead, call, settings_row, open_now)
    assert dyn["programme_info"] == "Hands-on mentor-led projects."
    assert "Next Clarity" in dyn["upcoming_sessions"]
    assert "Old Session" not in dyn["upcoming_sessions"]
    assert dyn["form_time"] == "12 minutes ago"
    assert "secret@example.com" not in str(dyn)
    assert mask_phone("+447700900123") == "+44******0123"


def test_webhook_retell_and_auto_pause_and_followup(
    client: TestClient, db_session: Session
) -> None:
    retell_secret = get_settings().retell_api_key
    crm_secret = get_settings().crm_inbound_secret
    open_now = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
    ingest_lead_created(db_session, _lead_evt("evt-na-1", "L-NA-1", "+442079460902"), now=open_now)
    call1 = db_session.query(Call).one()

    # Bad signature -> 401
    assert (
        client.post(
            "/v1/webhooks/retell",
            content=json_bytes({"event": "call_ended", "call": {}}),
            headers={"X-Retell-Signature": "wrong"},
        ).status_code
        == 401
    )

    # No answer queues attempt 2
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
        headers={"X-Retell-Signature": _retell_sign(ended_body, retell_secret)},
    )
    db_session.expire_all()
    retry = db_session.query(Call).filter(Call.attempt == 2).one()
    assert retry.status == "queued"

    # Follow-up cancels queued retry
    fu_body = json_bytes(
        {"event": "followup.done", "event_id": "fu-na", "leadId": "L-NA-1", "advisor": "a@b.io"}
    )
    assert (
        client.post(
            "/v1/webhooks/crm", content=fu_body, headers=signed_headers(crm_secret, fu_body)
        ).status_code
        == 202
    )
    db_session.expire_all()
    assert db_session.get(Call, retry.id).status == "cancelled"  # type: ignore[union-attr]

    # Credit exhausted pauses the system
    ingest_lead_created(db_session, _lead_evt("evt-ce", "L-CE", "+442079460904"), now=open_now)
    ce_call = (
        db_session.query(Call)
        .filter_by(lead_id=db_session.query(Lead).filter_by(external_id="L-CE").one().id)
        .one()
    )
    ce_body = json_bytes(
        {
            "event": "call_ended",
            "call": {
                "call_id": "rcall_ce",
                "metadata": {"call_id": str(ce_call.id)},
                "disconnection_reason": "credit_exhausted",
            },
        }
    )
    client.post(
        "/v1/webhooks/retell",
        content=ce_body,
        headers={"X-Retell-Signature": _retell_sign(ce_body, retell_secret)},
    )
    db_session.expire_all()
    assert get_or_create_settings(db_session).paused is True


def test_config_validation_uses_crm_url_and_no_payments_secret() -> None:
    s_live = Settings(
        _env_file=None,
        DATABASE_URL="postgresql+psycopg://localhost/db",
        CRM_INBOUND_SECRET="a",
        CRM_URL="https://crm.example",
        CRM_OUTBOUND_SECRET="",
        INTERNAL_API_KEY="c",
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
        db_session, _lead_evt("evt-tm", "L-TM", "+442079460222"), now=open_now
    )
    assert res.status == "blocked"
    assert res.reason == "Not a test number"


def test_opening_line_and_na_start_validation(client: TestClient) -> None:
    headers = {"X-Internal-Api-Key": "test-internal-key"}
    assert (
        client.put(
            "/internal/settings", json={"opening_line": "Hi there"}, headers=headers
        ).status_code
        == 422
    )
    assert (
        client.put("/internal/settings", json={"na_start": "14:00:00"}, headers=headers).status_code
        == 422
    )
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
    _ = CrmLeadObject  # keep import checked


def test_recurring_upcoming_sessions_validation_and_formatting(
    client: TestClient,
) -> None:
    from app.services.outcomes import _future_sessions_text, _next_recurring_occurrence

    headers = {"X-Internal-Api-Key": "test-internal-key"}
    payload = {
        "upcoming_sessions": [
            {
                "title": "Data Tech Career",
                "recurrence": {
                    "frequency": "weekly",
                    "days": ["monday"],
                    "time": "19:00",
                    "timezone": "Europe/London",
                },
                "label": "Every Monday, 7pm UK time, online, free",
            },
            {
                "title": "Tech Career",
                "recurrence": {
                    "frequency": "daily",
                    "times": ["13:00", "15:00", "18:00"],
                    "timezone": "Europe/London",
                },
                "label": "Every day, 1pm, 3pm and 6pm UK time, online, free",
            },
            {
                "title": "Past One-Off",
                "start_at": "2026-12-20T18:00:00Z",
                "label": "Old",
            },
            {
                "title": "Future One-Off",
                "start_at": "2027-01-05T18:00:00Z",
                "label": "Tuesday 5 January, 6pm UK time, online, free",
            },
        ]
    }
    res = client.put("/internal/settings", json=payload, headers=headers)
    assert res.status_code == 200
    saved = res.json()["upcoming_sessions"]
    assert len(saved) == 4
    assert saved[0]["recurrence"]["days"] == ["monday"]
    assert saved[1]["recurrence"]["times"] == ["13:00", "15:00", "18:00"]

    # Reject invalid shapes
    assert (
        client.put(
            "/internal/settings",
            json={"upcoming_sessions": [{"title": "Missing schedule"}]},
            headers=headers,
        ).status_code
        == 422
    )
    assert (
        client.put(
            "/internal/settings",
            json={
                "upcoming_sessions": [
                    {
                        "title": "Bad weekly",
                        "recurrence": {"frequency": "weekly", "time": "19:00"},
                    }
                ]
            },
            headers=headers,
        ).status_code
        == 422
    )
    assert (
        client.put(
            "/internal/settings",
            json={
                "upcoming_sessions": [
                    {
                        "title": "Bad timezone",
                        "recurrence": {
                            "frequency": "daily",
                            "time": "13:00",
                            "timezone": "Not/AZone",
                        },
                    }
                ]
            },
            headers=headers,
        ).status_code
        == 422
    )

    now_winter = datetime(2026, 12, 24, 14, 0, tzinfo=UTC)  # Thu 14:00 GMT
    text = _future_sessions_text(saved, now_winter)
    assert "Data Tech Career: Every Monday, 7pm UK time, online, free" in text
    assert "Tech Career: Every day, 1pm, 3pm and 6pm UK time, online, free" in text
    assert "Future One-Off: Tuesday 5 January, 6pm UK time, online, free" in text
    assert "Past One-Off" not in text

    # Daily next occurrence picks 15:00 GMT on same day when it's 14:00 GMT
    next_daily_utc, _ = _next_recurring_occurrence(saved[1]["recurrence"], now_winter)
    assert next_daily_utc == datetime(2026, 12, 24, 15, 0, tzinfo=UTC)

    # Weekly Monday 19:00 during BST (summer = UTC+1) maps to 18:00 UTC
    now_summer = datetime(2027, 7, 1, 10, 0, tzinfo=UTC)  # Thu in BST
    next_weekly_utc, tz = _next_recurring_occurrence(saved[0]["recurrence"], now_summer)
    assert next_weekly_utc == datetime(2027, 7, 5, 18, 0, tzinfo=UTC)
    auto_label = _future_sessions_text(
        [{"title": "No Label", "recurrence": saved[0]["recurrence"]}], now_summer
    )
    assert "No Label: Mon 05 Jul at 19:00 BST" == auto_label


def test_clean_form_name_and_machine_only_no_answer(db_session: Session) -> None:
    from app.services.outcomes import apply_call_result, clean_form_name
    from app.voice.base import VoiceCallSnapshot

    assert clean_form_name("Job Lab form") == "Job Lab"
    assert clean_form_name("Job Lab FORM ") == "Job Lab"
    assert clean_form_name("Clarity Session Form") == "Clarity Session"
    assert clean_form_name("Job Lab") == "Job Lab"
    assert clean_form_name("Platform") == "Platform"
    assert clean_form_name("   ") == "enquiry"

    open_now = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
    evt = _lead_evt("evt-form-strip", "L-FS-1", "+442079460777")
    evt.lead.formName = "Data Science form"
    res = ingest_lead_created(db_session, evt, now=open_now)
    call = db_session.get(Call, res.call_id)
    lead = db_session.get(Lead, call.lead_id)
    assert lead.form_name == "Data Science"

    # Even if an existing DB row still has trailing "form", dynamic vars strip it
    lead.form_name = "Career Clarity Form"
    dyn = build_dynamic_variables(lead, call, get_or_create_settings(db_session), open_now)
    assert dyn["form_name"] == "Career Clarity"

    # agent_hangup + reached_person=False => No answer (e.g. call screener)
    apply_call_result(
        db_session,
        call,
        VoiceCallSnapshot(
            provider_call_id="retell_screen_1",
            status="ended",
            disconnection_reason="agent_hangup",
            started_at=open_now,
            ended_at=open_now + timedelta(seconds=18),
            duration_seconds=18,
            analysis={"outcome": "Undecided", "reached_person": False},
        ),
        event_name="call_analyzed",
        external_event_id="retell:call_analyzed:retell_screen_1",
        now=open_now + timedelta(seconds=20),
    )
    assert call.status == "done"
    assert call.outcome == "No answer"

    # agent_hangup + in_voicemail=True => No answer (even without reached_person)
    evt2 = _lead_evt("evt-vm-1", "L-VM-1", "+442079460778")
    res2 = ingest_lead_created(db_session, evt2, now=open_now)
    call2 = db_session.get(Call, res2.call_id)
    apply_call_result(
        db_session,
        call2,
        VoiceCallSnapshot(
            provider_call_id="retell_vm_1",
            status="ended",
            disconnection_reason="agent_hangup",
            started_at=open_now,
            ended_at=open_now + timedelta(seconds=12),
            duration_seconds=12,
            analysis={"outcome": "Interested", "in_voicemail": True},
        ),
        event_name="call_analyzed",
        external_event_id="retell:call_analyzed:retell_vm_1",
        now=open_now + timedelta(seconds=14),
    )
    assert call2.status == "done"
    assert call2.outcome == "No answer"


def test_retention_cleanup_preserves_outcomes_and_recent_data(db_session: Session) -> None:
    from app.models import Event
    from app.services.retention import run_retention_cleanup

    now = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)
    old_time = now - timedelta(days=51)
    recent_time = now - timedelta(days=10)

    lead = Lead(
        external_id="L-RET-1",
        first_name="Ret",
        phone_e164="+442079460888",
        country="GB",
        region="EU",
        timezones=["Europe/London"],
        consent=True,
    )
    db_session.add(lead)
    db_session.flush()

    old_call = Call(
        lead_id=lead.id,
        type="first_call",
        attempt=1,
        dedupe_key="first:+442079460888:1",
        status="done",
        outcome="Interested",
        summary="Kept summary",
        transcript=[{"speaker": "agent", "text": "old transcript"}],
        recording_url="https://example.com/old.wav",
        scheduled_at=old_time,
        ended_at=old_time,
        created_at=old_time,
    )
    recent_call = Call(
        lead_id=lead.id,
        type="callback",
        attempt=1,
        dedupe_key="callback:ret:1",
        status="done",
        outcome="Highly interested",
        summary="Recent summary",
        transcript=[{"speaker": "agent", "text": "recent transcript"}],
        recording_url="https://example.com/recent.wav",
        scheduled_at=recent_time,
        ended_at=recent_time,
        created_at=recent_time,
    )
    old_event = Event(
        direction="CRM → Calls",
        name="lead.created",
        person="Ret",
        payload={"raw": "old"},
        result="Queued",
        created_at=old_time,
    )
    recent_event = Event(
        direction="CRM → Calls",
        name="lead.created",
        person="Ret",
        payload={"raw": "recent"},
        result="Queued",
        created_at=recent_time,
    )
    db_session.add_all([old_call, recent_call, old_event, recent_event])
    db_session.commit()

    stats = run_retention_cleanup(db_session, retention_days=50, now=now)
    assert stats == {"calls_cleared": 1, "events_cleared": 1}

    db_session.refresh(old_call)
    db_session.refresh(recent_call)
    db_session.refresh(old_event)
    db_session.refresh(recent_event)

    assert old_call.transcript is None
    assert old_call.recording_url is None
    assert old_call.outcome == "Interested"
    assert old_call.summary == "Kept summary"
    assert recent_call.transcript is not None
    assert recent_call.recording_url == "https://example.com/recent.wav"
    assert old_event.payload is None
    assert old_event.result == "Queued"
    assert recent_event.payload == {"raw": "recent"}


def test_load_programme_info_matches_aliases_and_disambiguates() -> None:
    from app.services.outcomes import load_programme_info

    da = load_programme_info("Data Analytics")
    assert "AIDA-CE" in da or "AI-Powered Data Analytics" in da
    assert "16 weeks" in da

    ds = load_programme_info("Data Science")
    assert "machine learning" in ds.lower()
    assert "16 weeks" in ds
    assert "AIDA-CE" not in ds

    soti = load_programme_info("SOTI-CE")
    assert "SOC" in soti and "16 weeks" in soti

    itara = load_programme_info("IT Audit")
    assert "internal controls" in itara.lower()

    grc = load_programme_info("GRC")
    assert "AI governance" in grc

    cyber = load_programme_info("Cybersecurity")
    assert "SOTI-CE" in cyber and "ITARA-CE" in cyber and "GRC-AIG-CE" in cyber

    assert load_programme_info("Construction Project Management") != ""
    assert load_programme_info("Analytics Engineering") != ""
    assert load_programme_info("Project Management") != ""
    assert load_programme_info("Business Analysis") != ""


def test_normalize_database_url_for_railway(monkeypatch) -> None:
    from app.config import Settings

    s1 = Settings(DATABASE_URL="postgres://u:p@host:5432/railway")
    s2 = Settings(DATABASE_URL="postgresql://u:p@host:5432/railway")
    s3 = Settings(DATABASE_URL="postgresql+psycopg://u:p@host:5432/railway")
    assert s1.database_url == "postgresql+psycopg://u:p@host:5432/railway"
    assert s2.database_url == "postgresql+psycopg://u:p@host:5432/railway"
    assert s3.database_url == "postgresql+psycopg://u:p@host:5432/railway"
