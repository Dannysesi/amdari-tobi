from __future__ import annotations

from typing import Final

DEFAULT_OPENING_LINE: Final[str] = (
    "Hi {name}, this is Amdari's AI assistant and this call is recorded. "
    "You filled in our form. Do you have two minutes?"
)

FIRST_CALL_OUTCOMES: Final[tuple[str, ...]] = (
    "Highly interested",
    "Interested",
    "Needs more information",
    "Undecided",
    "Asked for a person",
    "Callback requested",
    "Not interested",
    "No answer",
    "Wrong number",
)

ONBOARDING_OUTCOMES: Final[tuple[str, ...]] = (
    "Onboarding explained",
    "Needs help",
    "No answer",
    "Wrong number",
)

ALL_OUTCOMES: Final[frozenset[str]] = frozenset(FIRST_CALL_OUTCOMES + ONBOARDING_OUTCOMES)

NEXT_STEP_BY_OUTCOME: Final[dict[str, str]] = {
    "Highly interested": "Call now and book Clarity",
    "Interested": "Send the booking link and book Clarity",
    "Needs more information": "Answer their question, then offer Clarity",
    "Undecided": "Check in after 3 days",
    "Asked for a person": "Call back now, they asked for a person",
    "Callback requested": "Call back at the time they gave",
    "No answer": "Booking advisor calls within 2 working hours",
    "Wrong number": "Email only. The number does not work",
    "Not interested": "Do not contact",
    "Onboarding explained": "None",
    "Needs help": "Participant Support calls today",
}

FOLLOWUP_PRIORITY_ORDER: Final[list[str]] = [
    "Asked for a person",
    "Highly interested",
    "Callback requested",
    "Interested",
    "Needs more information",
    "No answer",
    "Undecided",
    "Wrong number",
]

# Retell-managed phone numbers already include telephony in Retell's combined_cost.
# Leave empty so carrier costs are not double-counted.
DEFAULT_PHONE_RATES: Final[dict[str, float]] = {}

NO_ANSWER_REASONS: Final[frozenset[str]] = frozenset(
    {
        "dial_no_answer",
        "dial_busy",
        "user_declined",
        "voicemail_reached",
        "ivr_reached",
    }
)

WRONG_NUMBER_REASONS: Final[frozenset[str]] = frozenset({"invalid_destination"})

PAUSE_IMMEDIATELY_REASONS: Final[frozenset[str]] = frozenset(
    {
        "no_valid_payment",
        "credit_exhausted",
        "budget_reached",
        "telephony_provider_permission_denied",
    }
)

FAILURE_REASONS: Final[frozenset[str]] = frozenset(
    {
        "dial_failed",
        "sip_routing_error",
        "telephony_provider_unavailable",
        "network_blocked",
        "marked_as_spam",
    }
)

ACTIVE_CALL_STATUSES: Final[tuple[str, ...]] = ("dialing", "in_call")
QUEUED_CALL_STATUSES: Final[tuple[str, ...]] = ("queued",)
CANCELLABLE_CALL_STATUSES: Final[tuple[str, ...]] = ("queued",)
TERMINAL_CALL_STATUSES: Final[tuple[str, ...]] = (
    "done",
    "blocked",
    "failed",
    "cancelled",
    "needs_review",
)

CRM_SYNC_STATUSES: Final[tuple[str, ...]] = ("done",)
CRM_RETRY_DELAYS_MINUTES: Final[tuple[int, ...]] = (1, 5, 30, 120, 360)
CRM_ANALYSIS_WAIT_MINUTES: Final[int] = 10

MAX_CONCURRENCY_REQUEUES: Final[int] = 3
