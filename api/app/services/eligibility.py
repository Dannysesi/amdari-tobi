from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy.orm import Session

from app.config import CallMode, get_settings
from app.constants import DEFAULT_OPENING_LINE, DEFAULT_PHONE_RATES
from app.models import Call, Lead, SettingsRow, Suppression
from app.services.scheduling import is_within_calling_hours, next_allowed_time

Decision = Literal["ok", "blocked", "wait"]


@dataclass(frozen=True)
class EligibilityResult:
    decision: Decision
    reason: str | None = None
    wait_until: datetime | None = None

    @classmethod
    def ok(cls) -> EligibilityResult:
        return cls(decision="ok")

    @classmethod
    def blocked(cls, reason: str) -> EligibilityResult:
        return cls(decision="blocked", reason=reason)

    @classmethod
    def wait(cls, until: datetime | None, reason: str) -> EligibilityResult:
        return cls(decision="wait", reason=reason, wait_until=until)


def get_or_create_settings(db: Session) -> SettingsRow:
    row = db.get(SettingsRow, 1)
    if row is None:
        row = SettingsRow(
            id=1,
            paused=False,
            enabled_countries=["GB"],
            phone_rates=dict(DEFAULT_PHONE_RATES),
            opening_line=DEFAULT_OPENING_LINE,
        )
        db.add(row)
        db.flush()
    return row


def is_suppressed(db: Session, phone_e164: str | None) -> bool:
    if not phone_e164:
        return False
    return (
        db.query(Suppression.id)
        .filter(Suppression.phone_e164 == phone_e164)
        .first()
        is not None
    )


def can_call(
    db: Session,
    call: Call,
    lead: Lead,
    settings_row: SettingsRow,
    now: datetime,
    *,
    mode: CallMode | None = None,
    test_numbers: set[str] | None = None,
    lead_max_age_hours: int | None = None,
) -> EligibilityResult:
    """Single source of truth for whether a call may proceed.

    Checked in the exact order required by BUILD_PROMPT section 9:
      1. Mode is test and number is not in TEST_NUMBERS -> blocked
      2. Invalid phone number -> blocked
      3. On suppression list -> blocked ("On the do not call list")
      4. Missing consent (or metadata in live mode) -> blocked ("Did not agree to be called")
      5. In live mode, country not in enabled_countries -> blocked ("Country not switched on")
      6. First call only, in test and live modes: crm_created_at > LEAD_MAX_AGE_HOURS before
         the event was received -> blocked ("Old lead")
      7. System paused -> wait
      8. Outside calling hours -> wait until next opening (or blocked if timezone unknown)
    """
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    else:
        now = now.astimezone(UTC)

    app_settings = get_settings()
    active_mode = mode if mode is not None else app_settings.call_mode
    allowed_test_numbers = (
        test_numbers if test_numbers is not None else app_settings.test_number_set
    )
    max_age_hours = (
        lead_max_age_hours
        if lead_max_age_hours is not None
        else app_settings.lead_max_age_hours
    )

    # 1. Test mode allowlist
    if active_mode == "test" and (
        not lead.phone_e164 or lead.phone_e164 not in allowed_test_numbers
    ):
        return EligibilityResult.blocked("Not a test number")

    # 2. Invalid phone number
    if not lead.phone_e164:
        return EligibilityResult.blocked("Invalid phone number")

    # 2b. Held leads (e.g. 1 Week Free Internship) are never called until released
    if lead.held:
        return EligibilityResult.blocked("Lead is held")

    # 3. Suppression list
    if is_suppressed(db, lead.phone_e164):
        return EligibilityResult.blocked("On the do not call list")

    # 4. Consent
    if not lead.consent:
        return EligibilityResult.blocked("Did not agree to be called")
    if active_mode == "live" and (
        not (lead.consent_wording and lead.consent_wording.strip())
        or lead.consent_at is None
        or not (lead.consent_source and lead.consent_source.strip())
    ):
        return EligibilityResult.blocked("Did not agree to be called")

    # 5. Country switch in live mode
    enabled = {c.upper() for c in (settings_row.enabled_countries or [])}
    country_code = (lead.country or "").upper()
    if active_mode == "live" and country_code not in enabled:
        return EligibilityResult.blocked("Country not switched on")

    # 6. Old lead guard (first call only, test & live modes).
    # Measure from eligible_at (when the lead became eligible to call) so held leads
    # released later are not falsely blocked as "Old lead". Time spent waiting in our
    # own queue does not count.
    age_anchor = lead.eligible_at or lead.crm_created_at
    if (
        call.type == "first_call"
        and active_mode in {"test", "live"}
        and age_anchor is not None
    ):
        anchor_utc = (
            age_anchor.astimezone(UTC)
            if age_anchor.tzinfo
            else age_anchor.replace(tzinfo=UTC)
        )
        received_at = call.created_at or now
        if received_at.tzinfo is None:
            received_at = received_at.replace(tzinfo=UTC)
        else:
            received_at = received_at.astimezone(UTC)
        if (received_at - anchor_utc) > timedelta(hours=max_age_hours):
            return EligibilityResult.blocked("Old lead")

    # 7. System paused
    if settings_row.paused:
        reason = settings_row.pause_reason or "System paused"
        return EligibilityResult.wait(None, reason)

    # 8. Calling hours (timezone unknown -> blocked)
    tz_names = list(lead.timezones or [])
    if not tz_names:
        return EligibilityResult.blocked("Timezone unknown")

    if not is_within_calling_hours(now, lead.region, tz_names, settings_row):
        opening = next_allowed_time(now, lead.region, tz_names, settings_row)
        return EligibilityResult.wait(opening, "Outside calling hours")

    return EligibilityResult.ok()
