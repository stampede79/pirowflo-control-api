from datetime import date, datetime, timedelta

from database.engine import SessionLocal
from database.models import WeeklyReview, MonthlyReview

from weekly_review_generator import (
    build_weekly_review_input,
    _input_fingerprint as weekly_fingerprint,
)

from monthly_review_generator import (
    build_monthly_review_input,
    _input_fingerprint as monthly_fingerprint,
)


def finalize_weekly_review(review_id: int) -> None:
    with SessionLocal() as session:
        review = session.get(WeeklyReview, review_id)

        if review is None:
            raise ValueError("Weekly review not found")

        monday = date.fromisocalendar(
            review.year, review.iso_week, 1
        )

        if date.today() < monday + timedelta(days=7):
            raise ValueError("Week is not completed")

        current_context = build_weekly_review_input(
            review.year,
            review.iso_week,
        )

        current_fingerprint = weekly_fingerprint(
            current_context
        )

        if review.input_fingerprint != current_fingerprint:
            raise ValueError(
                "Weekly review is stale - cannot finalize"
            )

        review.is_finalized = True
        review.finalized_at = datetime.now()

        session.commit()


def finalize_monthly_review(review_id: int) -> None:
    with SessionLocal() as session:
        review = session.get(MonthlyReview, review_id)

        if review is None:
            raise ValueError("Monthly review not found")

        if review.month == 12:
            next_year, next_month = review.year + 1, 1
        else:
            next_year, next_month = review.year, review.month + 1

        if date.today() < date(next_year, next_month, 2):
            raise ValueError("Month is not ready for finalization")

        current_context = build_monthly_review_input(
            review.year,
            review.month,
        )

        current_fingerprint = monthly_fingerprint(
            current_context
        )

        if review.input_fingerprint != current_fingerprint:
            raise ValueError(
                "Monthly review is stale - cannot finalize"
            )

        review.is_finalized = True
        review.finalized_at = datetime.now()

        session.commit()