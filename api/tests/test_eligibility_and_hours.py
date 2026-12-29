from __future__ import annotations

from datetime import UTC, datetime, time

from sqlalchemy.orm import Session

from app.models import Call, Lead, Suppression
from app.services.eligibility import can_call, get_or_create_settings
from app.services.scheduling import is_within_calling_hours, next_allowed_time, parse_phone


def _make_lead(
    db: Session,
    *,
    external_id: str = "ext-1",
    phone_e164: str | None = "+447700900123",
    country: str | None = "GB",
    region: str = "EU",
    timezones: list[str] | None = None,
    consent: bool = True,
    consent_wording: str | None = "I agree to AI calls.",
    consent_at: datetime | None = datetime(2026, 12, 24, 10, 0, tzinfo=UTC),
    consent_source: str | None = "https://amdari.io/form",
) -> Lead:
    lead = Lead(
        external_id=external_id,
        first_name="Ada",
        last_name="Marsh",
        phone_e164=phone_e164,
        country=country,
        region=region,
        timezones=["Europe/London"] if timezones is None else timezones,
        consent=consent,
        consent_wording=consent_wording,
        consent_at=consent_at,
        consent_source=consent_source,
    )
    db.add(lead)
    db.flush()
    return lead


def _make_call(lead: Lead) -> Call:
    return Call(
        lead_id=lead.id,
        type="first_call",
        attempt=1,
        dedupe_key=f"first:{lead.phone_e164 or lead.external_id}:1",
        status="queued",
        scheduled_at=datetime(2026, 12, 24, 13, 0, tzinfo=UTC),
    )


def test_can_call_all_blocked_and_wait_reasons(db_session: Session) -> None:
    settings_row = get_or_create_settings(db_session)
    # 2026-12-24 13:00 UTC == 14:00 WAT (inside UK 12:00-21:00 WAT and 13:00 GMT)
    open_now = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)

    # 1. Test mode blocks unlisted numbers
    lead_ok = _make_lead(db_session, external_id="t1")
    res = can_call(
        db_session,
        _make_call(lead_ok),
        lead_ok,
        settings_row,
        open_now,
        mode="test",
        test_numbers={"+447700900999"},
    )
    assert res.decision == "blocked"
    assert res.reason == "Not a test number"

    # Test mode allows listed number
    res_allowed = can_call(
        db_session,
        _make_call(lead_ok),
        lead_ok,
        settings_row,
        open_now,
        mode="test",
        test_numbers={"+447700900123"},
    )
    assert res_allowed.decision == "ok"

    # 2. Invalid phone number
    lead_bad_phone = _make_lead(db_session, external_id="t2", phone_e164=None)
    res = can_call(db_session, _make_call(lead_bad_phone), lead_bad_phone, settings_row, open_now)
    assert res.decision == "blocked"
    assert res.reason == "Invalid phone number"

    # 3. Suppression list
    db_session.add(Suppression(phone_e164="+447700900555", reason="DNC"))
    db_session.flush()
    lead_suppressed = _make_lead(db_session, external_id="t3", phone_e164="+447700900555")
    res = can_call(db_session, _make_call(lead_suppressed), lead_suppressed, settings_row, open_now)
    assert res.decision == "blocked"
    assert res.reason == "On the do not call list"

    # 4a. Consent false
    lead_no_consent = _make_lead(
        db_session, external_id="t4", phone_e164="+447700900124", consent=False
    )
    res = can_call(db_session, _make_call(lead_no_consent), lead_no_consent, settings_row, open_now)
    assert res.decision == "blocked"
    assert res.reason == "Did not agree to be called"

    # 4b. Live mode checks consent boolean only (metadata optional for now)
    lead_missing_meta = _make_lead(
        db_session,
        external_id="t5",
        phone_e164="+447700900125",
        consent=True,
        consent_wording=None,
        consent_at=None,
        consent_source=None,
    )
    res = can_call(
        db_session,
        _make_call(lead_missing_meta),
        lead_missing_meta,
        settings_row,
        open_now,
        mode="live",
    )
    assert res.decision == "ok"

    # 5. Live mode country not enabled
    lead_us = _make_lead(
        db_session,
        external_id="t6",
        phone_e164="+12125550101",
        country="US",
        region="NA",
        timezones=["America/New_York"],
    )
    res = can_call(
        db_session,
        _make_call(lead_us),
        lead_us,
        settings_row,
        datetime(2026, 12, 24, 17, 0, tzinfo=UTC),
        mode="live",
    )
    assert res.decision == "blocked"
    assert res.reason == "Country not switched on"

    # 6. System paused -> wait
    settings_row.paused = True
    settings_row.pause_reason = "Manual pause"
    res = can_call(db_session, _make_call(lead_ok), lead_ok, settings_row, open_now)
    assert res.decision == "wait"
    assert res.reason == "Manual pause"
    settings_row.paused = False
    settings_row.pause_reason = None

    # 7a. Unknown timezone -> blocked
    lead_no_tz = _make_lead(
        db_session, external_id="t7", phone_e164="+447700900126", timezones=[]
    )
    res = can_call(db_session, _make_call(lead_no_tz), lead_no_tz, settings_row, open_now)
    assert res.decision == "blocked"
    assert res.reason == "Timezone unknown"

    # 7b. Outside calling hours -> wait until next opening
    too_early = datetime(2026, 12, 24, 8, 0, tzinfo=UTC)  # 09:00 WAT, 08:00 GMT
    res = can_call(db_session, _make_call(lead_ok), lead_ok, settings_row, too_early)
    assert res.decision == "wait"
    assert res.wait_until == datetime(2026, 12, 24, 11, 0, tzinfo=UTC)  # 12:00 WAT


