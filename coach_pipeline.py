import os
from datetime import datetime, timedelta

from sqlalchemy import select

from database.engine import SessionLocal
from database.models import (
    Activity,
    WeeklyReview,
    Workout,
    WorkoutActivityLink,
    WorkoutAnalysis,
)
from sync_endurain_activities import sync_activities
from workout_activity_linker import link_open_workouts
from workout_analyzer import (
    MODEL,
    PROMPT_VERSION,
    analyze_endurain_activity,
)
from calendar_recommendation_sync import (
    sync_calendar_recommendations,
)
from weekly_review_generator import (
    generate_weekly_review,
)
from pre_workout_advisor import (
    generate_next_pre_workout_advice,
)
from review_recheck import recheck_finalized_reviews

from workout_execution_linker import (
    resolve_execution_intents,
)


SYNC_LOOKBACK_DAYS = 14


def _activities_needing_analysis() -> list[int]:
    with SessionLocal() as session:
        activities = session.scalars(
            select(Activity)
            .order_by(Activity.start_time)
        ).all()

        result = []

        for activity in activities:
            link = session.scalar(
                select(WorkoutActivityLink)
                .where(
                    WorkoutActivityLink.activity_id
                    == activity.id
                )
                .limit(1)
            )

            if link is not None:
                workout = session.get(
                    Workout,
                    link.workout_id,
                )

                if (
                    workout is None
                    or workout.status
                    != "completed"
                ):
                    continue

                existing = session.scalar(
                    select(WorkoutAnalysis)
                    .where(
                        WorkoutAnalysis.workout_id
                        == workout.id,
                        WorkoutAnalysis.activity_id
                        == activity.id,
                        WorkoutAnalysis.model
                        == MODEL,
                        WorkoutAnalysis.prompt_version
                        == PROMPT_VERSION,
                    )
                    .limit(1)
                )
            else:
                existing = session.scalar(
                    select(WorkoutAnalysis)
                    .where(
                        WorkoutAnalysis.workout_id
                        .is_(None),
                        WorkoutAnalysis.activity_id
                        == activity.id,
                        WorkoutAnalysis.model
                        == MODEL,
                        WorkoutAnalysis.prompt_version
                        == PROMPT_VERSION,
                    )
                    .limit(1)
                )

            if existing is None:
                result.append(
                    activity.endurain_activity_id
                )

        return result

