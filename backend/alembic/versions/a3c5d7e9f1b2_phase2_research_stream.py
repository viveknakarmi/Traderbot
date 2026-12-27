"""Phase 2 additive research_stream isolation columns (A/B streams).

Revision ID: a3c5d7e9f1b2
Revises: f2b3c4d5e6a7
Create Date: 2026-12-28 10:40:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a3c5d7e9f1b2"
down_revision: Union[str, Sequence[str], None] = "f2b3c4d5e6a7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLES = ("trade_proposals", "orders", "positions", "account_states")


def upgrade() -> None:
    for tbl in TABLES:
        op.add_column(
            tbl,
            sa.Column(
                "research_stream",
                sa.String(length=32),
                nullable=False,
                server_default="stream_a_rules",
            ),
        )
        op.create_index(f"ix_{tbl}_research_stream", tbl, ["research_stream"], unique=False)


def downgrade() -> None:
    for tbl in TABLES:
        op.drop_index(f"ix_{tbl}_research_stream", table_name=tbl)
        with op.batch_alter_table(tbl) as batch_op:
            batch_op.drop_column("research_stream")
