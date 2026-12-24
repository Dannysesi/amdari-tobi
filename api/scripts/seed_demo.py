#!/usr/bin/env python3
"""Seed a week of invented demo data for CALL_MODE=simulate.

Safe to run multiple times (skips if demo leads already exist).
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.config import get_settings
from app.db import get_session_factory
from app.models import Call, Event, Lead, Payment
from app.services.eligibility import get_or_create_settings
from app.voice.fake import SIMULATED_SUMMARIES, build_simulated_transcript

NAMES = [
    "Ada Marsh", "Tobi Lark", "Priya Holt", "Musa Fenn",
    "Clara Boyd", "Femi Stone", "Nora Quill", "Ivan Reed",
    "Zainab Cole", "Leo Hart", "Ruth Vale", "Kofi Dunn",
    "Mina Frost", "Uche Bray", "Sara Penn", "Dayo Finch",
    "Elif Ward", "Chidi Moss", "Lena Pike", "Amir Shaw",
]
PROGRAMMES = [
    "Data Analytics", "Project Management", "Business Analysis", "Cybersecurity", "Data Science"
]
SOURCES = ["Clarity FB", "Job Lab", "Tech Career", "Organic", "Clarity Calendly"]
MIX = [
    "Interested", "Highly interested", "No answer", "Interested",
    "Needs more information", "Undecided", "No answer", "Asked for a person",
    "Interested", "Callback requested", "Wrong number", "Highly interested",
    "Not interested", "Needs more information",
]


def seed() -> None:
    settings = get_settings()
    if settings.call_mode != "simulate":
        raise SystemExit("Refusing to seed demo data outside CALL_MODE=simulate")

    session_factory = get_session_factory()
    with session_factory() as db:
        if db.query(Lead).filter(Lead.external_id.like("seed-%")).first() is not None:
            print("Demo data already seeded. Skipping.")
            return

        settings_row = get_or_create_settings(db)
        settings_row.worker_heartbeat_at = datetime.now(UTC)
        now = datetime.now(UTC)

        for i in range(42):
            full_first = NAMES[i % 20].split(" ")[0]
            full_last = NAMES[(i * 7 + 3) % 20].split(" ")[1]
            is_na = i % 6 == 5
            is_onb = i % 7 == 6
            country = "US" if is_na else "GB"
            region = "NA" if is_na else "EU"
            tzs = ["America/New_York"] if is_na else ["Europe/London"]
            phone = (
                f"+1212555{2000 + i:04d}" if is_na else f"+44207946{2000 + i:04d}"
            )
            call_time = now - timedelta(days=6 - (i // 6), hours=(i % 5))
            if call_time >= now:
                call_time = now - timedelta(minutes=15 + i)

            outcome = (
                ("Onboarding explained" if i % 3 else "Needs help")
                if is_onb
                else MIX[i % len(MIX)]
            )
            mins = (
                0
                if outcome == "No answer"
                else 1
                if outcome in {
                    "Wrong number",
                    "Not interested",
                    "Callback requested",
                    "Asked for a person",
                }
                else 2 + (i % 4)
            )
            opening = settings_row.opening_line.replace("{name}", full_first)
            programme = PROGRAMMES[i % len(PROGRAMMES)]

            lead = Lead(
                external_id=f"seed-{1000 + i}",
                first_name=full_first,
                last_name=full_last,
                phone_e164=phone,
                email=f"{full_first.lower()}.{full_last.lower()}@example.com",
                country=country,
                region=region,
                timezones=tzs,
                programme=programme,
                source=SOURCES[i % len(SOURCES)],
                crm_created_at=call_time - timedelta(minutes=5),
                consent=True,
                consent_wording="Demo consent wording",
                consent_at=call_time - timedelta(minutes=5),
                consent_source="https://demo.local/form",
                created_at=call_time - timedelta(minutes=5),
            )
            db.add(lead)
            db.flush()

            payment_id = None
            if is_onb:
                pay = Payment(
                    payment_id=f"pay-seed-{1000 + i}",
                    lead_id=lead.id,
                    programme=programme,
                    amount_minor=50000,
                    currency="GBP",
                    status="successful",
                    paid_at=call_time - timedelta(minutes=2),
                )
                db.add(pay)
                db.flush()
                payment_id = pay.id

            call_type = "onboarding" if is_onb else "first_call"
            call = Call(
                lead_id=lead.id,
                payment_id=payment_id,
                type=call_type,
                attempt=1,
                dedupe_key=(
                    f"onboarding:pay-seed-{1000 + i}:1"
                    if is_onb
                    else f"first:{phone}:1"
                ),
                status="done",
                scheduled_at=call_time,
                claimed_at=call_time,
                started_at=call_time if outcome not in {"No answer", "Wrong number"} else None,
                ended_at=call_time + timedelta(minutes=mins),
                outcome=outcome,
                summary=SIMULATED_SUMMARIES.get(outcome, outcome),
                main_concern="Cost" if outcome == "Highly interested" else "Time",
                start_timeline="Soon" if outcome == "Highly interested" else "Next few months",
                wants_booking_link=outcome in {"Highly interested", "Interested"},
                do_not_call=(outcome == "Not interested"),
                analysis_received_at=call_time + timedelta(minutes=mins),
                transcript=build_simulated_transcript(
                    call_type=call_type,
                    outcome=outcome,
                    first_name=full_first,
                    programme=programme,
                    opening_line=opening,
                ),
                duration_seconds=mins * 60,
                cost_usd=Decimal(str(round(mins * 0.15, 4))),
                followed_up_at=(call_time + timedelta(hours=1)) if i < 30 else None,
                followed_up_by="demo@amdari.io" if i < 30 else None,
                provider_call_id=f"sim_seed_{uuid.uuid4().hex[:12]}",
                disconnection_reason="dial_no_answer" if outcome == "No answer" else "agent_hangup",
                created_at=call_time - timedelta(minutes=1),
            )
            db.add(call)
            db.add(
                Event(
                    direction="Payments → Calls" if is_onb else "CRM → Calls",
                    name="payment.confirmed" if is_onb else "lead.created",
                    external_event_id=f"seed-evt-in-{i}",
                    person=f"{full_first} {full_last}",
                    result="Accepted",
                    is_problem=False,
                    created_at=call_time - timedelta(minutes=1),
                )
            )
            db.add(
                Event(
                    direction="Calls → CRM",
                    name="call.completed",
                    external_event_id=f"seed-evt-out-{i}",
                    person=f"{full_first} {full_last}",
                    result=outcome,
                    is_problem=False,
                    created_at=call_time + timedelta(minutes=mins),
                )
            )

        # Add one blocked example and two queued examples for the Queue tab
        blocked_lead = Lead(
            external_id="seed-blocked-1",
            first_name="Sam",
            last_name="Rowe",
            phone_e164="+442079469901",
            country="GB",
            region="EU",
            timezones=["Europe/London"],
            programme="Cybersecurity",
            source="Organic",
            consent=False,
        )
        db.add(blocked_lead)
        db.flush()
        db.add(
            Call(
                lead_id=blocked_lead.id,
                type="first_call",
                attempt=1,
                dedupe_key="first:+442079469901:1",
                status="blocked",
                scheduled_at=now - timedelta(minutes=10),
                block_reason="Did not agree to be called",
                summary="Did not agree to be called",
            )
        )
        db.add(
            Event(
                direction="CRM → Calls",
                name="lead.created",
                external_event_id="seed-evt-blocked-1",
                person="Sam Rowe",
                result="Not called. Did not agree to be called",
                is_problem=True,
                created_at=now - timedelta(minutes=10),
            )
        )

        queued_lead = Lead(
            external_id="seed-queued-1",
            first_name="Maya",
            last_name="Venn",
            phone_e164="+13105559902",
            country="US",
            region="NA",
            timezones=["America/Los_Angeles"],
            programme="Data Science",
            source="Clarity Calendly",
            consent=True,
            consent_wording="Demo consent wording",
            consent_at=now,
            consent_source="https://demo.local/form",
        )
        db.add(queued_lead)
        db.flush()
        db.add(
            Call(
                lead_id=queued_lead.id,
                type="first_call",
                attempt=1,
                dedupe_key="first:+13105559902:1",
                status="queued",
                scheduled_at=now + timedelta(hours=3),
            )
        )

        db.commit()
        print("Seeded 42 completed calls, 1 blocked call, and 1 queued call.")


if __name__ == "__main__":
    seed()
