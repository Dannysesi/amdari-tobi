from __future__ import annotations

import logging
import signal
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.constants import ACTIVE_CALL_STATUSES
from app.db import get_session_factory
from app.models import Call, Event, Lead, SettingsRow
from app.services.crm_sync import run_crm_sync_tick, trigger_crm_retry_dispatch
from app.services.eligibility import can_call, get_or_create_settings
from app.services.outcomes import apply_call_result, build_dynamic_variables
from app.services.retention import run_retention_cleanup
from app.voice.base import (
    VoiceClientError,
    VoiceProvider,
    VoiceRateLimitError,
    VoiceTransientError,
)
from app.voice.fake import FakeVoiceProvider
from app.voice.retell import RetellVoiceProvider

logger = logging.getLogger(__name__)

_DEFAULT_FAKE_PROVIDER = FakeVoiceProvider()
_running = True


def build_voice_provider(settings: Settings) -> VoiceProvider:
    if settings.call_mode == "simulate":
        return _DEFAULT_FAKE_PROVIDER
    return RetellVoiceProvider(api_key=settings.retell_api_key)


def _agent_id_for_call(call: Call, settings: Settings) -> str:
    if call.type == "onboarding":
        return settings.retell_onboarding_agent_id or "sim-onboarding"
    return settings.retell_admissions_agent_id or "sim-admissions"


def _from_number_for_mode(settings: Settings) -> str:
    if settings.call_mode == "simulate":
        return "+442079460000"
    return settings.retell_from_number


def _dial_one_call(
    session_factory: sessionmaker[Session],
    provider: VoiceProvider,
    settings: Settings,
    call_id: object,
    *,
    now: datetime,
) -> None:
    # Step 1: Load call context after it has already been committed as `dialing`.
    with session_factory() as db:
        call = db.get(Call, call_id)
        if call is None or call.status != "dialing":
            return
        lead = db.get(Lead, call.lead_id)
        if lead is None or not lead.phone_e164:
            call.status = "blocked"
            call.block_reason = "Invalid phone number"
            call.summary = "Invalid phone number"
            db.commit()
            return
        settings_row = get_or_create_settings(db)
        dyn_vars = build_dynamic_variables(lead, call, settings_row, now)
        agent_id = _agent_id_for_call(call, settings)
        from_number = _from_number_for_mode(settings)
        to_number = lead.phone_e164
        idempotency_key = f"call-{call.id}"
        metadata = {"call_id": str(call.id)}
        person = f"{lead.first_name} {lead.last_name or ''}".strip()

    # Step 2: Call provider outside any DB transaction.
    try:
        started = provider.start_call(
            from_number=from_number,
            to_number=to_number,
            agent_id=agent_id,
            idempotency_key=idempotency_key,
            metadata=metadata,
            dynamic_variables=dyn_vars,
        )
    except VoiceRateLimitError as exc:
        with session_factory() as db:
            call = db.get(Call, call_id)
            if call is not None and call.status == "dialing" and not call.provider_call_id:
                call.status = "queued"
                call.claimed_at = None
                call.scheduled_at = now + timedelta(minutes=1)
                db.add(
                    Event(
                        direction="Calls",
                        name="call.rate_limited",
                        person=person,
                        result=f"Rate limited; requeued 1 min later ({exc})",
                        is_problem=True,
                    )
                )
                db.commit()
        return
    except VoiceClientError as exc:
        with session_factory() as db:
            call = db.get(Call, call_id)
            if call is not None and call.status == "dialing" and not call.provider_call_id:
                call.status = "failed"
                call.summary = f"Provider rejected call: {exc}"
                db.add(
                    Event(
                        direction="Calls",
                        name="call.failed",
                        person=person,
                        result=f"Failed: {exc}",
                        is_problem=True,
                    )
                )
                db.commit()
        return
    except VoiceTransientError as exc:
        # Leave in `dialing` for the cleanup step. Never redial blindly.
        logger.warning("Transient error starting call %s: %s", call_id, exc)
        return
    except Exception:
        # Unknown error after claiming — leave in `dialing` for safe reconciliation.
        logger.exception("Unexpected error starting call %s", call_id)
        return

    # Step 3: Persist provider_call_id.
    with session_factory() as db:
        call = db.get(Call, call_id)
        if call is not None and not call.provider_call_id:
            call.provider_call_id = started.provider_call_id
            db.commit()

    # In simulate mode, complete the simulated call through the exact same outcome path.
    if isinstance(provider, FakeVoiceProvider):
        snapshot = provider.get_call(started.provider_call_id)
        with session_factory() as db:
            call = db.get(Call, call_id)
            if call is not None:
                apply_call_result(
                    db,
                    call,
                    snapshot,
                    event_name="call.completed",
                    external_event_id=f"sim:ended:{started.provider_call_id}",
                    direction="Calls → CRM",
                    now=now,
                    finalize_if_missing_analysis=True,
                )
                db.commit()


