from datetime import timedelta

import pytest

from sqlalchemy import select

from database.models import (
    Workout,
    WorkoutActivityLink,
    WorkoutExecutionIntent,
)

import workout_activity_linker as wal
import workout_execution_linker as wel
import workout_execution_service as wes

from database.test.test_workout_execution_service import (
    db,
    create_workout,
    NOW,
)

from database.test.test_workout_execution_linker import (
    create_activity,
)


@pytest.fixture
def matching_db(db, monkeypatch):
    monkeypatch.setattr(wal, "SessionLocal", db)
    monkeypatch.setattr(wel, "SessionLocal", db)

    monkeypatch.setattr(wal, "utc_now", lambda: NOW)
    monkeypatch.setattr(wel, "utc_now", lambda: NOW)

    return db


def test_running_execution_protects_activity(
    matching_db,
):
    missed_id = create_workout(
        matching_db,
        status="missed",
    )

    today_id = create_workout(
        matching_db,
        days_ago=0,
    )

    wes.start_execution(missed_id)

    create_activity(matching_db)

    result = wal.link_open_workouts()

    assert result["created"] == []

    with matching_db() as session:
        today = session.get(Workout, today_id)

        assert today.status == "planned"

        links = session.scalars(
            select(WorkoutActivityLink)
        ).all()

        assert links == []


def test_catch_up_has_priority(
    matching_db, monkeypatch
):
    missed_id = create_workout(
        matching_db,
        status="missed",
    )

    today_id = create_workout(
        matching_db,
        days_ago=0,
    )

    execution_id = wes.start_execution(
        missed_id
    )["execution_id"]

    finished_at = NOW + timedelta(minutes=40)

    for module in (wes, wel, wal):
        monkeypatch.setattr(
            module,
            "utc_now",
            lambda: finished_at,
        )

    wes.finish_execution(execution_id)

    activity_id = create_activity(matching_db)

    execution_result = (
        wel.resolve_execution_intents()
    )

    regular_result = wal.link_open_workouts()

    assert len(execution_result["linked"]) == 1
    assert regular_result["created"] == []

    with matching_db() as session:
        missed = session.get(Workout, missed_id)
        today = session.get(Workout, today_id)

        assert missed.status == "completed"
        assert today.status == "planned"

        links = session.scalars(
            select(WorkoutActivityLink)
        ).all()

        assert len(links) == 1
        assert links[0].workout_id == missed_id
        assert links[0].activity_id == activity_id


def test_cancel_releases_reserved_activity(
    matching_db,
):
    missed_id = create_workout(
        matching_db,
        status="missed",
    )

    today_id = create_workout(
        matching_db,
        days_ago=0,
    )

    execution_id = wes.start_execution(
        missed_id
    )["execution_id"]

    create_activity(matching_db)

    wes.cancel_execution(execution_id)

    result = wal.link_open_workouts()

    assert len(result["created"]) == 1
    assert result["created"][0]["workout_id"] == today_id


def test_regular_matching_without_execution(
    matching_db,
):
    workout_id = create_workout(
        matching_db,
        days_ago=0,
    )

    create_activity(matching_db)

    result = wal.link_open_workouts()

    assert len(result["created"]) == 1
    assert result["created"][0]["workout_id"] == workout_id


def test_ambiguous_execution_protects_candidates(
    matching_db, monkeypatch
):
    missed_id = create_workout(
        matching_db,
        status="missed",
    )

    create_workout(
        matching_db,
        days_ago=0,
    )

    execution_id = wes.start_execution(
        missed_id
    )["execution_id"]

    finished_at = NOW + timedelta(minutes=40)

    for module in (wes, wel, wal):
        monkeypatch.setattr(
            module,
            "utc_now",
            lambda: finished_at,
        )

    wes.finish_execution(execution_id)

    create_activity(
        matching_db,
        activity_id=1001,
    )

    create_activity(
        matching_db,
        activity_id=1002,
    )

    execution_result = (
        wel.resolve_execution_intents()
    )

    assert execution_id in execution_result["ambiguous"]

    regular_result = wal.link_open_workouts()

    assert regular_result["created"] == []

    with matching_db() as session:
        links = session.scalars(
            select(WorkoutActivityLink)
        ).all()

        assert links == []

def test_manual_link_cannot_steal_reserved_activity(
    matching_db,
):
    missed_id = create_workout(
        matching_db,
        status="missed",
    )

    today_id = create_workout(
        matching_db,
        days_ago=0,
    )

    wes.start_execution(missed_id)

    create_activity(
        matching_db,
        activity_id=12345,
    )

    with pytest.raises(
        ValueError,
        match="Activity reserved for another workout",
    ):
        wal.link_workout_to_activity(
            today_id,
            12345,
        )

    with matching_db() as session:
        links = session.scalars(
            select(WorkoutActivityLink)
        ).all()

        assert links == []


def test_manual_link_to_reserved_workout_is_allowed(
    matching_db,
):
    missed_id = create_workout(
        matching_db,
        status="missed",
    )

    execution_id = wes.start_execution(
        missed_id
    )["execution_id"]

    activity_id = create_activity(
        matching_db,
        activity_id=12345,
    )

    result = wal.link_workout_to_activity(
        missed_id,
        12345,
    )

    assert result["workout_id"] == missed_id
    assert result["status"] == "confirmed"

    with matching_db() as session:
        workout = session.get(
            Workout, missed_id
        )

        intent = session.get(
            WorkoutExecutionIntent,
            execution_id,
        )

        assert workout.status == "completed"
        assert intent.status == "linked"
        assert intent.activity_id == activity_id

        reserved = wel.reserved_activity_ids(
            session, NOW
        )

        assert activity_id not in reserved

    result = wel.resolve_execution_intents()

    assert result["linked"] == []

    with matching_db() as session:
        links = session.scalars(
            select(WorkoutActivityLink)
        ).all()

        assert len(links) == 1