from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any

from app.constants import DEFAULT_OPENING_LINE
from app.voice.base import VoiceCallSnapshot, VoiceCallStartResult

SIMULATED_SUMMARIES: dict[str, str] = {
    "Highly interested": (
        "Applying for roles without local experience. Wants to start as soon as possible. "
        "Concern: cost."
    ),
    "Interested": (
        "Applying for roles without local experience. Wants to start in the next few months. "
        "Concern: works long hours."
    ),
    "Needs more information": "Interested, but asked whether this helps with sponsorship.",
    "Undecided": "Looking around for now. Wants time to think.",
    "Asked for a person": "Asked for a person straight away.",
    "Callback requested": "Busy at work. Asked for a call tomorrow after 5pm.",
    "Not interested": "Asked for no more calls. Added to the do not call list.",
    "No answer": "Did not pick up.",
    "Wrong number": "Someone else answered.",
    "Onboarding explained": "Payment confirmed on the call. Knows the next steps.",
    "Needs help": "Payment confirmed on the call. Has not received the welcome email.",
}

_FIRST_CALL_WEIGHTED = [
    "Highly interested",
    "Interested",
    "Interested",
    "Needs more information",
    "Undecided",
    "Asked for a person",
    "Callback requested",
    "Not interested",
    "No answer",
    "Wrong number",
]

_ONBOARDING_WEIGHTED = [
    "Onboarding explained",
    "Onboarding explained",
    "Needs help",
]


def build_simulated_transcript(
    *,
    call_type: str,
    outcome: str,
    first_name: str,
    programme: str,
    opening_line: str,
) -> list[dict[str, str]]:
    if outcome == "No answer":
        return [{"speaker": "System", "text": "Rang out. No answer."}]
    if outcome == "Wrong number":
        return [{"speaker": "System", "text": "Someone else answered. Wrong number."}]

    if call_type == "onboarding":
        if outcome == "Needs help":
            user_line = "I have not received any email yet."
            closing = (
                "I will pass this to Participant Support so a person can sort it out. Goodbye."
            )
        else:
            user_line = "No, I have everything. Thank you."
            closing = "Welcome to Amdari. Goodbye."
        return [
            {
                "speaker": "Amdari",
                "text": (
                    f"Hi {first_name}, this is Amdari's AI assistant and this call is recorded. "
                    "Your payment is confirmed. Next come your WhatsApp group, the Activation "
                    "Summit and your onboarding session. Is anything missing on your side?"
                ),
            },
            {"speaker": first_name, "text": user_line},
            {"speaker": "Amdari", "text": closing},
        ]

    lines = [{"speaker": "Amdari", "text": opening_line}]
    if outcome == "Not interested":
        return lines + [
            {"speaker": first_name, "text": "I am not interested. Please do not call again."},
            {
                "speaker": "Amdari",
                "text": "Understood, I have taken you off our calling list. Goodbye.",
            },
        ]
    if outcome == "Callback requested":
        return lines + [
            {
                "speaker": first_name,
                "text": "I am at work. Can you call tomorrow after 5pm?",
            },
            {
                "speaker": "Amdari",
                "text": "Of course. You will get a call tomorrow after 5pm. Goodbye.",
            },
        ]
    if outcome == "Asked for a person":
        return lines + [
            {"speaker": first_name, "text": "Can I speak to a real person, please?"},
            {
                "speaker": "Amdari",
                "text": "Of course. I will ask an advisor to call you as soon as they are free.",
            },
        ]

    qa = {
        "Highly interested": (
            "As soon as I can.",
            "The cost. Money is tight right now.",
            (
                "I understand. I cannot quote prices, "
                "but the team can talk you through what is possible."
            ),
        ),
        "Interested": (
            "In the next few months.",
            "Time. I work long shifts.",
            "An advisor can share the Clarity session times so you can pick one around work.",
        ),
        "Needs more information": (
            "In the next few months.",
            "Will it help me get sponsorship?",
            "I cannot promise sponsorship. I will ask an advisor to answer that properly.",
        ),
        "Undecided": (
            "I am not sure yet.",
            "I am only looking around for now.",
            "That is fine. There is no rush.",
        ),
    }.get(
        outcome,
        (
            "I am not sure yet.",
            "Just exploring options.",
            "That is fine. An advisor can follow up with details.",
        ),
    )

    return lines + [
        {"speaker": first_name, "text": "Yes, go ahead."},
        {"speaker": "Amdari", "text": f"You chose {programme}. When would you like to start?"},
        {"speaker": first_name, "text": qa[0]},
        {"speaker": "Amdari", "text": "Is there anything that might hold you back?"},
        {"speaker": first_name, "text": qa[1]},
        {"speaker": "Amdari", "text": qa[2]},
        {
            "speaker": "Amdari",
            "text": (
                "The next step is a free Clarity session. "
                "Shall I ask an advisor to send you the booking link?"
            ),
        },
        {
            "speaker": first_name,
            "text": "Let me think about it first." if outcome == "Undecided" else "Yes, please do.",
        },
        {"speaker": "Amdari", "text": "Thank you. Goodbye."},
    ]


