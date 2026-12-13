import hashlib
import json
import os
from datetime import date, timedelta

from openai import OpenAI
from pydantic import BaseModel
from sqlalchemy import select
from typing import Literal

from database.engine import SessionLocal
from database.models import (
    Activity,
    CoachRecommendation,
    WeeklyReview,
    Workout,
    WorkoutActivityLink,
    WorkoutAnalysis,
)
from endurain_client import EndurainClient
from recovery_context import (
    build_recovery_context,
)


MODEL = "gpt-6-luna"
PROMPT_VERSION = "2"

LOOKBACK_DAYS = 21
MAX_DAYS_AHEAD = 1


class PreWorkoutAdviceResult(BaseModel):
    assessment: Literal[
        "ready",
        "cautious",
        "reconsider",
    ]

    headline: str
    summary: str
    tips: list[str]
    recovery_note: str | None = None

def _next_planned_workout(
    *,
    today: date,
) -> Workout | None:
    with SessionLocal() as session:
        return session.scalar(
            select(Workout)
            .where(
                Workout.status == "planned",
                Workout.scheduled_date >= today,
            )
            .order_by(
                Workout.scheduled_date,
                Workout.id,
            )
            .limit(1)
        )

def _recent_analyses(
    *,
    before: date,
) -> list[dict]:
    start = before - timedelta(
        days=LOOKBACK_DAYS
    )

    with SessionLocal() as session:
        rows = session.execute(
            select(
                WorkoutAnalysis,
                Activity,
                Workout,
            )
            .join(
                Activity,
                WorkoutAnalysis.activity_id
                == Activity.id,
            )
            .outerjoin(
                Workout,
                WorkoutAnalysis.workout_id
                == Workout.id,
            )
            .where(
                Activity.start_time
                >= start,
                Activity.start_time
                < before + timedelta(days=1),
            )
            .order_by(
                Activity.start_time.desc(),
                WorkoutAnalysis.created_at.desc(),
            )
        ).all()

        result = []
        seen_activity_ids = set()

        for analysis, activity, workout in rows:
            if activity.id in seen_activity_ids:
                continue

            seen_activity_ids.add(
                activity.id
            )

            result.append(
                {
                    "date":
                        activity.start_time
                        .date().isoformat(),
                    "type": (
                        "planned"
                        if workout is not None
                        else "free"
                    ),
                    "workout_name": (
                        workout.name
                        if workout is not None
                        else None
                    ),
                    "load_assessment":
                        analysis.load_assessment,
                    "effort":
                        analysis.effort,
                    "progression":
                        analysis.progression,
                    "recovery_concern":
                        analysis.recovery_concern,
                    "summary":
                        analysis.summary,
                    "recommendation":
                        analysis.recommendation,
                }
            )

            if len(result) >= 6:
                break

        return result

def _latest_weekly_review() -> dict | None:
    with SessionLocal() as session:
        review = session.scalar(
            select(WeeklyReview)
            .where(
                WeeklyReview.input_fingerprint
                != ""
            )
            .order_by(
                WeeklyReview.year.desc(),
                WeeklyReview.iso_week.desc(),
                WeeklyReview.created_at.desc(),
            )
        )

        if review is None:
            return None

        details = json.loads(
            review.review_json
        )

        return {
            "week":
                f"{review.year}-W"
                f"{review.iso_week:02d}",
            "assessment":
                review.assessment,
            "trend":
                review.trend,
            "load_assessment":
                review.load_assessment,
            "recovery_assessment":
                review.recovery_assessment,
            "consistency":
                details.get("consistency"),
            "summary":
                review.summary,
            "recommendation":
                details.get(
                    "recommendation"
                ),
        }

def _current_recovery_context(
    *,
    today: date,
) -> dict | None:
    client = EndurainClient(
        server=os.environ["ENDURAIN_SERVER"],
        username=os.environ[
            "ENDURAIN_USERNAME"
        ],
        password=os.environ[
            "ENDURAIN_PASSWORD"
        ],
    )

    records = client.get_sleep_records()

    return build_recovery_context(
        records,
        today,
    )

