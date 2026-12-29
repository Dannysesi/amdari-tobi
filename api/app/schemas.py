from __future__ import annotations

import re
import uuid
from datetime import datetime, time
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class CrmLeadObject(BaseModel):
    leadId: str = Field(min_length=1, max_length=128)
    firstName: str = Field(min_length=1, max_length=128)
    lastName: str | None = Field(default=None, max_length=128)
    email: str | None = Field(default=None, max_length=320)
    phone: str = Field(min_length=1, max_length=64)
    country: str | None = Field(default=None, max_length=8)
    region: str | None = Field(default=None, max_length=16)
    src: str | None = Field(default=None, max_length=160)
    formName: str | None = Field(default=None, max_length=160)
    path: str | None = Field(default=None, max_length=160)
    timeline: str | None = Field(default=None, max_length=160)
    submittedAt: datetime | None = None
    eligibleAt: datetime | None = None
    held: bool = False
    noConsent: bool | None = None
    consentWording: str | None = None
    consentAt: datetime | None = None
    consentSource: str | None = None


class PaymentPayload(BaseModel):
    payment_id: str = Field(min_length=1, max_length=128)
    status: str = Field(min_length=1, max_length=32)
    amount_minor: int = Field(ge=0)
    currency: str = Field(min_length=1, max_length=8)
    paid_at: datetime | None = None


class CrmLeadCreatedEvent(BaseModel):
    event: Literal["lead.created"]
    event_id: str = Field(min_length=1, max_length=256)
    occurred_at: datetime | None = None
    lead: CrmLeadObject


class CrmPaymentConfirmedEvent(BaseModel):
    event: Literal["payment.confirmed"]
    event_id: str = Field(min_length=1, max_length=256)
    occurred_at: datetime | None = None
    lead: CrmLeadObject
    payment: PaymentPayload


class CrmFollowupDoneEvent(BaseModel):
    event: Literal["followup.done"]
    event_id: str = Field(min_length=1, max_length=256)
    occurred_at: datetime | None = None
    leadId: str | None = Field(default=None, max_length=128)
    external_id: str | None = Field(default=None, max_length=128)
    advisor: str | None = Field(default=None, max_length=320)

    @property
    def resolved_lead_id(self) -> str:
        val = (self.leadId or self.external_id or "").strip()
        if not val:
            raise ValueError("leadId is required")
        return val


class CrmLeadDncEvent(BaseModel):
    event: Literal["lead.do_not_call"]
    event_id: str = Field(min_length=1, max_length=256)
    occurred_at: datetime | None = None
    leadId: str | None = Field(default=None, max_length=128)
    external_id: str | None = Field(default=None, max_length=128)

    @property
    def resolved_lead_id(self) -> str:
        val = (self.leadId or self.external_id or "").strip()
        if not val:
            raise ValueError("leadId is required")
        return val


class IntakeResponse(BaseModel):
    call_id: uuid.UUID | None = None
    status: str
    deduplicated: bool = False
    reason: str | None = None


_HHMM_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_VALID_WEEKDAYS = {
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
}


