from __future__ import annotations

import logging
import math
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.config import get_settings
from app.constants import (
    FAILURE_REASONS,
    FIRST_CALL_OUTCOMES,
    MAX_CONCURRENCY_REQUEUES,
    NEXT_STEP_BY_OUTCOME,
    NO_ANSWER_REASONS,
    ONBOARDING_OUTCOMES,
    PAUSE_IMMEDIATELY_REASONS,
    TERMINAL_CALL_STATUSES,
    WRONG_NUMBER_REASONS,
)
from app.models import Call, Event, Lead, SettingsRow, Suppression
from app.services.eligibility import can_call, get_or_create_settings
from app.services.scheduling import (
    format_local_time,
    next_day_different_slot,
    parse_callback_at,
)
from app.voice.base import VoiceCallSnapshot

logger = logging.getLogger(__name__)


_KNOWLEDGE_DIR = Path(__file__).resolve().parents[2] / "knowledge"
_TRAILING_FORM_RE = re.compile(r"\s+form\s*$", re.IGNORECASE)


def clean_form_name(raw: str | None) -> str:
    """Strip a trailing 'form' (case-insensitive) so prompts don't say 'form form'."""
    cleaned = (raw or "").strip()
    cleaned = _TRAILING_FORM_RE.sub("", cleaned).strip()
    return cleaned or "enquiry"


def format_form_time(submitted_at: datetime | None, now_utc: datetime) -> str:
    """Return a natural plain-English phrase describing when the lead filled in the form."""
    if submitted_at is None:
        return "recently"
    sub = submitted_at.astimezone(UTC) if submitted_at.tzinfo else submitted_at.replace(tzinfo=UTC)
    now = now_utc.astimezone(UTC) if now_utc.tzinfo else now_utc.replace(tzinfo=UTC)
    delta_seconds = max(0.0, (now - sub).total_seconds())
    if delta_seconds < 120:
        return "just now"
    minutes = int(round(delta_seconds / 60))
    if minutes < 60:
        return f"{minutes} minutes ago"
    hours = int(round(minutes / 60))
    if hours == 1:
        return "about an hour ago"
    if hours < 24:
        return f"{hours} hours ago"
    days = int(round(hours / 24))
    if days == 1:
        return "yesterday"
    return f"{days} days ago"


def _strip_todo_lines(text: str) -> str:
    lines = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and "todo:" not in line.lower()
    ]
    return " ".join(lines).strip()


_PROGRAMME_ALIASES: dict[str, str] = {
    # Cybersecurity, Risk & Governance
    "soti-ce": "security operations & threat intelligence consulting experience (soti-ce)",
    "security operations": (
        "security operations & threat intelligence consulting experience (soti-ce)"
    ),
    "threat intelligence": (
        "security operations & threat intelligence consulting experience (soti-ce)"
    ),
    "soc": "security operations & threat intelligence consulting experience (soti-ce)",
    "itara-ce": "it audit, risk & assurance consulting experience (itara-ce)",
    "it audit": "it audit, risk & assurance consulting experience (itara-ce)",
    "it risk": "it audit, risk & assurance consulting experience (itara-ce)",
    "it assurance": "it audit, risk & assurance consulting experience (itara-ce)",
    "grc-aig-ce": "grc & ai governance consulting experience (grc-aig-ce)",
    "grc": "grc & ai governance consulting experience (grc-aig-ce)",
    "ai governance": "grc & ai governance consulting experience (grc-aig-ce)",
    # Data & AI
    "data science": "applied data science & applied ai consulting experience",
    "applied data science": "applied data science & applied ai consulting experience",
    "applied ai": "applied data science & applied ai consulting experience",
    "applied data science & applied ai": "applied data science & applied ai consulting experience",
    "machine learning": "applied data science & applied ai consulting experience",
    "analytics engineering": "analytics engineering consulting experience",
    "data engineering": "analytics engineering consulting experience",
    "aida-ce": "ai-powered data analytics consulting experience (aida-ce)",
    "data analytics": "ai-powered data analytics consulting experience (aida-ce)",
    "ai-powered data analytics": "ai-powered data analytics consulting experience (aida-ce)",
    "business intelligence": "ai-powered data analytics consulting experience (aida-ce)",
    # Programme, Project & Business Transformation
    "project management": "agile project & delivery management consulting experience",
    "agile project management": "agile project & delivery management consulting experience",
    "agile project & delivery management": (
        "agile project & delivery management consulting experience"
    ),
    "business analysis": "business analysis & digital transformation consulting experience",
    "digital transformation": "business analysis & digital transformation consulting experience",
    "business analysis & digital transformation": (
        "business analysis & digital transformation consulting experience"
    ),
    "construction": "construction project management consulting experience",
    "construction project management": "construction project management consulting experience",
}