def build_pre_workout_input(
    workout: Workout,
    *,
    today: date,
) -> dict:
    return {
        "generated_for_date":
            today.isoformat(),

        "workout": {
            "id":
                workout.id,
            "date":
                workout.scheduled_date
                .isoformat(),
            "name":
                workout.name,
            "description":
                workout.description,
            "warmup":
                workout.warmup,
            "repeat":
                workout.repeat,
            "work":
                workout.work,
            "recovery":
                workout.recovery,
            "cooldown":
                workout.cooldown,
        },

        "recent_analyses":
            _recent_analyses(
                before=today,
            ),

        "weekly_review":
            _latest_weekly_review(),

        "recovery_context":
            _current_recovery_context(
                today=today,
            ),
    }

def _fingerprint(
    data: dict,
) -> str:
    canonical = json.dumps(
        data,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )

    return hashlib.sha256(
        canonical.encode("utf-8")
    ).hexdigest()

def _existing_advice(
    *,
    workout_id: int,
    fingerprint: str,
) -> CoachRecommendation | None:
    with SessionLocal() as session:
        rows = session.scalars(
            select(CoachRecommendation)
            .where(
                CoachRecommendation.type
                == "pre_workout_advice",
                CoachRecommendation.workout_id
                == workout_id,
            )
            .order_by(
                CoachRecommendation.created_at.desc()
            )
        ).all()

        for row in rows:
            try:
                payload = json.loads(
                    row.payload_json
                )
            except json.JSONDecodeError:
                continue

            if (
                payload.get("input_fingerprint")
                == fingerprint
                and payload.get("model")
                == MODEL
                and payload.get("prompt_version")
                == PROMPT_VERSION
            ):
                return row

    return None

