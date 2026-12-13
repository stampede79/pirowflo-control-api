from datetime import datetime, timedelta

import pytest

from sqlalchemy import select

from database.models import (
    Activity,
    Workout,
    WorkoutActivityLink,
    WorkoutExecutionIntent,
)

import workout_execution_service as wes
import workout_execution_linker as wel

from database.test.test_workout_execution_service import (
    db,
    create_workout,
    get_execution,
    NOW,
)


@pytest.fixture
def linker_db(db, monkeypatch):
    monkeypatch.setattr(wel, "SessionLocal", db)
    monkeypatch.setattr(wel, "utc_now", lambda: NOW)

    return db


def create_activity(
    db,
    activity_id=12345,
    offset_minutes=0,
    duration_seconds=2400,
):
    with db() as session:
        activity = Activity(
            endurain_activity_id=activity_id,
            start_time=wel.utc_to_local(
                NOW + timedelta(minutes=offset_minutes)
            ),
            duration_seconds=duration_seconds,
        )

        session.add(activity)
        session.commit()

        return activity.id


def start_and_finish(db, monkeypatch, workout_id):
    execution_id = wes.start_execution(
        workout_id
    )["execution_id"]

    finished_at = NOW + timedelta(minutes=40)

    monkeypatch.setattr(
        wes, "utc_now", lambda: finished_at
    )

    monkeypatch.setattr(
        wel, "utc_now", lambda: finished_at
    )

    wes.finish_execution(execution_id)

    return execution_id


def test_catch_up_links_original_workout(
    linker_db, monkeypatch
):
    workout_id = create_workout(
        linker_db, status="missed"
    )

    execution_id = start_and_finish(
        linker_db, monkeypatch, workout_id
    )

    activity_id = create_activity(linker_db)

    result = wel.resolve_execution_intents()

    assert len(result["linked"]) == 1

    with linker_db() as session:
        workout = session.get(Workout, workout_id)
        intent = session.get(
            WorkoutExecutionIntent, execution_id
        )

        assert workout.status == "completed"
        assert workout.scheduled_date == (
            NOW.date() - timedelta(days=1)
        )

        assert intent.status == "linked"
        assert intent.activity_id == activity_id

        link = session.scalar(
            select(WorkoutActivityLink)
        )

        assert link.workout_id == workout_id
        assert link.activity_id == activity_id


def test_waits_for_delayed_activity(
    linker_db, monkeypatch
):
    workout_id = create_workout(linker_db)

    execution_id = start_and_finish(
        linker_db, monkeypatch, workout_id
    )

    result = wel.resolve_execution_intents()

    assert execution_id in result["waiting"]
    assert result["linked"] == []

    create_activity(linker_db)

    result = wel.resolve_execution_intents()

    assert len(result["linked"]) == 1


def test_multiple_candidates_are_ambiguous(
    linker_db, monkeypatch
):
    workout_id = create_workout(linker_db)

    execution_id = start_and_finish(
        linker_db, monkeypatch, workout_id
    )

    create_activity(linker_db, activity_id=1001)
    create_activity(linker_db, activity_id=1002)

    result = wel.resolve_execution_intents()

    assert result["linked"] == []
    assert execution_id in result["ambiguous"]

    intent = get_execution(linker_db, execution_id)

    assert intent.status == "ambiguous"


def test_wrong_duration_is_not_linked(
    linker_db, monkeypatch
):
    workout_id = create_workout(linker_db)

    execution_id = start_and_finish(
        linker_db, monkeypatch, workout_id
    )

    create_activity(
        linker_db,
        duration_seconds=300,
    )

    result = wel.resolve_execution_intents()

    assert result["linked"] == []
    assert execution_id in result["waiting"]


def test_activity_outside_time_window(
    linker_db, monkeypatch
):
    workout_id = create_workout(linker_db)

    execution_id = start_and_finish(
        linker_db, monkeypatch, workout_id
    )

    create_activity(
        linker_db,
        offset_minutes=30,
    )

    result = wel.resolve_execution_intents()

    assert result["linked"] == []
    assert execution_id in result["waiting"]


def test_running_execution_reserves_activity(
    linker_db
):
    workout_id = create_workout(linker_db)

    wes.start_execution(workout_id)

    activity_id = create_activity(linker_db)

    with linker_db() as session:
        reserved = wel.reserved_activity_ids(
            session, NOW
        )

    assert activity_id in reserved

    result = wel.resolve_execution_intents()

    assert result["linked"] == []


def test_cancelled_execution_is_ignored(linker_db):
    workout_id = create_workout(linker_db)

    execution_id = wes.start_execution(
        workout_id
    )["execution_id"]

    wes.cancel_execution(execution_id)

    activity_id = create_activity(linker_db)

    result = wel.resolve_execution_intents()

    assert result["linked"] == []

    with linker_db() as session:
        reserved = wel.reserved_activity_ids(
            session, NOW
        )

    assert activity_id not in reserved


def test_already_linked_activity_is_protected(
    linker_db, monkeypatch
):
    workout_id = create_workout(linker_db)
    other_workout_id = create_workout(
        linker_db, days_ago=0
    )

    execution_id = start_and_finish(
        linker_db, monkeypatch, workout_id
    )

    activity_id = create_activity(linker_db)

    with linker_db() as session:
        session.add(
            WorkoutActivityLink(
                workout_id=other_workout_id,
                activity_id=activity_id,
                status="confirmed",
                match_score=1.0,
            )
        )
        session.commit()

    result = wel.resolve_execution_intents()

    assert result["linked"] == []
    assert execution_id in result["conflicts"]


def test_repeated_resolution_is_idempotent(
    linker_db, monkeypatch
):
    workout_id = create_workout(linker_db)

    start_and_finish(
        linker_db, monkeypatch, workout_id
    )

    create_activity(linker_db)

    first = wel.resolve_execution_intents()
    second = wel.resolve_execution_intents()

    assert len(first["linked"]) == 1
    assert second["linked"] == []

    with linker_db() as session:
        links = session.scalars(
            select(WorkoutActivityLink)
        ).all()

        assert len(links) == 1


def test_expired_execution_is_ignored(
    linker_db, monkeypatch
):
    workout_id = create_workout(linker_db)

    execution_id = start_and_finish(
        linker_db, monkeypatch, workout_id
    )

    create_activity(linker_db)

    monkeypatch.setattr(
        wel,
        "utc_now",
        lambda: NOW + timedelta(hours=80),
    )

    result = wel.resolve_execution_intents()

    assert result["expired"] == 1
    assert result["linked"] == []

    intent = get_execution(linker_db, execution_id)

    assert intent.status == "expired"


@pytest.mark.parametrize(
    "utc_time, expected",
    [
        (
            datetime(2026, 12, 13, 10),
            datetime(2026, 12, 13, 11),
        ),
        (
            datetime(2026, 7, 13, 10),
            datetime(2026, 7, 13, 12),
        ),
    ],
)
def test_timezone_conversion(utc_time, expected):
    assert wel.utc_to_local(utc_time) == expected