def load_programme_info(programme: str | None) -> str:
    """Read approved programme details for the given programme, omitting TODO placeholders."""
    path = _KNOWLEDGE_DIR / "programmes.md"
    if not path.exists() or not programme:
        return ""
    target = programme.strip().lower()
    if target == "cybersecurity":
        return (
            "Amdari offers three distinct 16-week Cybersecurity, Risk & Governance programmes: "
            "SOTI-CE (Security Operations & Threat Intelligence), "
            "ITARA-CE (IT Audit, Risk & Assurance), and "
            "GRC-AIG-CE (GRC & AI Governance). Ask which area matches their background."
        )

    sections: dict[str, tuple[str, list[str]]] = {}
    current_heading = ""
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            display_heading = line[3:].strip()
            current_heading = display_heading.lower()
            sections[current_heading] = (display_heading, [])
        elif current_heading and not line.startswith("# "):
            sections[current_heading][1].append(line)

    heading_key = _PROGRAMME_ALIASES.get(target, target)
    match = sections.get(heading_key)
    if not match:
        for key, val in sections.items():
            if target in key:
                match = val
                break
    if not match:
        return ""
    display_heading, lines = match
    body_text = _strip_todo_lines("\n".join(lines))
    return f"{display_heading}. {body_text}" if body_text else ""


def load_upcoming_sessions() -> str:
    """Read approved upcoming session times from clarity.md, returning '' if only TODOs exist."""
    path = _KNOWLEDGE_DIR / "clarity.md"
    if not path.exists():
        return ""
    body: list[str] = []
    in_sessions = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            in_sessions = "session times" in line.lower()
            continue
        if in_sessions:
            body.append(line)
    return _strip_todo_lines("\n".join(body))


_WEEKDAY_INDEX = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}


def _next_recurring_occurrence(
    recurrence: dict[str, Any], now_utc: datetime
) -> tuple[datetime, ZoneInfo] | None:
    """Return the earliest upcoming occurrence (in UTC) and its local ZoneInfo."""
    freq = str(recurrence.get("frequency") or "").strip().lower()
    if freq not in ("daily", "weekly"):
        return None

    tz_name = str(recurrence.get("timezone") or "Europe/London").strip()
    try:
        tz = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        return None

    raw_times: list[str] = []
    if recurrence.get("time"):
        raw_times.append(str(recurrence["time"]).strip())
    if isinstance(recurrence.get("times"), list):
        raw_times.extend(str(t).strip() for t in recurrence["times"] if t)

    parsed_times: list[tuple[int, int]] = []
    for raw_t in raw_times:
        parts = raw_t.split(":")
        if len(parts) != 2:
            continue
        try:
            hh, mm = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        if 0 <= hh <= 23 and 0 <= mm <= 59 and (hh, mm) not in parsed_times:
            parsed_times.append((hh, mm))
    if not parsed_times:
        return None
    parsed_times.sort()

    allowed_days: set[int] | None = None
    if freq == "weekly":
        raw_days = recurrence.get("days")
        if not isinstance(raw_days, list) or not raw_days:
            return None
        allowed_days = {
            _WEEKDAY_INDEX[str(d).strip().lower()]
            for d in raw_days
            if str(d).strip().lower() in _WEEKDAY_INDEX
        }
        if not allowed_days:
            return None

    local_now = now_utc.astimezone(tz)
    for offset in range(8):
        target_date = local_now.date() + timedelta(days=offset)
        if allowed_days is not None and target_date.weekday() not in allowed_days:
            continue
        for hh, mm in parsed_times:
            candidate_local = datetime(
                target_date.year, target_date.month, target_date.day, hh, mm, tzinfo=tz
            )
            candidate_utc = candidate_local.astimezone(UTC)
            if candidate_utc > now_utc:
                return candidate_utc, tz
    return None