def generate_pre_workout_advice(
    workout_id: int,
    *,
    today: date | None = None,
) -> tuple[
    CoachRecommendation,
    bool,
]:
    if today is None:
        today = date.today()

    with SessionLocal() as session:
        workout = session.get(
            Workout,
            workout_id,
        )

        if workout is None:
            raise RuntimeError(
                f"Workout {workout_id} not found"
            )

        if workout.status != "planned":
            raise RuntimeError(
                "Pre-workout advice requires "
                "a planned workout"
            )

        if not _is_in_advice_window(
            workout.scheduled_date,
            today=today,
        ):
            raise RuntimeError(
                "Workout is outside the "
                "pre-workout advice window"
            )

        # Wichtig: Nach dem Session-Ende brauchen
        # wir nur die skalaren Workout-Felder.
        session.expunge(workout)

    input_data = build_pre_workout_input(
        workout,
        today=today,
    )

    fingerprint = _fingerprint(
        input_data
    )

    existing = _existing_advice(
        workout_id=workout.id,
        fingerprint=fingerprint,
    )

    if existing is not None:
        return existing, False

    client = OpenAI(
        api_key=os.environ[
            "OPENAI_API_KEY"
        ],
    )

    response = client.responses.parse(
        model=MODEL,
        input=[
            {
                "role": "system",
                "content": """
Du bist ein persönlicher Trainingscoach für
Indoor-Rudern.

Du gibst einen kurzen, konkreten Hinweis vor einem
bereits geplanten Training.

Das geplante Workout selbst ist verbindlicher
Ausgangspunkt. Verändere den Trainingsplan nicht.

Beziehe dich bei Hinweisen zur Durchführung auf den
Trainingstag und verwende Formulierungen wie
"bei der bevorstehenden Einheit" oder "beim Training".

Verwende "heute" für die Trainingseinheit nur, wenn
workout.date mit generated_for_date übereinstimmt.

Der recovery_context beschreibt den aktuellen Stand
am generated_for_date und kann bei einem Training an
einem späteren Tag bis dahin noch anders sein.

Nutze:
- die konkrete Trainingsvorgabe,
- Analysen der letzten Trainingseinheiten,
- freie Trainings,
- den aktuellen Weekly Review,
- den aktuellen Recovery-Kontext.

Gewichte wiederkehrende Muster stärker als einzelne
Beobachtungen.

Ein einzelner HRV-Status, ein einzelner schlechter
Schlafwert oder ein einzelnes auffälliges Training
rechtfertigt allein keine Warnung oder Änderung.

Recovery-Werte beziehen sich auf den Stand am Tag
der Beratung. Bei einem zukünftigen Workout sind sie
keine Messung des späteren Trainingstags.

assessment:

ready:
Es gibt keinen relevanten Grund für besondere
Vorsicht über die normalen Trainingshinweise hinaus.

cautious:
Das Training kann grundsätzlich wie geplant
stattfinden, aber konkrete Beobachtungen sprechen
für einen kontrollierten Einstieg oder besondere
Aufmerksamkeit.

reconsider:
Mehrere zusammenpassende aktuelle Signale sprechen
dafür, Belastung und subjektives Befinden unmittelbar
vor dem Start noch einmal zu prüfen. Dies bedeutet
nicht automatisch, das Training abzusagen.

Bei einem lockeren Training darfst du nicht wegen
früherer härterer Einheiten automatisch eine höhere
Intensität empfehlen.

Wenn frühere Analysen empfehlen, am unteren Rand
eines Zielbereichs zu beginnen, darfst du diesen
Hinweis aufgreifen, wenn er für die aktuelle
Trainingsform relevant ist.

Herzfrequenz dient als Beobachtungskontext. Ändere
keine Wattvorgabe allein aufgrund eines einzelnen
HF-Wertes.

Formuliere maximal vier kurze, konkrete Tipps.

summary soll erklären, warum diese Hinweise für das
bevorstehende Training relevant sind.

recovery_note soll den aktuellen Recovery-Kontext
kurz und zurückhaltend einordnen.

Keine medizinischen Diagnosen.
""",
            },
            {
                "role": "user",
                "content": json.dumps(
                    input_data,
                    ensure_ascii=False,
                    indent=2,
                ),
            },
        ],
        text_format=PreWorkoutAdviceResult,
    )

    result = response.output_parsed

    if result is None:
        raise RuntimeError(
            "OpenAI returned no "
            "pre-workout advice"
        )

    payload = {
        "input_fingerprint":
            fingerprint,
        "model":
            MODEL,
        "prompt_version":
            PROMPT_VERSION,
        "generated_for_date":
            today.isoformat(),
        "workout_date":
            workout.scheduled_date
            .isoformat(),
        "assessment":
            result.assessment,
        "headline":
            result.headline,
        "summary":
            result.summary,
        "tips":
            result.tips[:4],
        "recovery_note":
            result.recovery_note,
    }

    with SessionLocal() as session:
        previous_rows = session.scalars(
            select(CoachRecommendation)
            .where(
                CoachRecommendation.type
                == "pre_workout_advice",
                CoachRecommendation.workout_id
                == workout.id,
                CoachRecommendation.status
                == "pending",
            )
        ).all()

        for previous in previous_rows:
            previous.status = "superseded"

        recommendation = (
            CoachRecommendation(
                type="pre_workout_advice",
                status="pending",
                action="advice",
                workout_id=workout.id,
                training_plan_id=
                    workout.training_plan_id,
                reason=result.headline,
                payload_json=json.dumps(
                    payload,
                    ensure_ascii=False,
                ),
            )
        )

        session.add(
            recommendation
        )
        session.commit()
        session.refresh(
            recommendation
        )

        return recommendation, True

def _is_in_advice_window(
    workout_date: date,
    *,
    today: date,
) -> bool:
    days_ahead = (
        workout_date - today
    ).days

    return (
        0 <= days_ahead <= MAX_DAYS_AHEAD
    )

def generate_next_pre_workout_advice(
    *,
    today: date | None = None,
) -> tuple[
    CoachRecommendation | None,
    bool,
]:
    if today is None:
        today = date.today()

    workout = _next_planned_workout(
        today=today
    )

    if workout is None:
        return None, False

    if not _is_in_advice_window(
        workout.scheduled_date,
        today=today,
    ):
        return None, False

    return generate_pre_workout_advice(
        workout.id,
        today=today,
    )