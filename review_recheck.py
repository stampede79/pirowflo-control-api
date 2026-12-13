import logging
from datetime import date, timedelta

from sqlalchemy import select

from database.engine import SessionLocal
from database.models import WeeklyReview, MonthlyReview
from monthly_review_generator import _week_keys_for_month, _month_range

from review_readiness import review_input_ready

from weekly_review_generator import (
    MODEL as WEEKLY_MODEL,
    PROMPT_VERSION as WEEKLY_PROMPT_VERSION,
)

from monthly_review_generator import (
    MODEL as MONTHLY_MODEL,
    PROMPT_VERSION as MONTHLY_PROMPT_VERSION,
)

from weekly_review_generator import (
    build_weekly_review_input,
    _input_fingerprint as weekly_fingerprint,
    generate_weekly_review,
)

from monthly_review_generator import (
    build_monthly_review_input,
    _input_fingerprint as monthly_fingerprint,
    generate_monthly_review,
)

from review_finalization import (
    finalize_weekly_review,
    finalize_monthly_review,
)

logger = logging.getLogger(__name__)

WEEKLY_LOOKBACK = 8
MONTHLY_LOOKBACK = 3
TRAINING_HISTORY_START = date(2026, 10, 1)


def recheck_finalized_reviews(
    dry_run: bool = False,
) -> dict:
    today = date.today()

    result = {
        "weekly_updated": 0,
        "monthly_updated": 0,
        "errors": [],
        "weekly_stale": [],
        "monthly_stale": [],
        "openai_calls": 0,
    }

    with SessionLocal() as session:
        weekly = session.scalars(
            select(WeeklyReview)
            .where(
                WeeklyReview.is_finalized.is_(True)
            )
            .order_by(
                WeeklyReview.year.desc(),
                WeeklyReview.iso_week.desc(),
                WeeklyReview.created_at.desc(),
            )
        ).all()

        monthly = session.scalars(
            select(MonthlyReview)
            .where(
                MonthlyReview.is_finalized.is_(True)
            )
            .order_by(
                MonthlyReview.year.desc(),
                MonthlyReview.month.desc(),
                MonthlyReview.created_at.desc(),
            )
        ).all()

    weekly_keys = list(dict.fromkeys(
        (review.year, review.iso_week)
        for review in weekly
    ))[:WEEKLY_LOOKBACK]

    monthly_keys = list(dict.fromkeys(
        (review.year, review.month)
        for review in monthly
    ))[:MONTHLY_LOOKBACK]

    weekly_latest = {
        (review.year, review.iso_week):
            review.input_fingerprint
        for review in reversed(weekly)
    }

    monthly_latest = {
        (review.year, review.month):
            review.input_fingerprint
        for review in reversed(monthly)
    }

    for year, week in weekly_keys:
        week_start = date.fromisocalendar(
            year, week, 1
        )

        if today < week_start + timedelta(days=7):
            continue

        try:
            current = weekly_fingerprint(
                build_weekly_review_input(year, week)
            )

            if weekly_latest[(year, week)] == current:
                continue

            result["weekly_stale"].append(
                f"{year}-W{week:02d}"
            )

            if dry_run:
                continue

            with SessionLocal() as session:
                existing_id = session.scalar(
                    select(WeeklyReview.id)
                    .where(
                        WeeklyReview.year == year,
                        WeeklyReview.iso_week == week,
                        WeeklyReview.model == WEEKLY_MODEL,
                        WeeklyReview.prompt_version == WEEKLY_PROMPT_VERSION,
                        WeeklyReview.input_fingerprint == current,
                    )
                    .order_by(WeeklyReview.created_at.desc())
                    .limit(1)
                )

            review = generate_weekly_review(year, week)
            finalize_weekly_review(review.id)

            result["weekly_updated"] += 1

            if existing_id is None:
                result["openai_calls"] += 1

        except Exception as exc:
            logger.exception(
                "Weekly recheck failed for %s-W%02d",
                year,
                week,
            )

            result["errors"].append(
                f"Weekly {year}-W{week:02d}: {exc}"
            )

    for year, month in monthly_keys:
        finalize_date = (
            date(year + 1, 1, 2)
            if month == 12
            else date(year, month + 1, 2)
        )

        if today < finalize_date:
            continue

        try:
            current = monthly_fingerprint(
                build_monthly_review_input(year, month)
            )

            if monthly_latest[(year, month)] == current:
                continue

            result["monthly_stale"].append(
                f"{year}-{month:02d}"
            )

            if dry_run:
                continue

            with SessionLocal() as session:
                existing_id = session.scalar(
                    select(MonthlyReview.id)
                    .where(
                        MonthlyReview.year == year,
                        MonthlyReview.month == month,
                        MonthlyReview.model == MONTHLY_MODEL,
                        MonthlyReview.prompt_version == MONTHLY_PROMPT_VERSION,
                        MonthlyReview.input_fingerprint == current,
                    )
                    .order_by(MonthlyReview.created_at.desc())
                    .limit(1)
                )

            review = generate_monthly_review(year, month)
            finalize_monthly_review(review.id)

            result["monthly_updated"] += 1

            if existing_id is None:
                result["openai_calls"] += 1

        except Exception as exc:
            logger.exception(
                "Monthly recheck failed for %s-%02d",
                year,
                month,
            )

            result["errors"].append(
                f"Monthly {year}-{month:02d}: {exc}"
            )

    return result

