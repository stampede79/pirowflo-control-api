from datetime import datetime, timedelta

import pytest

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from database.engine import Base
from database.models import (
    Activity,
    Workout,
    WorkoutActivityLink,
    WorkoutExecutionIntent,
)

import workout_execution_service as wes


NOW = datetime(2026, 12, 13, 10, 0, 0)


@pytest.fixture
def db(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'execution-test.db'}"
    )

    Base.metadata.create_all(engine)

    sessions = sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
    )

    monkeypatch.setattr(wes, "SessionLocal", sessions)
    monkeypatch.setattr(wes, "utc_now", lambda: NOW)

    yield sessions

    engine.dispose()


def create_workout(
    db,
    status="planned",
    days_ago=1,
):
    with db() as session:
        workout = Workout(
            training_plan_id=1,
            scheduled_date=(
                NOW.date() - timedelta(days=days_ago)
            ),
            name="Rudern – Test",
            description="Testtraining",
            status=status,
            warmup="7m",
            repeat=5,
            work="3m,135-145w",
            recovery="2m,90-100w",
            cooldown="5m",
        )

        session.add(workout)
        session.commit()

        return workout.id


def get_execution(db, execution_id):
    with db() as session:
        return session.get(
            WorkoutExecutionIntent,
            execution_id,
        )


@pytest.mark.parametrize(
    "status",
    ["planned", "missed"],
)
def test_start_execution(db, status):
    workout_id = create_workout(db, status=status)

    result = wes.start_execution(workout_id)

    assert result["workout_id"] == workout_id
    assert result["status"] == "started"

    intent = get_execution(
        db, result["execution_id"]
    )

    assert intent.started_at == NOW
    assert intent.expires_at == (
        NOW + wes.EXECUTION_TIMEOUT
    )


@pytest.mark.parametrize(
    "status",
    ["completed", "skipped"],
)
def test_invalid_workout_status(db, status):
    workout_id = create_workout(db, status=status)

    with pytest.raises(
        ValueError,
        match="Workout cannot be started",
    ):
        wes.start_execution(workout_id)


def test_unknown_workout(db):
    with pytest.raises(
        ValueError,
        match="Workout not found",
    ):
        wes.start_execution(99999)


def test_duplicate_start_is_idempotent(db):
    workout_id = create_workout(db)

    first = wes.start_execution(workout_id)
    second = wes.start_execution(workout_id)

    assert (
        first["execution_id"]
        == second["execution_id"]
    )

    with db() as session:
        intents = session.scalars(
            select(WorkoutExecutionIntent)
        ).all()

        assert len(intents) == 1


def test_parallel_workout_is_rejected(db):
    first_id = create_workout(db)
    second_id = create_workout(db)

    wes.start_execution(first_id)

    with pytest.raises(
        ValueError,
        match="Another workout is already running",
    ):
        wes.start_execution(second_id)


def test_finish_execution(db, monkeypatch):
    workout_id = create_workout(db)

    result = wes.start_execution(workout_id)
    execution_id = result["execution_id"]

    finished_at = NOW + timedelta(minutes=40)

    monkeypatch.setattr(
        wes,
        "utc_now",
        lambda: finished_at,
    )

    result = wes.finish_execution(execution_id)

    assert result["status"] == "awaiting_activity"

    intent = get_execution(db, execution_id)

    assert intent.finished_at == finished_at
    assert intent.expires_at == (
        finished_at + wes.ACTIVITY_SYNC_TIMEOUT
    )


def test_duplicate_finish_is_idempotent(db):
    workout_id = create_workout(db)

    execution_id = wes.start_execution(
        workout_id
    )["execution_id"]

    first = wes.finish_execution(execution_id)
    second = wes.finish_execution(execution_id)

    assert first == second


def test_cancel_execution(db):
    workout_id = create_workout(db)

    execution_id = wes.start_execution(
        workout_id
    )["execution_id"]

    result = wes.cancel_execution(execution_id)

    assert result["status"] == "cancelled"

    intent = get_execution(db, execution_id)

    assert intent.status == "cancelled"


def test_duplicate_cancel_is_idempotent(db):
    workout_id = create_workout(db)

    execution_id = wes.start_execution(
        workout_id
    )["execution_id"]

    first = wes.cancel_execution(execution_id)
    second = wes.cancel_execution(execution_id)

    assert first == second


def test_cancelled_execution_cannot_be_finished(db):
    workout_id = create_workout(db)

    execution_id = wes.start_execution(
        workout_id
    )["execution_id"]

    wes.cancel_execution(execution_id)

    with pytest.raises(
        ValueError,
        match="Execution cannot be finished",
    ):
        wes.finish_execution(execution_id)


def test_expire_execution(db, monkeypatch):
    workout_id = create_workout(db)

    execution_id = wes.start_execution(
        workout_id
    )["execution_id"]

    monkeypatch.setattr(
        wes,
        "utc_now",
        lambda: NOW + timedelta(hours=7),
    )

    assert wes.expire_executions() == 1

    intent = get_execution(db, execution_id)

    assert intent.status == "expired"

    assert wes.expire_executions() == 0


def test_awaiting_activity_blocks_restart(db):
    workout_id = create_workout(db)

    execution_id = wes.start_execution(
        workout_id
    )["execution_id"]

    wes.finish_execution(execution_id)

    with pytest.raises(
        ValueError,
        match="Workout awaiting activity",
    ):
        wes.start_execution(workout_id)


def test_linked_workout_cannot_be_started(db):
    workout_id = create_workout(db)

    with db() as session:
        activity = Activity(
            endurain_activity_id=12345,
            start_time=NOW,
        )

        session.add(activity)
        session.flush()

        session.add(
            WorkoutActivityLink(
                workout_id=workout_id,
                activity_id=activity.id,
                status="confirmed",
                match_score=1.0,
            )
        )

        session.commit()

    with pytest.raises(
        ValueError,
        match="Workout already linked",
    ):
        wes.start_execution(workout_id)


def test_execution_preserves_original_workout(db):
    workout_id = create_workout(
        db,
        status="missed",
        days_ago=2,
    )

    execution_id = wes.start_execution(
        workout_id
    )["execution_id"]

    wes.finish_execution(execution_id)

    with db() as session:
        workout = session.get(Workout, workout_id)

        assert workout.scheduled_date == (
            NOW.date() - timedelta(days=2)
        )

        assert workout.status == "missed"

        intent = session.get(
            WorkoutExecutionIntent,
            execution_id,
        )

        assert intent.workout_id == workout_id
        assert intent.status == "awaiting_activity"