def _future_sessions_text(
    sessions: list[dict[str, Any]] | None, now_utc: datetime
) -> str:
    """Format upcoming one-off (future only) and recurring sessions."""
    if not sessions:
        return ""
    now = now_utc.astimezone(UTC) if now_utc.tzinfo else now_utc.replace(tzinfo=UTC)
    items: list[str] = []
    for entry in sessions:
        if not isinstance(entry, dict):
            continue
        title = str(entry.get("title") or "Clarity session").strip()
        recurrence = entry.get("recurrence")
        if isinstance(recurrence, dict):
            found = _next_recurring_occurrence(recurrence, now)
            if found is None:
                continue
            next_utc, tz = found
            label = str(
                entry.get("label")
                or next_utc.astimezone(tz).strftime("%a %d %b at %H:%M %Z")
            ).strip()
            items.append(f"{title}: {label}")
            continue

        raw_start = str(entry.get("start_at") or "").strip()
        if not raw_start:
            continue
        try:
            dt = datetime.fromisoformat(raw_start.replace("Z", "+00:00"))
        except ValueError:
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        if dt <= now:
            continue
        label = str(entry.get("label") or dt.strftime("%a %d %b at %H:%M UTC")).strip()
        items.append(f"{title}: {label}")
    return "; ".join(items)


def build_dynamic_variables(
    lead: Lead,
    call: Call,
    settings_row: SettingsRow,
    now_utc: datetime,
) -> dict[str, str]:
    """Return ONLY strings. Never send email, payment amount, or consent details."""
    first_name = lead.first_name.strip() or "there"
    programme = (lead.programme or "our programme").strip()
    form_name = clean_form_name(lead.form_name or lead.source)
    submitted_at = lead.crm_created_at or lead.created_at
    opening_line = settings_row.opening_line.replace("{name}", first_name)
    local_time_now = format_local_time(now_utc, list(lead.timezones or []))

    # Prefer Setup-configured programme_info & upcoming_sessions; fall back to non-TODO knowledge.
    prog_info = ""
    if settings_row.programme_info:
        for key, val in settings_row.programme_info.items():
            if key.strip().lower() == programme.lower() and str(val).strip():
                prog_info = str(val).strip()
                break
    if not prog_info:
        prog_info = load_programme_info(programme)

    sessions_text = _future_sessions_text(settings_row.upcoming_sessions, now_utc)
    if not sessions_text:
        sessions_text = load_upcoming_sessions()

    return {
        "first_name": first_name,
        "programme": programme,
        "opening_line": opening_line,
        "local_time_now": local_time_now,
        "call_type": call.type,
        "form_name": form_name,
        "form_time": format_form_time(submitted_at, now_utc),
        "programme_info": prog_info,
        "upcoming_sessions": sessions_text,
    }


def calculate_cost_usd(
    *,
    provider_cost_usd: float | None,
    duration_seconds: int | None,
    country: str | None,
    phone_rates: dict[str, float] | None,
) -> Decimal:
    base = Decimal(str(provider_cost_usd or 0.0))
    minutes_billed = 0
    if duration_seconds and duration_seconds > 0:
        minutes_billed = math.ceil(duration_seconds / 60)
    rate = Decimal("0")
    if country and phone_rates:
        raw_rate = phone_rates.get(country.upper())
        if raw_rate is not None:
            rate = Decimal(str(raw_rate))
    total = base + (Decimal(minutes_billed) * rate)
    return total.quantize(Decimal("0.0001"))


