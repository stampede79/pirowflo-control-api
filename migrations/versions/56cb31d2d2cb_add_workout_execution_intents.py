"""add workout execution intents

Revision ID: 56cb31d2d2cb
Revises: eb6e1c74b381
Create Date: 2026-12-13 11:24:48.425560

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '56cb31d2d2cb'
down_revision: Union[str, Sequence[str], None] = 'eb6e1c74b381'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade():
    op.create_table(
        "workout_execution_intents",
        sa.Column(
            "id", sa.Integer(),
            primary_key=True,
        ),
        sa.Column(
            "workout_id", sa.Integer(),
            sa.ForeignKey("workouts.id"),
            nullable=False,
        ),
        sa.Column(
            "activity_id", sa.Integer(),
            sa.ForeignKey("activities.id"),
            nullable=True,
        ),
        sa.Column(
            "status", sa.String(30),
            nullable=False,
        ),
        sa.Column(
            "started_at", sa.DateTime(),
            nullable=False,
        ),
        sa.Column(
            "finished_at", sa.DateTime(),
            nullable=True,
        ),
        sa.Column(
            "expires_at", sa.DateTime(),
            nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime(),
            nullable=False,
        ),
        sa.Column(
            "updated_at", sa.DateTime(),
            nullable=False,
        ),
    )

    for column in (
        "workout_id",
        "activity_id",
        "status",
        "expires_at",
    ):
        op.create_index(
            f"ix_workout_execution_intents_{column}",
            "workout_execution_intents",
            [column],
        )


def downgrade():
    for column in (
        "expires_at",
        "status",
        "activity_id",
        "workout_id",
    ):
        op.drop_index(
            f"ix_workout_execution_intents_{column}",
            table_name="workout_execution_intents",
        )

    op.drop_table("workout_execution_intents")