class FakeVoiceProvider:
    """In-memory deterministic simulator for CALL_MODE=simulate."""

    def __init__(self) -> None:
        self._calls: dict[str, dict[str, Any]] = {}

    def start_call(
        self,
        *,
        from_number: str,
        to_number: str,
        agent_id: str,
        idempotency_key: str,
        metadata: dict[str, str],
        dynamic_variables: dict[str, str],
    ) -> VoiceCallStartResult:
        _ = (from_number, to_number, agent_id)
        # Same idempotency key always returns the exact same simulated provider_call_id.
        digest = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()[:16]
        provider_call_id = f"sim_{digest}"
        if provider_call_id not in self._calls:
            self._calls[provider_call_id] = {
                "metadata": dict(metadata),
                "dynamic_variables": dict(dynamic_variables),
                "created_at": datetime.now(UTC),
            }
        return VoiceCallStartResult(provider_call_id=provider_call_id)

    def get_call(self, provider_call_id: str) -> VoiceCallSnapshot:
        record = self._calls.get(provider_call_id, {})
        dyn = record.get("dynamic_variables", {})
        meta = record.get("metadata", {})
        call_type = dyn.get("call_type", "first_call")
        first_name = dyn.get("first_name", "there")
        programme = dyn.get("programme", "Data Analytics")
        opening_line = dyn.get("opening_line", DEFAULT_OPENING_LINE.replace("{name}", first_name))

        desired = meta.get("desired_outcome", "").strip()
        if desired:
            outcome = desired
        else:
            pool = _ONBOARDING_WEIGHTED if call_type == "onboarding" else _FIRST_CALL_WEIGHTED
            idx = int(provider_call_id.removeprefix("sim_"), 16) % len(pool)
            outcome = pool[idx]

        now = datetime.now(UTC)
        if outcome == "No answer":
            return VoiceCallSnapshot(
                provider_call_id=provider_call_id,
                status="ended",
                disconnection_reason="dial_no_answer",
                started_at=None,
                ended_at=now,
                duration_seconds=0,
                cost_usd=0.0,
                transcript=build_simulated_transcript(
                    call_type=call_type,
                    outcome=outcome,
                    first_name=first_name,
                    programme=programme,
                    opening_line=opening_line,
                ),
                analysis={"outcome": outcome, "right_person": False, "do_not_call": False},
            )

        if outcome == "Wrong number":
            return VoiceCallSnapshot(
                provider_call_id=provider_call_id,
                status="ended",
                disconnection_reason="invalid_destination",
                started_at=None,
                ended_at=now,
                duration_seconds=35,
                cost_usd=0.04,
                transcript=build_simulated_transcript(
                    call_type=call_type,
                    outcome=outcome,
                    first_name=first_name,
                    programme=programme,
                    opening_line=opening_line,
                ),
                analysis={"outcome": outcome, "right_person": False, "do_not_call": False},
            )

        short_outcomes = {"Not interested", "Callback requested", "Asked for a person"}
        duration_s = 60 if outcome in short_outcomes else 180
        started_at = now - timedelta(seconds=duration_s)
        callback_at = ""
        if outcome == "Callback requested":
            tomorrow = (now + timedelta(days=1)).replace(hour=17, minute=0, second=0, microsecond=0)
            callback_at = tomorrow.strftime("%Y-%m-%d %H:%M")

        return VoiceCallSnapshot(
            provider_call_id=provider_call_id,
            status="ended",
            disconnection_reason="agent_hangup",
            started_at=started_at,
            ended_at=now,
            duration_seconds=duration_s,
            cost_usd=round((duration_s / 60.0) * 0.12, 4),
            transcript=build_simulated_transcript(
                call_type=call_type,
                outcome=outcome,
                first_name=first_name,
                programme=programme,
                opening_line=opening_line,
            ),
            analysis={
                "outcome": outcome,
                "right_person": True,
                "do_not_call": outcome == "Not interested",
                "main_concern": (
                    "Cost" if outcome == "Highly interested" else "Working hours"
                ),
                "start_timeline": "As soon as possible"
                if outcome == "Highly interested"
                else "Next few months",
                "callback_at": callback_at,
                "wants_booking_link": outcome in {"Highly interested", "Interested"},
                "help_needed": "Has not received welcome email" if outcome == "Needs help" else "",
                "summary": SIMULATED_SUMMARIES.get(outcome, f"Simulated call: {outcome}"),
            },
        )