def next_step_for_call(call: Call) -> str:
    if call.status == "blocked":
        return call.block_reason or "Not called"
    if call.outcome:
        return NEXT_STEP_BY_OUTCOME.get(call.outcome, "Review call")
    if call.status in {"failed", "needs_review"}:
        return "Needs technical review"
    if call.status == "cancelled":
        return "Cancelled"
    return "Waiting"


def _send_alert_webhook(*, first_name: str, outcome: str, call_id: str) -> None:
    app_settings = get_settings()
    if not app_settings.alert_webhook_url:
        return
    link = (
        f"{app_settings.crm_url.rstrip('/')}"
        if app_settings.crm_url
        else ""
    )
    payload = {
        "text": (
            f"Amdari call needs attention: {first_name} — {outcome}"
            + (f" ({link})" if link else "")
        ),
        "first_name": first_name,
        "outcome": outcome,
        "crm_url": link,
    }
    try:
        with httpx.Client(timeout=5.0) as client:
            client.post(app_settings.alert_webhook_url, json=payload)
    except Exception:
        # Alert failures must never break outcome persistence.
        logger.warning("Failed to deliver alert webhook for call %s", call_id)


def suppress_and_cancel_queued(db: Session, phone_e164: str | None, reason: str) -> None:
    if not phone_e164:
        return
    stmt = (
        pg_insert(Suppression)
        .values(phone_e164=phone_e164, reason=reason)
        .on_conflict_do_nothing(index_elements=["phone_e164"])
    )
    db.execute(stmt)

    lead_ids = [
        row[0] for row in db.query(Lead.id).filter(Lead.phone_e164 == phone_e164).all()
    ]
    if lead_ids:
        db.query(Call).filter(
            Call.lead_id.in_(lead_ids),
            Call.status == "queued",
        ).update(
            {"status": "cancelled", "summary": f"Cancelled: {reason}"},
            synchronize_session=False,
        )


def cancel_queued_for_lead(db: Session, lead_id: Any, reason: str) -> int:
    return (
        db.query(Call)
        .filter(
            Call.lead_id == lead_id,
            Call.status == "queued",
            Call.type.in_(("first_call", "callback")),
        )
        .update(
            {"status": "cancelled", "summary": f"Cancelled: {reason}"},
            synchronize_session=False,
        )
    )


def _base_dedupe_key(dedupe_key: str) -> str:
    if ":c" in dedupe_key:
        base, suffix = dedupe_key.rsplit(":c", 1)
        if suffix.isdigit():
            return base
    return dedupe_key


def _concurrency_retry_count(dedupe_key: str) -> int:
    if ":c" in dedupe_key:
        _, suffix = dedupe_key.rsplit(":c", 1)
        if suffix.isdigit():
            return int(suffix)
    return 0


def _default_summary(call_type: str, outcome: str, analysis: dict[str, Any]) -> str:
    if analysis.get("summary"):
        return str(analysis["summary"]).strip()
    if call_type == "onboarding":
        if outcome == "Onboarding explained":
            return "Payment confirmed on the call. Knows the next steps."
        if outcome == "Needs help":
            help_needed = str(analysis.get("help_needed") or "").strip()
            return (
                f"Payment confirmed on the call. Missing: {help_needed}."
                if help_needed
                else "Payment confirmed on the call. Needs help from Participant Support."
            )
    defaults = {
        "No answer": "Did not pick up.",
        "Wrong number": "Someone else answered or destination is invalid.",
        "Not interested": "Asked for no more calls. Added to the do not call list.",
        "Asked for a person": "Asked to speak with a person.",
        "Callback requested": "Requested a callback.",
        "Undecided": "Outcome could not be classified clearly.",
    }
    return defaults.get(outcome, f"Call finished with outcome: {outcome}.")