def run_pipeline() -> dict:
    now = datetime.now()

    openai_calls = 0

    print()
    print("PiRowFlo Coach Pipeline")
    print("=" * 72)
    print(
        "Start:",
        now.isoformat(
            timespec="seconds"
        ),
    )

    print()
    print("1. Endurain synchronisieren")

    sync_result = sync_activities(
        start=now - timedelta(
            days=SYNC_LOOKBACK_DAYS
        ),
        end=now,
    )

    print(
        "   Neu:",
        sync_result["created"],
    )
    print(
        "   Aktualisiert:",
        sync_result["updated"],
    )

    if sync_result["created_activity_ids"]:
        print(
            "   Neue IDs:",
            ", ".join(
                str(value)
                for value
                in sync_result[
                    "created_activity_ids"
                ]
            ),
        )

    print()
    print("2a. Explizite Trainingsausführungen zuordnen")

    execution_result = resolve_execution_intents()

    for key in (
        "linked",
        "waiting",
        "ambiguous",
        "conflicts",
    ):
        print(
            f"   {key}:",
            len(execution_result[key]),
        )

    print(
        "   expired:",
        execution_result["expired"],
    )

    for item in execution_result["linked"]:
        print(
            "   + Workout #"
            f"{item['workout_id']}"
            " -> Endurain #"
            f"{item['endurain_activity_id']}"
        )

    print()
    print("2b. Reguläre Workouts zuordnen")

    link_result = link_open_workouts()

    print(
        "   Neue Links:",
        len(link_result["created"]),
    )
    print(
        "   Mehrdeutig:",
        len(link_result["ambiguous"]),
    )
    print(
        "   Ohne Match:",
        len(link_result["unmatched"]),
    )
    print(
        "   Neu als missed:",
        len(link_result["missed"]),
    )

    for item in link_result["missed"]:
        print(
            "   ! Workout #"
            f"{item['workout_id']}"
            " -> missed"
        )

    for item in link_result["created"]:
        print(
            "   + Workout #"
            f"{item['workout_id']}"
            " -> Endurain #"
            f"{item['endurain_activity_id']}"
        )

    print()
    print("3. Fehlende Analysen suchen")

    activity_ids = (
        _activities_needing_analysis()
    )

    print(
        "   Zu analysieren:",
        len(activity_ids),
    )

    analyses = []

    for activity_id in activity_ids:
        print(
            "   Analysiere Endurain #"
            f"{activity_id} ..."
        )

        openai_calls += 1

        analysis = (
            analyze_endurain_activity(
                activity_id
            )
        )

        analyses.append(
            {
                "endurain_activity_id":
                    activity_id,
                "analysis_id":
                    analysis.id,
            }
        )

        print(
            "     -> Analysis #"
            f"{analysis.id}"
        )

        print()

    print()
    print("4. Aktuellen Wochenreview prüfen")

    iso_calendar = now.date().isocalendar()

    with SessionLocal() as session:
        previous_weekly_id = session.scalar(
            select(WeeklyReview.id)
            .where(
                WeeklyReview.year
                == iso_calendar.year,
                WeeklyReview.iso_week
                == iso_calendar.week,
            )
            .order_by(
                WeeklyReview.created_at.desc()
            )
            .limit(1)
        )

    weekly_review = generate_weekly_review(
        iso_calendar.year,
        iso_calendar.week,
    )

    weekly_created = (
        previous_weekly_id
        != weekly_review.id
    )

    if weekly_created:
        openai_calls += 1

    print(
        "   Review #",
        weekly_review.id,
        sep="",
    )

    print(
        "   Woche:",
        f"{iso_calendar.year}-W"
        f"{iso_calendar.week:02d}",
    )

    print(
        "   Prompt-Version:",
        weekly_review.prompt_version,
    )

    print(
        "   Neu erzeugt:",
        "ja" if weekly_created else "nein",
    )

    print()
    print("4a. Abgeschlossene Reviews prüfen")

    review_recheck = recheck_finalized_reviews()

    print(
        "   Weekly aktualisiert:",
        review_recheck["weekly_updated"],
    )

    print(
        "   Monthly aktualisiert:",
        review_recheck["monthly_updated"],
    )

    if review_recheck["errors"]:
        print("   Recheck-Fehler:")

        for error in review_recheck["errors"]:
            print("   !", error)

    openai_calls += review_recheck["openai_calls"]

    print(
        "   OpenAI-Aufrufe durch Recheck:",
        review_recheck["openai_calls"],
    )

    print()
    print("5. Pre-Workout Coach")

    pre_workout_advice, advice_created = (
        generate_next_pre_workout_advice(
            today=now.date(),
        )
    )

    if pre_workout_advice is None:
        print(
            "   Kein Workout im "
            "Beratungsfenster."
        )
    else:
        print(
            "   Advice #",
            pre_workout_advice.id,
            sep="",
        )

        print(
            "   Workout #",
            pre_workout_advice.workout_id,
            sep="",
        )

        print(
            "   Hinweis:",
            pre_workout_advice.reason,
        )

        print(
            "   Neu erzeugt:",
            (
                "ja"
                if advice_created
                else "nein"
            ),
        )

        if advice_created:
            openai_calls += 1

    print("6. Kalenderkonflikte prüfen")

    calendar_start = now.date()

    calendar_end = (
        calendar_start
        + timedelta(days=45)
    )

    calendar_result = (
        sync_calendar_recommendations(
            start=calendar_start,
            end=calendar_end,
        )
    )

    print(
        "   Kollisionen:",
        calendar_result["collisions"],
    )
    print(
        "   Neue Rückfragen:",
        len(
            calendar_result["created"]
        ),
    )
    print(
        "   Bereits entschieden:",
        len(
            calendar_result[
                "already_decided"
            ]
        ),
    )
    print(
        "   Bereits offen:",
        len(
            calendar_result[
                "already_pending"
            ]
        ),
    )

    print()
    print("=" * 72)
    print("Pipeline erfolgreich.")
    print(
        "Neue Activities:",
        sync_result["created"],
    )
    print(
        "Neue Links:",
        len(link_result["created"]),
    )
    print(
        "Neue Analysen:",
        len(analyses),
    )
    print(
        "OpenAI calls:",
        openai_calls,
    )
    print(
        "Neue Kalender-Rückfragen:",
        len(calendar_result["created"]),
    )

    return {
        "sync": sync_result,
        "links": link_result,
        "executions": execution_result,
        "analyses": analyses,
        "calendar": calendar_result,
        "openai_calls": openai_calls,
        "pre_workout_advice": (
            {
                "id":
                    pre_workout_advice.id,
                "workout_id":
                    pre_workout_advice.workout_id,
                "created":
                    advice_created,
            }
            if pre_workout_advice is not None
            else None
        ),
    }


def main() -> int:
    try:
        run_pipeline()
        return 0

    except Exception as exc:
        print()
        print("=" * 72)
        print("Pipeline fehlgeschlagen.")
        print(
            f"{type(exc).__name__}: {exc}"
        )

        return 1


if __name__ == "__main__":
    raise SystemExit(main())