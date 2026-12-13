from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import review_recheck as rr


def mock_session(weekly, monthly):
    session = MagicMock()
    session.scalars.side_effect = [
        SimpleNamespace(all=lambda: weekly),
        SimpleNamespace(all=lambda: monthly),
    ]

    manager = MagicMock()
    manager.__enter__.return_value = session

    return manager


def weekly_review(
    fingerprint="old",
    finalized=True,
):
    return SimpleNamespace(
        id=79,
        year=2026,
        iso_week=48,
        input_fingerprint=fingerprint,
        is_finalized=finalized,
    )


def test_unchanged_review_is_not_regenerated():
    review = weekly_review(fingerprint="current")

    with (
        patch.object(
            rr, "SessionLocal",
            return_value=mock_session([review], []),
        ),
        patch.object(
            rr, "build_weekly_review_input",
            return_value={},
        ),
        patch.object(
            rr, "weekly_fingerprint",
            return_value="current",
        ),
        patch.object(rr, "generate_weekly_review") as generate,
        patch.object(rr, "finalize_weekly_review") as finalize,
    ):
        result = rr.recheck_finalized_reviews(dry_run=True)

    assert result["weekly_stale"] == []
    assert result["weekly_updated"] == 0
    generate.assert_not_called()
    finalize.assert_not_called()


def test_stale_review_detected_in_dry_run():
    review = weekly_review(fingerprint="old")

    with (
        patch.object(
            rr, "SessionLocal",
            return_value=mock_session([review], []),
        ),
        patch.object(
            rr, "build_weekly_review_input",
            return_value={},
        ),
        patch.object(
            rr, "weekly_fingerprint",
            return_value="new",
        ),
        patch.object(rr, "generate_weekly_review") as generate,
        patch.object(rr, "finalize_weekly_review") as finalize,
    ):
        result = rr.recheck_finalized_reviews(dry_run=True)

    assert result["weekly_stale"] == ["2026-W48"]
    assert result["weekly_updated"] == 0
    generate.assert_not_called()
    finalize.assert_not_called()


def test_current_week_is_not_finalized():
    today = date.today()
    iso = today.isocalendar()

    review = SimpleNamespace(
        id=100,
        year=iso.year,
        iso_week=iso.week,
        input_fingerprint="old",
        is_finalized=True,
    )

    with (
        patch.object(
            rr, "SessionLocal",
            return_value=mock_session([review], []),
        ),
        patch.object(rr, "generate_weekly_review") as generate,
        patch.object(rr, "finalize_weekly_review") as finalize,
    ):
        result = rr.recheck_finalized_reviews(dry_run=False)

    assert result["weekly_updated"] == 0
    generate.assert_not_called()
    finalize.assert_not_called()

def test_stale_review_is_regenerated_and_finalized():
    review = weekly_review(fingerprint="old")
    new_review = SimpleNamespace(id=101)

    session = MagicMock()
    session.scalars.side_effect = [
        SimpleNamespace(all=lambda: [review]),
        SimpleNamespace(all=lambda: []),
    ]
    session.scalar.return_value = None

    manager = MagicMock()
    manager.__enter__.return_value = session

    with (
        patch.object(rr, "SessionLocal", return_value=manager),
        patch.object(
            rr, "build_weekly_review_input",
            return_value={},
        ),
        patch.object(
            rr, "weekly_fingerprint",
            return_value="new",
        ),
        patch.object(
            rr, "generate_weekly_review",
            return_value=new_review,
        ) as generate,
        patch.object(
            rr, "finalize_weekly_review",
        ) as finalize,
    ):
        result = rr.recheck_finalized_reviews()

    generate.assert_called_once_with(2026, 48)
    finalize.assert_called_once_with(101)

    assert result["weekly_updated"] == 1
    assert result["openai_calls"] == 1
    assert result["errors"] == []


def test_existing_review_reused_without_openai():
    review = weekly_review(fingerprint="old")
    cached_review = SimpleNamespace(id=102)

    session = MagicMock()
    session.scalars.side_effect = [
        SimpleNamespace(all=lambda: [review]),
        SimpleNamespace(all=lambda: []),
    ]
    session.scalar.return_value = 102

    manager = MagicMock()
    manager.__enter__.return_value = session

    with (
        patch.object(rr, "SessionLocal", return_value=manager),
        patch.object(
            rr, "build_weekly_review_input",
            return_value={},
        ),
        patch.object(
            rr, "weekly_fingerprint",
            return_value="new",
        ),
        patch.object(
            rr, "generate_weekly_review",
            return_value=cached_review,
        ) as generate,
        patch.object(
            rr, "finalize_weekly_review",
        ) as finalize,
    ):
        result = rr.recheck_finalized_reviews()

    generate.assert_called_once_with(2026, 48)
    finalize.assert_called_once_with(102)

    assert result["weekly_updated"] == 1
    assert result["openai_calls"] == 0
    assert result["errors"] == []