def test_la_number_at_1400_nigerian_time_waits(db_session: Session) -> None:
    settings_row = get_or_create_settings(db_session)
    parsed = parse_phone("+13105550123", "US")
    assert parsed.valid
    assert parsed.region == "NA"
    assert "America/Los_Angeles" in parsed.timezones

    # 2026-12-24 13:00 UTC == 14:00 WAT == 05:00 PST (Los Angeles)
    at_1400_wat = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
    assert not is_within_calling_hours(at_1400_wat, parsed.region, parsed.timezones, settings_row)

    next_open = next_allowed_time(at_1400_wat, parsed.region, parsed.timezones, settings_row)
    # 17:00 UTC == 18:00 WAT == 09:00 PST
    assert next_open == datetime(2026, 12, 24, 17, 0, tzinfo=UTC)


def test_uk_and_us_hours_across_dst_changes(db_session: Session) -> None:
    settings_row = get_or_create_settings(db_session)
    settings_row.na_start = time(17, 0)
    settings_row.na_end = time(21, 0)

    # UK DST spring forward: 2026-03-29 01:00 UTC -> BST (UTC+1)
    # At 11:00 UTC: 12:00 WAT AND 12:00 BST -> allowed!
    uk_summer = datetime(2026, 3, 29, 11, 0, tzinfo=UTC)
    assert is_within_calling_hours(uk_summer, "EU", ["Europe/London"], settings_row)

    # UK winter (GMT): 2026-10-25 10:30 UTC -> 11:30 WAT -> waits until 11:00 UTC (12:00 WAT)
    uk_winter = datetime(2026, 10, 25, 10, 30, tzinfo=UTC)
    assert not is_within_calling_hours(uk_winter, "EU", ["Europe/London"], settings_row)
    assert next_allowed_time(uk_winter, "EU", ["Europe/London"], settings_row) == datetime(
        2026, 10, 25, 11, 0, tzinfo=UTC
    )

    # US LA summer (PDT, UTC-7): 2026-07-01 16:00 UTC == 17:00 WAT == 09:00 PDT -> allowed!
    us_summer = datetime(2026, 7, 1, 16, 0, tzinfo=UTC)
    assert is_within_calling_hours(us_summer, "NA", ["America/Los_Angeles"], settings_row)

    # US LA winter (PST, UTC-8): 16:00 UTC == 17:00 WAT == 08:00 PST -> waits until 17:00 UTC!
    us_winter = datetime(2026, 11, 2, 16, 0, tzinfo=UTC)
    assert not is_within_calling_hours(us_winter, "NA", ["America/Los_Angeles"], settings_row)
    assert next_allowed_time(us_winter, "NA", ["America/Los_Angeles"], settings_row) == datetime(
        2026, 11, 2, 17, 0, tzinfo=UTC
    )

    # Multi-timezone US number: must satisfy ALL zones (NY + LA)
    both = ["America/New_York", "America/Los_Angeles"]
    assert not is_within_calling_hours(us_winter, "NA", both, settings_row)
    assert next_allowed_time(us_winter, "NA", both, settings_row) == datetime(
        2026, 11, 2, 17, 0, tzinfo=UTC
    )


def test_old_lead_blocked_in_test_and_live_but_queue_wait_ignored(db_session: Session) -> None:
    from datetime import timedelta

    settings_row = get_or_create_settings(db_session)
    received_at = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)

    # Lead created 3 days before received_at -> blocked in test and live modes
    old_lead = _make_lead(db_session, external_id="old-1", phone_e164="+442079460990")
    old_lead.crm_created_at = received_at - timedelta(days=3)
    call_old = _make_call(old_lead)
    call_old.created_at = received_at
    db_session.flush()

    res_live = can_call(
        db_session,
        call_old,
        old_lead,
        settings_row,
        received_at,
        mode="live",
        lead_max_age_hours=24,
    )
    assert res_live.decision == "blocked"
    assert res_live.reason == "Old lead"

    res_test = can_call(
        db_session,
        call_old,
        old_lead,
        settings_row,
        received_at,
        mode="test",
        test_numbers={"+442079460990"},
        lead_max_age_hours=24,
    )
    assert res_test.decision == "blocked"
    assert res_test.reason == "Old lead"

    # Fresh lead that sat in our OWN queue for 48 hours -> NOT blocked as Old lead
    fresh_lead = _make_lead(db_session, external_id="fresh-1", phone_e164="+442079460991")
    fresh_lead.crm_created_at = received_at - timedelta(minutes=5)
    call_queued = _make_call(fresh_lead)
    call_queued.created_at = received_at
    later_now = received_at + timedelta(hours=48)
    db_session.flush()

    res_after_wait = can_call(
        db_session,
        call_queued,
        fresh_lead,
        settings_row,
        later_now,
        mode="live",
        lead_max_age_hours=24,
    )
    assert res_after_wait.decision == "ok"