def run_worker_tick(
    session_factory: sessionmaker[Session],
    provider: VoiceProvider,
    settings: Settings,
    *,
    now: datetime | None = None,
    run_cleanup: bool = False,
) -> int:
    """Execute one worker iteration. Returns number of calls claimed and dialed."""
    current = now.astimezone(UTC) if now and now.tzinfo else (now or datetime.now(UTC))
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)

    claimed_ids: list[object] = []

    with session_factory() as db:
        settings_row = get_or_create_settings(db)
        settings_row.worker_heartbeat_at = current

        if not settings_row.paused:
            active_count = (
                db.query(Call.id)
                .filter(Call.status.in_(ACTIVE_CALL_STATUSES))
                .count()
            )
            free_lines = max(0, settings_row.max_lines - active_count)

            if free_lines > 0:
                candidates = (
                    db.query(Call)
                    .filter(Call.status == "queued", Call.scheduled_at <= current)
                    .order_by(Call.scheduled_at.asc(), Call.created_at.asc())
                    .with_for_update(skip_locked=True)
                    .limit(free_lines)
                    .all()
                )
                for call in candidates:
                    lead = db.get(Lead, call.lead_id)
                    if lead is None:
                        call.status = "blocked"
                        call.block_reason = "Lead missing"
                        call.summary = "Lead missing"
                        continue

                    decision = can_call(
                        db,
                        call,
                        lead,
                        settings_row,
                        current,
                        mode=settings.call_mode,
                        test_numbers=settings.test_number_set,
                    )
                    if decision.decision == "blocked":
                        call.status = "blocked"
                        call.block_reason = decision.reason
                        call.summary = decision.reason
                        db.add(
                            Event(
                                direction="Calls",
                                name="call.blocked",
                                person=f"{lead.first_name} {lead.last_name or ''}".strip(),
                                result=f"Not called. {decision.reason}",
                                is_problem=True,
                            )
                        )
                        continue
                    if decision.decision == "wait":
                        if decision.wait_until is not None:
                            call.scheduled_at = decision.wait_until
                        continue

                    call.status = "dialing"
                    call.claimed_at = current
                    claimed_ids.append(call.id)

        # COMMIT BEFORE contacting the voice provider.
        db.commit()

    for call_id in claimed_ids:
        _dial_one_call(session_factory, provider, settings, call_id, now=current)

    if run_cleanup:
        run_stuck_call_cleanup(session_factory, provider, settings, now=current)
        # Once a minute, ask the CRM to retry any pending aiDispatch entries.
        trigger_crm_retry_dispatch(settings, now=current)

    # Deliver pending call.completed webhooks without ever blocking calling.
    run_crm_sync_tick(session_factory, settings, now=current)

    return len(claimed_ids)