def _log_event(
    db: Session,
    *,
    direction: str,
    name: str,
    result: str,
    person: str | None = None,
    external_event_id: str | None = None,
    is_problem: bool = False,
    payload: dict[str, Any] | None = None,
) -> None:
    db.add(
        Event(
            direction=direction,
            name=name,
            external_event_id=external_event_id,
            person=person,
            payload=payload,
            result=result,
            is_problem=is_problem,
        )
    )


def apply_call_started(
    db: Session,
    call: Call,
    *,
    provider_call_id: str | None,
    started_at: datetime | None,
    external_event_id: str | None = None,
    direction: str = "Retell → Calls",
) -> bool:
    """Apply call_started idempotently. Returns False if event was already processed."""
    if external_event_id:
        exists = (
            db.query(Event.id)
            .filter(Event.external_event_id == external_event_id)
            .first()
        )
        if exists:
            return False

    lead = db.get(Lead, call.lead_id)
    person = f"{lead.first_name} {lead.last_name or ''}".strip() if lead else None

    if provider_call_id and not call.provider_call_id:
        call.provider_call_id = provider_call_id
    if started_at and call.started_at is None:
        call.started_at = started_at
    if call.status in {"queued", "dialing"}:
        call.status = "in_call"

    _log_event(
        db,
        direction=direction,
        name="call_started",
        person=person,
        external_event_id=external_event_id,
        result="Call connected" if call.status == "in_call" else "Ignored late call_started",
    )
    return True


