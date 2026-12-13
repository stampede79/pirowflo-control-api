from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select, text

from database.engine import SessionLocal
from database.models import (
    Activity,
    Workout,
    WorkoutActivityLink,
    WorkoutExecutionIntent,
)
from workout_execution_service import (
    ACTIVE_STATUSES,
    _expire_in_session,
    utc_now,
)


LOCAL_TIMEZONE = ZoneInfo("Europe/Berlin")

START_TOLERANCE = timedelta(minutes=10)
MIN_DURATION_TOLERANCE = 300
DURATION_TOLERANCE_RATIO = 0.20


def utc_to_local(value: datetime) -> datetime:
    return (
        value.replace(tzinfo=timezone.utc)
        .astimezone(LOCAL_TIMEZONE)
        .replace(tzinfo=None)
    )


def candidate_activities(session, intent, now):
    start = utc_to_local(
        intent.started_at - START_TOLERANCE
    )

    end = utc_to_local(
        intent.started_at + START_TOLERANCE
    )

    return list(
        session.scalars(
            select(Activity)
            .where(
                Activity.start_time >= start,
                Activity.start_time <= end,
            )
            .order_by(Activity.start_time)
        ).all()
    )


def duration_matches(intent, activity):
    if intent.finished_at is None:
        return False

    if (
        activity.duration_seconds is None
        or activity.duration_seconds <= 0
    ):
        return False

    expected = (
        intent.finished_at - intent.started_at
    ).total_seconds()

    if expected <= 0:
        return False

    tolerance = max(
        MIN_DURATION_TOLERANCE,
        expected * DURATION_TOLERANCE_RATIO,
    )

    return (
        abs(activity.duration_seconds - expected)
        <= tolerance
    )


def reserved_activity_ids(session, now):
    intents = session.scalars(
        select(WorkoutExecutionIntent).where(
            WorkoutExecutionIntent.status.in_(
                ACTIVE_STATUSES
            ),
            WorkoutExecutionIntent.expires_at > now,
        )
    ).all()

    reserved = set()

    for intent in intents:
        for activity in candidate_activities(
            session, intent, now
        ):
            reserved.add(activity.id)

    return reserved


def resolve_execution_intents() -> dict:
    result = {
        "linked": [],
        "waiting": [],
        "ambiguous": [],
        "conflicts": [],
        "expired": 0,
    }

    with SessionLocal() as session:
        session.execute(text("BEGIN IMMEDIATE"))

        now = utc_now()

        result["expired"] = _expire_in_session(
            session, now
        )

        intents = session.scalars(
            select(WorkoutExecutionIntent)
            .where(
                WorkoutExecutionIntent.status.in_(
                    ACTIVE_STATUSES
                )
            )
            .order_by(WorkoutExecutionIntent.started_at)
        ).all()

        candidates_by_intent = {}
        claims = {}

        for intent in intents:
            candidates = candidate_activities(
                session, intent, now
            )

            candidates_by_intent[intent.id] = candidates

            for activity in candidates:
                claims.setdefault(
                    activity.id, set()
                ).add(intent.id)

        for intent in intents:
            if intent.status == "started":
                continue

            workout = session.get(
                Workout, intent.workout_id
            )

            if workout is None:
                result["conflicts"].append(intent.id)
                continue

            existing_link = session.scalar(
                select(WorkoutActivityLink)
                .where(
                    WorkoutActivityLink.workout_id
                    == workout.id
                )
                .limit(1)
            )

            if existing_link is not None:
                intent.activity_id = existing_link.activity_id
                intent.status = "linked"
                intent.updated_at = now
                continue

            if workout.status not in (
                "planned", "missed"
            ):
                result["conflicts"].append(intent.id)
                continue

            candidates = [
                activity
                for activity in candidates_by_intent[intent.id]
                if duration_matches(intent, activity)
            ]

            if not candidates:
                result["waiting"].append(intent.id)
                continue

            if (
                len(candidates) != 1
                or len(claims[candidates[0].id]) != 1
            ):
                intent.status = "ambiguous"
                intent.updated_at = now
                result["ambiguous"].append(intent.id)
                continue

            activity = candidates[0]

            activity_link = session.scalar(
                select(WorkoutActivityLink)
                .where(
                    WorkoutActivityLink.activity_id
                    == activity.id
                )
                .limit(1)
            )

            if activity_link is not None:
                intent.status = "ambiguous"
                intent.updated_at = now
                result["conflicts"].append(intent.id)
                continue

            session.add(
                WorkoutActivityLink(
                    workout_id=workout.id,
                    activity_id=activity.id,
                    status="confirmed",
                    match_score=1.0,
                )
            )

            workout.status = "completed"

            intent.activity_id = activity.id
            intent.status = "linked"
            intent.updated_at = now

            session.flush()

            result["linked"].append(
                {
                    "execution_id": intent.id,
                    "workout_id": workout.id,
                    "endurain_activity_id":
                        activity.endurain_activity_id,
                }
            )

        session.commit()

    return result
