from datetime import datetime, timedelta, timezone

from sqlalchemy import select, text

from database.engine import SessionLocal
from database.models import (
    Workout,
    WorkoutActivityLink,
    WorkoutExecutionIntent,
)


EXECUTION_TIMEOUT = timedelta(hours=6)
ACTIVITY_SYNC_TIMEOUT = timedelta(hours=72)

ACTIVE_STATUSES = (
    "started",
    "awaiting_activity",
    "ambiguous",
)


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _serialize(intent: WorkoutExecutionIntent) -> dict:
    def timestamp(value):
        if value is None:
            return None

        return value.replace(
            tzinfo=timezone.utc
        ).isoformat()

    return {
        "execution_id": intent.id,
        "workout_id": intent.workout_id,
        "activity_id": intent.activity_id,
        "status": intent.status,
        "started_at": timestamp(intent.started_at),
        "finished_at": timestamp(intent.finished_at),
        "expires_at": timestamp(intent.expires_at),
    }


def _expire_in_session(session, now):
    intents = session.scalars(
        select(WorkoutExecutionIntent).where(
            WorkoutExecutionIntent.status.in_(
                ACTIVE_STATUSES
            ),
            WorkoutExecutionIntent.expires_at <= now,
        )
    ).all()

    for intent in intents:
        intent.status = "expired"
        intent.updated_at = now

    session.flush()

    return len(intents)


def start_execution(workout_id: int) -> dict:
    now = utc_now()

    with SessionLocal() as session:
        session.execute(text("BEGIN IMMEDIATE"))

        _expire_in_session(session, now)

        workout = session.get(Workout, workout_id)

        if workout is None:
            raise ValueError("Workout not found")

        if workout.status not in ("planned", "missed"):
            raise ValueError("Workout cannot be started")

        existing_link = session.scalar(
            select(WorkoutActivityLink).where(
                WorkoutActivityLink.workout_id
                == workout_id
            )
        )

        if existing_link is not None:
            raise ValueError("Workout already linked")

        existing = session.scalar(
            select(WorkoutExecutionIntent).where(
                WorkoutExecutionIntent.workout_id
                == workout_id,
                WorkoutExecutionIntent.status.in_(
                    ACTIVE_STATUSES
                ),
            ).limit(1)
        )

        if existing is not None:
            if existing.status != "started":
                raise ValueError(
                    "Workout awaiting activity"
                )

            result = _serialize(existing)
            session.commit()
            return result

        running = session.scalar(
            select(WorkoutExecutionIntent).where(
                WorkoutExecutionIntent.status
                == "started"
            ).limit(1)
        )

        if running is not None:
            raise ValueError(
                "Another workout is already running"
            )

        intent = WorkoutExecutionIntent(
            workout_id=workout_id,
            status="started",
            started_at=now,
            expires_at=now + EXECUTION_TIMEOUT,
            created_at=now,
            updated_at=now,
        )

        session.add(intent)
        session.flush()

        result = _serialize(intent)

        session.commit()

        return result


def finish_execution(execution_id: int) -> dict:
    now = utc_now()

    with SessionLocal() as session:
        session.execute(text("BEGIN IMMEDIATE"))

        intent = session.get(
            WorkoutExecutionIntent,
            execution_id,
        )

        if intent is None:
            raise ValueError("Execution not found")

        if intent.status in (
            "awaiting_activity",
            "ambiguous",
            "linked",
        ):
            return _serialize(intent)

        if (
            intent.status != "started"
            or intent.expires_at <= now
        ):
            raise ValueError(
                "Execution cannot be finished"
            )

        intent.status = "awaiting_activity"
        intent.finished_at = now
        intent.expires_at = (
            now + ACTIVITY_SYNC_TIMEOUT
        )
        intent.updated_at = now

        result = _serialize(intent)

        session.commit()

        return result


def cancel_execution(execution_id: int) -> dict:
    now = utc_now()

    with SessionLocal() as session:
        session.execute(text("BEGIN IMMEDIATE"))

        intent = session.get(
            WorkoutExecutionIntent,
            execution_id,
        )

        if intent is None:
            raise ValueError("Execution not found")

        if intent.status == "cancelled":
            return _serialize(intent)

        if (
            intent.status != "started"
            or intent.expires_at <= now
        ):
            raise ValueError(
                "Execution cannot be cancelled"
            )

        intent.status = "cancelled"
        intent.updated_at = now

        result = _serialize(intent)

        session.commit()

        return result


def expire_executions() -> int:
    with SessionLocal() as session:
        session.execute(text("BEGIN IMMEDIATE"))

        count = _expire_in_session(
            session,
            utc_now(),
        )

        session.commit()

        return count