class SessionRecurrence(BaseModel):
    frequency: Literal["daily", "weekly"]
    days: list[str] | None = None
    time: str | None = None
    times: list[str] | None = None
    timezone: str = "Europe/London"

    @field_validator("timezone")
    @classmethod
    def _validate_timezone(cls, value: str) -> str:
        tz = value.strip()
        try:
            ZoneInfo(tz)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Unknown timezone: {tz}") from exc
        return tz

    @field_validator("days")
    @classmethod
    def _validate_days(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        normalized: list[str] = []
        for day in value:
            cleaned = day.strip().lower()
            if cleaned not in _VALID_WEEKDAYS:
                raise ValueError(f"Invalid weekday: {day}")
            if cleaned not in normalized:
                normalized.append(cleaned)
        return normalized

    @field_validator("time")
    @classmethod
    def _validate_time(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not _HHMM_RE.match(cleaned):
            raise ValueError(f"Time must be HH:MM (24-hour): {value}")
        return cleaned

    @field_validator("times")
    @classmethod
    def _validate_times(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned_list: list[str] = []
        for entry in value:
            cleaned = entry.strip()
            if not _HHMM_RE.match(cleaned):
                raise ValueError(f"Time must be HH:MM (24-hour): {entry}")
            if cleaned not in cleaned_list:
                cleaned_list.append(cleaned)
        return cleaned_list

    @model_validator(mode="after")
    def _validate_shape(self) -> SessionRecurrence:
        if not self.time and not self.times:
            raise ValueError("Recurrence requires 'time' or 'times'")
        if self.frequency == "weekly" and not self.days:
            raise ValueError("Weekly recurrence requires 'days'")
        return self


class UpcomingSessionItem(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    start_at: str | None = None
    recurrence: SessionRecurrence | None = None
    label: str | None = None

    @field_validator("title")
    @classmethod
    def _strip_title(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Session title cannot be empty")
        return cleaned

    @field_validator("start_at")
    @classmethod
    def _validate_start_at(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        try:
            datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"start_at must be a valid ISO datetime: {value}") from exc
        return cleaned

    @field_validator("label")
    @classmethod
    def _strip_label(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def _require_one_schedule(self) -> UpcomingSessionItem:
        has_start = bool(self.start_at)
        has_rec = self.recurrence is not None
        if has_start == has_rec:
            raise ValueError("Each session must have either 'start_at' or 'recurrence'")
        return self


class SettingsUpdate(BaseModel):
    max_lines: int | None = Field(default=None, ge=1, le=20)
    eu_start: time | None = None
    eu_end: time | None = None
    na_start: time | None = None
    na_end: time | None = None
    enabled_countries: list[str] | None = None
    max_attempts: int | None = Field(default=None, ge=1, le=5)
    phone_rates: dict[str, float] | None = None
    opening_line: str | None = None
    programme_info: dict[str, str] | None = None
    upcoming_sessions: list[UpcomingSessionItem] | None = None

    @field_validator("opening_line")
    @classmethod
    def _validate_opening_line(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if "{name}" not in cleaned:
            raise ValueError("Opening line must contain {name}")
        if "ai" not in cleaned.lower():
            raise ValueError("Opening line must mention AI")
        if "recorded" not in cleaned.lower():
            raise ValueError("Opening line must state that the call is recorded")
        return cleaned

    @field_validator("na_start")
    @classmethod
    def _validate_na_start(cls, value: time | None) -> time | None:
        if value is not None and value < time(17, 0):
            raise ValueError("US and Canada calls cannot start before 17:00 Nigerian time")
        return value

    @field_validator("phone_rates")
    @classmethod
    def _validate_phone_rates(cls, value: dict[str, float] | None) -> dict[str, float] | None:
        if value is None:
            return None
        for code, rate in value.items():
            if rate < 0:
                raise ValueError(f"Phone rate for {code} must be non-negative")
        return {k.upper(): float(v) for k, v in value.items()}

    @field_validator("enabled_countries")
    @classmethod
    def _validate_countries(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return sorted({c.strip().upper() for c in value if c.strip()})


class PauseRequest(BaseModel):
    reason: str | None = Field(default="Paused by an admin", max_length=256)


class DemoLeadRequest(BaseModel):
    name: str | None = None
    region: Literal["EU", "NA"] = "EU"
    country: str | None = None
    programme: str | None = None
    source: str | None = None
    consent: bool = True
    desired_outcome: str | None = None
    phone: str | None = None


class CallSummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    lead_id: uuid.UUID
    external_id: str
    lead_name: str
    phone_e164: str | None
    email: str | None
    country: str | None
    region: str
    programme: str | None
    source: str | None
    type: str
    attempt: int
    status: str
    scheduled_at: datetime
    started_at: datetime | None
    ended_at: datetime | None
    block_reason: str | None
    outcome: str | None
    summary: str | None
    main_concern: str | None
    start_timeline: str | None
    next_step: str
    duration_seconds: int | None
    cost_usd: float | None
    followed_up_at: datetime | None
    followed_up_by: str | None
    crm_synced_at: datetime | None
    crm_attempts: int
    crm_last_error: str | None


class CallDetailOut(CallSummaryOut):
    transcript: list[dict[str, Any]] | None
    has_recording: bool
    disconnection_reason: str | None
    provider_call_id: str | None
    wants_booking_link: bool | None
    callback_at: str | None
    do_not_call: bool