def run_stuck_call_cleanup(
    session_factory: sessionmaker[Session],
    provider: VoiceProvider,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> None:
    """Section 10 cleanup loop (runs once a minute):

    - `dialing` > 2 min with no provider_call_id:
      retry with the SAME idempotency key while < 30 min since claimed_at.
      After 30 min, mark `needs_review`. Never redial automatically.
    - `dialing` or `in_call` > 15 min with a provider_call_id:
      fetch the call from the provider and process it as if webhook arrived.
    """
    current = now.astimezone(UTC) if now and now.tzinfo else (now or datetime.now(UTC))
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)

    retry_no_id: list[object] = []
    reconcile_with_id: list[tuple[object, str]] = []

    with session_factory() as db:
        stuck_no_id = (
            db.query(Call)
            .filter(
                Call.status == "dialing",
                Call.provider_call_id.is_(None),
                Call.claimed_at.is_not(None),
                Call.claimed_at <= current - timedelta(minutes=2),
            )
            .all()
        )
        for call in stuck_no_id:
            if call.claimed_at is None:
                continue
            age = current - call.claimed_at
            if age >= timedelta(minutes=30):
                call.status = "needs_review"
                call.summary = "Stuck in dialing without provider call id for over 30 minutes"
                lead = db.get(Lead, call.lead_id)
                db.add(
                    Event(
                        direction="Calls",
                        name="call.needs_review",
                        person=f"{lead.first_name} {lead.last_name or ''}".strip()
                        if lead
                        else None,
                        result="Marked needs_review (no provider_call_id after 30 min)",
                        is_problem=True,
                    )
                )
            else:
                retry_no_id.append(call.id)

        stuck_with_id = (
            db.query(Call)
            .filter(
                Call.status.in_(ACTIVE_CALL_STATUSES),
                Call.provider_call_id.is_not(None),
                Call.claimed_at.is_not(None),
                Call.claimed_at <= current - timedelta(minutes=15),
            )
            .all()
        )
        for call in stuck_with_id:
            if call.provider_call_id:
                reconcile_with_id.append((call.id, call.provider_call_id))

        db.commit()

    # Retry calls without provider_call_id using the EXACT same idempotency_key.
    for call_id in retry_no_id:
        _dial_one_call(session_factory, provider, settings, call_id, now=current)

    # Reconcile long-running calls that DO have a provider_call_id.
    for call_id, provider_call_id in reconcile_with_id:
        try:
            snapshot = provider.get_call(provider_call_id)
        except Exception:
            logger.warning("Failed to reconcile call %s (%s)", call_id, provider_call_id)
            continue
        if snapshot.status == "ended" or snapshot.disconnection_reason:
            with session_factory() as db:
                call = db.get(Call, call_id)
                if call is not None:
                    apply_call_result(
                        db,
                        call,
                        snapshot,
                        event_name="call.reconciled",
                        external_event_id=f"reconcile:{provider_call_id}:{snapshot.status}",
                        direction="Retell → Calls",
                        now=current,
                        finalize_if_missing_analysis=True,
                    )
                    db.commit()


def _handle_stop(signum: int, _frame: object) -> None:
    global _running
    logger.info("Received signal %s; shutting down worker", signum)
    _running = False


def run_forever() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = get_settings()
    settings.validate_for_mode()
    session_factory = get_session_factory()
    provider = build_voice_provider(settings)

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    logger.info("Worker started in CALL_MODE=%s", settings.call_mode)
    last_cleanup = 0.0
    last_retention = 0.0
    while _running:
        now_mono = time.monotonic()
        should_cleanup = (now_mono - last_cleanup) >= 60.0
        should_retention = last_retention == 0.0 or (now_mono - last_retention) >= 86400.0
        try:
            run_worker_tick(session_factory, provider, settings, run_cleanup=should_cleanup)
            if should_cleanup:
                last_cleanup = now_mono
            if should_retention:
                with session_factory() as db:
                    run_retention_cleanup(db, retention_days=settings.retention_days)
                last_retention = now_mono
        except Exception:
            logger.exception("Worker tick failed")
        time.sleep(settings.worker_poll_seconds)

    logger.info("Worker stopped")


def _update_heartbeat(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as db:
        row = db.get(SettingsRow, 1)
        if row is not None:
            row.worker_heartbeat_at = datetime.now(UTC)
            db.commit()


if __name__ == "__main__":
    run_forever()
