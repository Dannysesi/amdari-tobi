from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.models import Call, Event


def run_retention_cleanup(
    db: Session,
    *,
    retention_days: int,
    now: datetime | None = None,
) -> dict[str, int]:
    """Delete transcripts, recording URLs, and event payloads older than `retention_days`.

    Preserves outcomes, summaries, consent records, suppressions, and audit rows.
    """
    current = now.astimezone(UTC) if now and now.tzinfo else (now or datetime.now(UTC))
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    cutoff = current - timedelta(days=max(1, retention_days))

    calls_cleared = (
        db.query(Call)
        .filter(
            func.coalesce(Call.ended_at, Call.created_at) < cutoff,
            or_(Call.transcript.is_not(None), Call.recording_url.is_not(None)),
        )
        .update(
            {Call.transcript: None, Call.recording_url: None},
            synchronize_session=False,
        )
    )

    events_cleared = (
        db.query(Event)
        .filter(Event.created_at < cutoff, Event.payload.is_not(None))
        .update({Event.payload: None}, synchronize_session=False)
    )

    if calls_cleared or events_cleared:
        db.add(
            Event(
                direction="Calls",
                name="retention.cleanup",
                result=(
                    f"Cleared {calls_cleared} call transcript/recording entries "
                    f"and {events_cleared} event payloads older than {retention_days} days"
                ),
                is_problem=False,
            )
        )

    db.commit()
    return {"calls_cleared": int(calls_cleared), "events_cleared": int(events_cleared)}
