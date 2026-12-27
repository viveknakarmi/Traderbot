"""Stage 0 additive schema: funding_observations table and candles.source provenance column.

Revision ID: e1a0b2c3d4f5
Revises: d4f8a1b2c3e5
Create Date: 2026-12-28 04:38:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e1a0b2c3d4f5"
down_revision: Union[str, Sequence[str], None] = "d4f8a1b2c3e5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "funding_observations",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("funding_rate", sa.Float(), nullable=False),
        sa.Column("premium", sa.Float(), nullable=True),
        sa.Column(
            "source",
            sa.String(length=40),
            nullable=False,
            server_default="hyperliquid:funding_backfill",
        ),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("symbol", "observed_at", name="uq_funding_obs_symbol_observed"),
    )
    op.create_index(
        "ix_funding_obs_symbol_time",
        "funding_observations",
        ["symbol", "observed_at"],
        unique=False,
    )
    op.add_column(
        "candles",
        sa.Column(
            "source",
            sa.String(length=40),
            nullable=False,
            server_default="hyperliquid:live_sync",
        ),
    )


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM candles WHERE source = 'hyperliquid:candle_backfill'"))
    with op.batch_alter_table("candles") as batch_op:
        batch_op.drop_column("source")
    op.drop_index("ix_funding_obs_symbol_time", table_name="funding_observations")
    op.drop_table("funding_observations")