def test_finalization_failure_is_recorded():
    review = weekly_review(fingerprint="old")

    session = MagicMock()
    session.scalars.side_effect = [
        SimpleNamespace(all=lambda: [review]),
        SimpleNamespace(all=lambda: []),
    ]
    session.scalar.return_value = None

    manager = MagicMock()
    manager.__enter__.return_value = session

    with (
        patch.object(rr, "SessionLocal", return_value=manager),
        patch.object(
            rr, "build_weekly_review_input",
            return_value={},
        ),
        patch.object(
            rr, "weekly_fingerprint",
            return_value="new",
        ),
        patch.object(
            rr, "generate_weekly_review",
            return_value=SimpleNamespace(id=103),
        ),
        patch.object(
            rr, "finalize_weekly_review",
            side_effect=ValueError("Fingerprint changed"),
        ),
    ):
        result = rr.recheck_finalized_reviews()

    assert result["weekly_updated"] == 0
    assert len(result["errors"]) == 1
    assert "Fingerprint changed" in result["errors"][0]

def monthly_review(fingerprint="old", year=2026, month=11):
    return SimpleNamespace(
        id=7,
        year=year,
        month=month,
        input_fingerprint=fingerprint,
        is_finalized=True,
    )


def test_stale_monthly_review_is_regenerated():
    review = monthly_review()

    session = MagicMock()
    session.scalars.side_effect = [
        SimpleNamespace(all=lambda: []),
        SimpleNamespace(all=lambda: [review]),
    ]
    session.scalar.return_value = None

    manager = MagicMock()
    manager.__enter__.return_value = session

    with (
        patch.object(rr, "SessionLocal", return_value=manager),
        patch.object(
            rr, "build_monthly_review_input",
            return_value={},
        ),
        patch.object(
            rr, "monthly_fingerprint",
            return_value="new",
        ),
        patch.object(
            rr, "generate_monthly_review",
            return_value=SimpleNamespace(id=8),
        ) as generate,
        patch.object(
            rr, "finalize_monthly_review",
        ) as finalize,
    ):
        result = rr.recheck_finalized_reviews()

    generate.assert_called_once_with(2026, 11)
    finalize.assert_called_once_with(8)

    assert result["monthly_updated"] == 1
    assert result["openai_calls"] == 1
    assert result["errors"] == []


def test_december_not_finalized_before_january_second():
    review = monthly_review(
        year=2026,
        month=12,
    )

    with (
        patch.object(
            rr, "SessionLocal",
            return_value=mock_session([], [review]),
        ),
        patch.object(rr, "date") as mock_date,
        patch.object(rr, "generate_monthly_review") as generate,
        patch.object(rr, "finalize_monthly_review") as finalize,
    ):
        mock_date.today.return_value = date(2027, 1, 1)
        mock_date.side_effect = date

        result = rr.recheck_finalized_reviews()

    assert result["monthly_updated"] == 0
    generate.assert_not_called()
    finalize.assert_not_called()


def test_unchanged_monthly_review_is_not_regenerated():
    review = monthly_review(fingerprint="current")

    with (
        patch.object(
            rr, "SessionLocal",
            return_value=mock_session([], [review]),
        ),
        patch.object(
            rr, "build_monthly_review_input",
            return_value={},
        ),
        patch.object(
            rr, "monthly_fingerprint",
            return_value="current",
        ),
        patch.object(rr, "generate_monthly_review") as generate,
        patch.object(rr, "finalize_monthly_review") as finalize,
    ):
        result = rr.recheck_finalized_reviews()

    assert result["monthly_updated"] == 0
    assert result["openai_calls"] == 0
    generate.assert_not_called()
    finalize.assert_not_called()

def test_monthly_recovery_requires_current_weekly_reviews():
    from datetime import date
    from review_recheck import recover_missing_reviews

    with (
        patch.object(rr, "date") as mock_date,
        patch.object(rr, "SessionLocal") as mock_session,
        patch.object(
            rr, "build_monthly_review_input"
        ) as build_monthly,
        patch.object(
            rr, "generate_monthly_review"
        ) as generate_monthly,
    ):
        mock_date.today.return_value = date(2026, 12, 4)
        mock_date.side_effect = date

        session = MagicMock()
        session.scalar.return_value = None
        session.execute.return_value.all.return_value = []

        manager = MagicMock()
        manager.__enter__.return_value = session
        mock_session.return_value = manager

        result = recover_missing_reviews(dry_run=False)

    generate_monthly.assert_not_called()
    assert result["monthly_recovered"] == 0