from database.engine import SessionLocal
from database.models import (
    Workout,
    WorkoutActivityLink,
    WorkoutExecutionIntent,
)
from database.repositories.activity_repository import (
    ActivityRepository,
)
from datetime import date, timedelta

from sqlalchemy import select, text

from workout_execution_linker import (
    reserved_activity_ids,
)

from workout_execution_service import (
    ACTIVE_STATUSES,
    utc_now,
)

from workout_execution_linker import (
    candidate_activities,
    reserved_activity_ids,
)


def link_workout_to_activity(
    workout_id: int,
    endurain_activity_id: int,
) -> dict:
    with SessionLocal() as session:
        session.execute(text("BEGIN IMMEDIATE"))

        workout = session.get(
            Workout,
            workout_id,
        )

        if workout is None:
            raise ValueError("Workout not found")

        activity_repository = ActivityRepository(
            session
        )

        activity = activity_repository.get_by_endurain_id(
            endurain_activity_id
        )

        if activity is None:
            raise ValueError("Activity not found")

        now = utc_now()

        active_intents = session.scalars(
            select(WorkoutExecutionIntent).where(
                WorkoutExecutionIntent.status.in_(
                    ACTIVE_STATUSES
                ),
                WorkoutExecutionIntent.expires_at > now,
            )
        ).all()

        for intent in active_intents:
            if intent.workout_id == workout.id:
                continue

            candidates = candidate_activities(
                session, intent, now
            )

            if any(
                candidate.id == activity.id
                for candidate in candidates
            ):
                raise ValueError(
                    "Activity reserved for another workout"
                )

        existing_workout_link = session.scalar(
            select(WorkoutActivityLink)
            .where(
                WorkoutActivityLink.workout_id
                == workout.id
            )
        )

        if existing_workout_link is not None:
            raise ValueError(
                "Workout already linked"
            )

        existing_activity_link = session.scalar(
            select(WorkoutActivityLink)
            .where(
                WorkoutActivityLink.activity_id
                == activity.id
            )
        )

        if existing_activity_link is not None:
            raise ValueError(
                "Activity already linked"
            )

        link = WorkoutActivityLink(
            workout_id=workout.id,
            activity_id=activity.id,
            status="confirmed",
            match_score=1.0,
        )

        session.add(link)

        workout.status = "completed"

        for intent in active_intents:
            if intent.workout_id != workout.id:
                continue

            intent.activity_id = activity.id
            intent.status = "linked"
            intent.updated_at = now

        session.commit()

        return {
            "workout_id":
                workout.id,
            "endurain_activity_id":
                activity.endurain_activity_id,
            "status":
                "confirmed",
        }

def link_open_workouts() -> dict:
    created = []
    ambiguous = []
    unmatched = []
    missed = []

    with SessionLocal() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        now = utc_now()

        reserved_ids = reserved_activity_ids(
            session, now
        )

        reserved_workout_ids = set(
            session.scalars(
                select(
                    WorkoutExecutionIntent.workout_id
                ).where(
                    WorkoutExecutionIntent.status.in_(
                        ACTIVE_STATUSES
                    ),
                    WorkoutExecutionIntent.expires_at > now,
                )
            ).all()
        )
        activity_repository = (
            ActivityRepository(session)
        )

        workouts = session.scalars(
            select(Workout)
            .where(
                Workout.status == "planned",
                Workout.scheduled_date <= date.today(),
            )
            .order_by(
                Workout.scheduled_date
            )
        ).all()

        already_linked_activity_ids = set(
            session.scalars(
                select(
                    WorkoutActivityLink.activity_id
                )
            ).all()
        )

        for workout in workouts:
            if workout.id in reserved_workout_ids:
                continue
            existing_link = session.scalar(
                select(WorkoutActivityLink)
                .where(
                    WorkoutActivityLink.workout_id
                    == workout.id
                )
            )

            if existing_link is not None:
                continue

            activities = (
                activity_repository.get_for_date(
                    workout.scheduled_date
                )
            )

            candidates = [
                activity
                for activity in activities
                if activity.id
                not in already_linked_activity_ids
                and activity.id not in reserved_ids
            ]

            if not candidates and any(
                activity.id in reserved_ids
                and activity.id not in already_linked_activity_ids
                for activity in activities
            ):
                unmatched.append(
                    {
                        "workout_id": workout.id,
                        "date": workout.scheduled_date,
                        "name": workout.name,
                    }
                )
                continue

            if not candidates:
                missed_before = date.today() - timedelta(days=1)

                if workout.scheduled_date < missed_before:
                    workout.status = "missed"

                    missed.append(
                        {
                            "workout_id": workout.id,
                            "date":
                                workout.scheduled_date,
                            "name": workout.name,
                        }
                    )
                else:
                    unmatched.append(
                        {
                            "workout_id": workout.id,
                            "date":
                                workout.scheduled_date,
                            "name": workout.name,
                        }
                    )

                continue

            if len(candidates) > 1:
                ambiguous.append(
                    {
                        "workout_id": workout.id,
                        "date":
                            workout.scheduled_date,
                        "name": workout.name,
                        "activity_ids": [
                            activity.endurain_activity_id
                            for activity
                            in candidates
                        ],
                    }
                )
                continue

            activity = candidates[0]

            link = WorkoutActivityLink(
                workout_id=workout.id,
                activity_id=activity.id,
                status="automatic",
                match_score=1.0,
            )

            session.add(link)

            workout.status = "completed"

            already_linked_activity_ids.add(
                activity.id
            )

            created.append(
                {
                    "workout_id": workout.id,
                    "date":
                        workout.scheduled_date,
                    "endurain_activity_id":
                        activity.endurain_activity_id,
                }
            )

        session.commit()

    return {
        "created": created,
        "ambiguous": ambiguous,
        "unmatched": unmatched,
        "missed": missed,
    }
