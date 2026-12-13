"""add review finalization

Revision ID: eb6e1c74b381
Revises: 57a90f75414d
Create Date: 2026-12-04 14:06:42.529326

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'eb6e1c74b381'
down_revision: Union[str, Sequence[str], None] = '57a90f75414d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade():
    for table in ("weekly_reviews", "monthly_reviews"):
        op.add_column(
            table,
            sa.Column(
                "is_finalized",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("0"),
            ),
        )

        op.add_column(
            table,
            sa.Column(
                "finalized_at",
                sa.DateTime(),
                nullable=True,
            ),
        )


def downgrade():
    for table in ("monthly_reviews", "weekly_reviews"):
        op.drop_column(table, "finalized_at")
        op.drop_column(table, "is_finalized")