def recover_missing_reviews(
    dry_run: bool = False,
) -> dict:
    today = date.today()

    result = {
        "weekly_recovered": 0,
        "monthly_recovered": 0,
        "weekly_missing": [],
        "monthly_missing": [],
        "errors": [],
    }

    # Letzte acht abgeschlossene Kalenderwochen
    current_monday = today - timedelta(
        days=today.weekday()
    )

    for offset in range(1, WEEKLY_LOOKBACK + 1):
        monday = current_monday - timedelta(
            weeks=offset
        )
        if monday < TRAINING_HISTORY_START:
            continue

        iso = monday.isocalendar()
        year, week = iso.year, iso.week

        try:
            with SessionLocal() as session:
                existing = session.scalar(
                    select(WeeklyReview.id)
                    .where(
                        WeeklyReview.year == year,
                        WeeklyReview.iso_week == week,
                        WeeklyReview.is_finalized.is_(True),
                    )
                    .limit(1)
                )

            if existing is not None:
                continue

            context = build_weekly_review_input(
                year, week
            )

            ready, reason = review_input_ready(context)

            if not ready:
                continue

            result["weekly_missing"].append(
                f"{year}-W{week:02d}"
            )

            if dry_run:
                continue

            review = generate_weekly_review(
                year, week
            )
            finalize_weekly_review(review.id)

            result["weekly_recovered"] += 1

        except Exception as exc:
            logger.exception(
                "Weekly recovery failed for %s-W%02d",
                year, week,
            )
            result["errors"].append(
                f"Weekly {year}-W{week:02d}: {exc}"
            )

    # Letzte drei Monate mit erreichtem Finalisierungstermin
    year, month = today.year, today.month

    for offset in range(1, MONTHLY_LOOKBACK + 1):
        target_month = month - offset
        target_year = year

        while target_month <= 0:
            target_month += 12
            target_year -= 1

        finalize_date = (
            date(target_year + 1, 1, 2)
            if target_month == 12
            else date(target_year, target_month + 1, 2)
        )

        if today < finalize_date:
            continue
        if date(target_year, target_month, 1) < TRAINING_HISTORY_START:
            continue

        try:
            with SessionLocal() as session:
                existing = session.scalar(
                    select(MonthlyReview.id)
                    .where(
                        MonthlyReview.year == target_year,
                        MonthlyReview.month == target_month,
                        MonthlyReview.is_finalized.is_(True),
                    )
                    .limit(1)
                )

            if existing is not None:
                continue

                        # Relevante Wochen des Monats ermitteln
            start, end = _month_range(
                target_year,
                target_month,
            )

            required_weeks = _week_keys_for_month(
                start,
                end,
            )

            # Alle benötigten Wochen müssen einen
            # aktuellen finalisierten Review besitzen.
            weekly_reviews_current = True

            for week_year, iso_week in required_weeks:
                weekly_context = build_weekly_review_input(
                    week_year,
                    iso_week,
                )

                current_fingerprint = weekly_fingerprint(
                    weekly_context
                )

                with SessionLocal() as session:
                    matching_review = session.scalar(
                        select(WeeklyReview.id)
                        .where(
                            WeeklyReview.year == week_year,
                            WeeklyReview.iso_week == iso_week,
                            WeeklyReview.is_finalized.is_(True),
                            WeeklyReview.input_fingerprint
                            == current_fingerprint,
                            WeeklyReview.model == WEEKLY_MODEL,
                            WeeklyReview.prompt_version == WEEKLY_PROMPT_VERSION,
                        )
                        .limit(1)
                    )

                if matching_review is None:
                    logger.info(
                        "Monthly %s-%02d waiting for "
                        "weekly review %s-W%02d",
                        target_year,
                        target_month,
                        week_year,
                        iso_week,
                    )
                    weekly_reviews_current = False
                    break

            if not weekly_reviews_current:
                continue

            context = build_monthly_review_input(
                target_year, target_month
            )

            ready, reason = review_input_ready(context)

            if not ready:
                continue

            result["monthly_missing"].append(
                f"{target_year}-{target_month:02d}"
            )

            if dry_run:
                continue

            review = generate_monthly_review(
                target_year, target_month
            )
            finalize_monthly_review(review.id)

            result["monthly_recovered"] += 1

        except Exception as exc:
            logger.exception(
                "Monthly recovery failed for %s-%02d",
                target_year, target_month,
            )
            result["errors"].append(
                f"Monthly {target_year}-{target_month:02d}: {exc}"
            )

    return result