def apply_call_result(
    db: Session,
    call: Call,
    snapshot: VoiceCallSnapshot,
    *,
    event_name: str = "call_analyzed",
    external_event_id: str | None = None,
    direction: str = "Calls → CRM",
    now: datetime | None = None,
    finalize_if_missing_analysis: bool = True,
) -> bool:
    """Apply call_ended / call_analyzed / reconciled snapshot in any order.

    Returns False if external_event_id was already processed.
    """
    current_time = now.astimezone(UTC) if now and now.tzinfo else (now or datetime.now(UTC))
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=UTC)

    if external_event_id:
        exists = (
            db.query(Event.id)
            .filter(Event.external_event_id == external_event_id)
            .first()
        )
        if exists:
            return False

    lead = db.get(Lead, call.lead_id)
    assert lead is not None
    person = f"{lead.first_name} {lead.last_name or ''}".strip()
    settings_row = get_or_create_settings(db)

    if snapshot.provider_call_id and not call.provider_call_id:
        call.provider_call_id = snapshot.provider_call_id
    if snapshot.started_at and call.started_at is None:
        call.started_at = snapshot.started_at
    if snapshot.ended_at:
        call.ended_at = snapshot.ended_at
    if snapshot.disconnection_reason:
        call.disconnection_reason = snapshot.disconnection_reason
    if snapshot.transcript:
        call.transcript = snapshot.transcript
    if snapshot.recording_url:
        call.recording_url = snapshot.recording_url
    if snapshot.duration_seconds is not None:
        call.duration_seconds = snapshot.duration_seconds
        call.cost_usd = calculate_cost_usd(
            provider_cost_usd=snapshot.cost_usd,
            duration_seconds=snapshot.duration_seconds,
            country=lead.country,
            phone_rates=settings_row.phone_rates,
        )

    analysis = snapshot.analysis or {}
    if analysis.get("main_concern"):
        call.main_concern = str(analysis["main_concern"]).strip()
    if analysis.get("start_timeline"):
        call.start_timeline = str(analysis["start_timeline"]).strip()
    if "wants_booking_link" in analysis and analysis["wants_booking_link"] is not None:
        call.wants_booking_link = bool(analysis["wants_booking_link"])
    if analysis.get("callback_at"):
        call.callback_at = str(analysis["callback_at"]).strip()
    if analysis.get("do_not_call") or analysis.get("user_requested_dnc"):
        call.do_not_call = True
    if event_name == "call_analyzed" or bool(analysis):
        call.analysis_received_at = current_time

    was_terminal = call.status in TERMINAL_CALL_STATUSES
    already_had_outcome = bool(call.outcome)

    # Check if this call was already finalized earlier (e.g. call_analyzed arrived before
    # call_ended, or a late call_ended enriched metadata). Never re-run side effects!
    if was_terminal and already_had_outcome:
        _log_event(
            db,
            direction=direction,
            name=event_name,
            person=person,
            external_event_id=external_event_id,
            result=f"Updated metadata ({call.outcome})",
        )
        return True

    reason = (snapshot.disconnection_reason or call.disconnection_reason or "").strip().lower()

    # 1. Concurrency limit reached — requeue ONLY if call never connected
    if reason == "concurrency_limit_reached":
        never_connected = call.started_at is None and snapshot.started_at is None
        retries = _concurrency_retry_count(call.dedupe_key)
        if never_connected and retries < MAX_CONCURRENCY_REQUEUES:
            call.status = "cancelled"
            call.summary = "Concurrency limit reached; requeued"
            new_key = f"{_base_dedupe_key(call.dedupe_key)}:c{retries + 1}"
            requeued = Call(
                lead_id=call.lead_id,
                payment_id=call.payment_id,
                type=call.type,
                attempt=call.attempt,
                parent_call_id=call.parent_call_id,
                dedupe_key=new_key,
                status="queued",
                scheduled_at=current_time + timedelta(minutes=1),
            )
            db.add(requeued)
            _log_event(
                db,
                direction=direction,
                name=event_name,
                person=person,
                external_event_id=external_event_id,
                result=(
                    f"Concurrency limit reached. Requeued "
                    f"({retries + 1}/{MAX_CONCURRENCY_REQUEUES})"
                ),
                is_problem=True,
            )
            return True
        call.status = "failed"
        call.summary = "Concurrency limit reached"
        _log_event(
            db,
            direction=direction,
            name=event_name,
            person=person,
            external_event_id=external_event_id,
            result="Failed: concurrency_limit_reached",
            is_problem=True,
        )
        return True

    # 2. Immediate system-pausing billing / permission failures
    if reason in PAUSE_IMMEDIATELY_REASONS:
        call.status = "failed"
        call.summary = f"Failed: {reason}"
        settings_row.paused = True
        settings_row.pause_reason = f"Auto-paused due to {reason}"
        _log_event(
            db,
            direction=direction,
            name=event_name,
            person=person,
            external_event_id=external_event_id,
            result=f"Failed ({reason}). System paused",
            is_problem=True,
        )
        return True

    # 3. Telephony/provider failures (3 in a row pauses the system)
    if reason in FAILURE_REASONS or reason.startswith("error_"):
        call.status = "failed"
        call.summary = f"Failed: {reason}"
        settings_row.consecutive_failures = (settings_row.consecutive_failures or 0) + 1
        result_msg = f"Failed: {reason}"
        if settings_row.consecutive_failures >= 3:
            settings_row.paused = True
            settings_row.pause_reason = (
                "Auto-paused after "
                f"{settings_row.consecutive_failures} consecutive failures ({reason})"
            )
            result_msg += ". System paused"
        _log_event(
            db,
            direction=direction,
            name=event_name,
            person=person,
            external_event_id=external_event_id,
            result=result_msg,
            is_problem=True,
        )
        return True

    # 4. Deterministic non-answer / wrong-number disconnection reasons
    # Also treat voicemail / call screener / machine-only calls as "No answer"
    # even when the agent itself hung up.
    machine_only = (
        analysis.get("in_voicemail") is True or analysis.get("reached_person") is False
    )
    outcome: str | None = None
    is_problem = False
    if reason in NO_ANSWER_REASONS:
        outcome = "No answer"
        if call.analysis_received_at is None:
            call.analysis_received_at = current_time
    elif reason in WRONG_NUMBER_REASONS:
        outcome = "Wrong number"
        if call.analysis_received_at is None:
            call.analysis_received_at = current_time
    elif machine_only:
        outcome = "No answer"
        if call.analysis_received_at is None:
            call.analysis_received_at = current_time
    else:
        # Use call analysis outcome
        allowed = ONBOARDING_OUTCOMES if call.type == "onboarding" else FIRST_CALL_OUTCOMES
        raw_outcome = str(analysis.get("outcome") or "").strip()
        if raw_outcome in allowed:
            outcome = raw_outcome
        elif not finalize_if_missing_analysis and event_name == "call_ended":
            # Wait for call_analyzed to supply the outcome.
            call.status = "in_call" if call.status == "dialing" else call.status
            _log_event(
                db,
                direction=direction,
                name=event_name,
                person=person,
                external_event_id=external_event_id,
                result="Call ended. Waiting for analysis",
            )
            return True
        else:
            outcome = "Needs help" if call.type == "onboarding" else "Undecided"
            is_problem = True

    call.status = "done"
    call.outcome = outcome
    call.summary = _default_summary(call.type, outcome, analysis)
    if call.ended_at is None:
        call.ended_at = current_time
    settings_row.consecutive_failures = 0

    _log_event(
        db,
        direction=direction,
        name=event_name,
        person=person,
        external_event_id=external_event_id,
        result=f"{outcome} (missing/invalid analysis)" if is_problem else outcome,
        is_problem=is_problem,
    )

    # 5. Post-outcome side effects (executed once since we returned early if already terminal)
    do_not_call = bool(analysis.get("do_not_call")) or bool(analysis.get("user_requested_dnc"))
    if outcome == "Not interested" or do_not_call:
        call.do_not_call = True
        suppress_and_cancel_queued(db, lead.phone_e164, "Asked not to be called")
        return True

    if outcome == "No answer" and call.attempt < settings_row.max_attempts:
        next_attempt = call.attempt + 1
        scheduled = next_day_different_slot(
            current_time, lead.region, list(lead.timezones or []), settings_row
        )
        retry_key = (
            f"onboarding:{call.payment_id}:{next_attempt}"
            if call.type == "onboarding" and call.payment_id
            else f"callback:{call.parent_call_id}:{next_attempt}"
            if call.type == "callback" and call.parent_call_id
            else f"first:{lead.phone_e164}:{next_attempt}"
        )
        exists = db.query(Call.id).filter(Call.dedupe_key == retry_key).first()
        if not exists and lead.phone_e164:
            retry_call = Call(
                lead_id=lead.id,
                payment_id=call.payment_id,
                type=call.type,
                attempt=next_attempt,
                parent_call_id=call.parent_call_id,
                dedupe_key=retry_key,
                status="queued",
                scheduled_at=scheduled,
            )
            eligibility = can_call(db, retry_call, lead, settings_row, scheduled)
            if eligibility.decision == "blocked":
                retry_call.status = "blocked"
                retry_call.block_reason = eligibility.reason
                retry_call.summary = eligibility.reason
            elif eligibility.decision == "wait" and eligibility.wait_until:
                retry_call.scheduled_at = eligibility.wait_until
            db.add(retry_call)

    if outcome == "Callback requested":
        cb_time = parse_callback_at(
            analysis.get("callback_at"),
            list(lead.timezones or []),
            lead.region,
            settings_row,
            current_time,
        )
        if cb_time is not None:
            cb_key = f"callback:{call.id}:1"
            if db.query(Call.id).filter(Call.dedupe_key == cb_key).first() is None:
                cb_call = Call(
                    lead_id=lead.id,
                    type="callback",
                    attempt=1,
                    parent_call_id=call.id,
                    dedupe_key=cb_key,
                    status="queued",
                    scheduled_at=cb_time,
                )
                eligibility = can_call(db, cb_call, lead, settings_row, cb_time)
                if eligibility.decision == "blocked":
                    cb_call.status = "blocked"
                    cb_call.block_reason = eligibility.reason
                    cb_call.summary = eligibility.reason
                db.add(cb_call)

    if outcome in {"Asked for a person", "Needs help"}:
        _send_alert_webhook(
            first_name=lead.first_name,
            outcome=outcome,
            call_id=str(call.id),
        )

    return True
