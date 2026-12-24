from __future__ import annotations

import uuid
from datetime import UTC, datetime, time
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    Time,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.constants import DEFAULT_OPENING_LINE, DEFAULT_PHONE_RATES


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class Lead(Base):
    __tablename__ = "leads"
    __table_args__ = (
        CheckConstraint("region IN ('EU', 'NA', 'OTHER')", name="ck_leads_region"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    external_id: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    first_name: Mapped[str] = mapped_column(String(128), nullable=False)
    last_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    phone_e164: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    country: Mapped[str | None] = mapped_column(String(8), nullable=True)
    region: Mapped[str] = mapped_column(String(10), nullable=False, default="OTHER")
    timezones: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    programme: Mapped[str | None] = mapped_column(String(160), nullable=True)
    source: Mapped[str | None] = mapped_column(String(160), nullable=True)
    form_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    crm_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    eligible_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    held: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    consent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    consent_wording: Mapped[str | None] = mapped_column(Text, nullable=True)
    consent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    consent_source: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    calls: Mapped[list[Call]] = relationship(back_populates="lead")
    payments: Mapped[list[Payment]] = relationship(back_populates="lead")


class Payment(Base):
    __tablename__ = "payments"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    payment_id: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    lead_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("leads.id", ondelete="CASCADE"), nullable=False, index=True
    )
    programme: Mapped[str | None] = mapped_column(String(160), nullable=True)
    amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    lead: Mapped[Lead] = relationship(back_populates="payments")


class Call(Base):
    __tablename__ = "calls"
    __table_args__ = (
        CheckConstraint(
            "type IN ('first_call', 'onboarding', 'callback', 'browser_test')",
            name="ck_calls_type",
        ),
        CheckConstraint(
            "status IN ('queued', 'dialing', 'in_call', 'done', 'blocked', "
            "'failed', 'cancelled', 'needs_review')",
            name="ck_calls_status",
        ),
        Index("ix_calls_status_scheduled_at", "status", "scheduled_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)

    # Identity
    lead_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("leads.id", ondelete="CASCADE"), nullable=False, index=True
    )
    payment_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("payments.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    type: Mapped[str] = mapped_column(String(24), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    parent_call_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("calls.id", ondelete="SET NULL"), nullable=True
    )
    dedupe_key: Mapped[str] = mapped_column(String(256), unique=True, nullable=False)

    # State
    status: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    scheduled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    block_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Provider
    provider_call_id: Mapped[str | None] = mapped_column(
        String(160), unique=True, nullable=True
    )
    disconnection_reason: Mapped[str | None] = mapped_column(String(128), nullable=True)

    # Result
    outcome: Mapped[str | None] = mapped_column(String(64), nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    main_concern: Mapped[str | None] = mapped_column(Text, nullable=True)
    start_timeline: Mapped[str | None] = mapped_column(String(256), nullable=True)
    wants_booking_link: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    callback_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    do_not_call: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    analysis_received_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    transcript: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB, nullable=True)
    recording_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(10, 4), nullable=True)

    # Follow-up
    followed_up_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    followed_up_by: Mapped[str | None] = mapped_column(String(320), nullable=True)

    # CRM delivery
    crm_synced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    crm_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    crm_next_try_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    crm_last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    lead: Mapped[Lead] = relationship(back_populates="calls")


class Event(Base):
    __tablename__ = "events"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    direction: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    external_event_id: Mapped[str | None] = mapped_column(
        String(256), unique=True, nullable=True
    )
    person: Mapped[str | None] = mapped_column(String(256), nullable=True)
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    result: Mapped[str] = mapped_column(Text, nullable=False)
    is_problem: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )


class Suppression(Base):
    __tablename__ = "suppressions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    phone_e164: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class SettingsRow(Base):
    __tablename__ = "settings"
    __table_args__ = (CheckConstraint("id = 1", name="ck_settings_singleton"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    paused: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    pause_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    max_lines: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    eu_start: Mapped[time] = mapped_column(Time, nullable=False, default=time(12, 0))
    eu_end: Mapped[time] = mapped_column(Time, nullable=False, default=time(21, 0))
    na_start: Mapped[time] = mapped_column(Time, nullable=False, default=time(17, 0))
    na_end: Mapped[time] = mapped_column(Time, nullable=False, default=time(21, 0))
    enabled_countries: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=lambda: ["GB"]
    )
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    phone_rates: Mapped[dict[str, float]] = mapped_column(
        JSONB, nullable=False, default=lambda: dict(DEFAULT_PHONE_RATES)
    )
    opening_line: Mapped[str] = mapped_column(
        Text, nullable=False, default=DEFAULT_OPENING_LINE
    )
    programme_info: Mapped[dict[str, str]] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    upcoming_sessions: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    consecutive_failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    worker_heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
