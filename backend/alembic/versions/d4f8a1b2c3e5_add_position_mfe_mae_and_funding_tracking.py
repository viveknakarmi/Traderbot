"""Add MFE/MAE observability, planned-vs-actual fill tracking, and funding timestamp to positions.

Revision ID: d4f8a1b2c3e5
Revises: 9c900c89a144
Create Date: 2026-12-28 03:55:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d4f8a1b2c3e5"
down_revision: Union[str, Sequence[str], None] = "9c900c89a144"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("positions", sa.Column("planned_entry_price", sa.Float(), nullable=True))
    op.add_column("positions", sa.Column("planned_risk_usd", sa.Float(), nullable=True))
    op.add_column("positions", sa.Column("actual_stop_distance_pct", sa.Float(), nullable=True))
    op.add_column("positions", sa.Column("entry_slippage_bps", sa.Float(), nullable=False, server_default="0.0"))
    op.add_column("positions", sa.Column("mfe_usd", sa.Float(), nullable=False, server_default="0.0"))
    op.add_column("positions", sa.Column("mae_usd", sa.Float(), nullable=False, server_default="0.0"))
    op.add_column("positions", sa.Column("mfe_pct", sa.Float(), nullable=False, server_default="0.0"))
    op.add_column("positions", sa.Column("mae_pct", sa.Float(), nullable=False, server_default="0.0"))
    op.add_column("positions", sa.Column("mfe_r", sa.Float(), nullable=False, server_default="0.0"))
    op.add_column("positions", sa.Column("mae_r", sa.Float(), nullable=False, server_default="0.0"))
    op.add_column("positions", sa.Column("mfe_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("positions", sa.Column("mae_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("positions", sa.Column("last_funding_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("positions", "last_funding_at")
    op.drop_column("positions", "mae_at")
    op.drop_column("positions", "mfe_at")
    op.drop_column("positions", "mae_r")
    op.drop_column("positions", "mfe_r")
    op.drop_column("positions", "mae_pct")
    op.drop_column("positions", "mfe_pct")
    op.drop_column("positions", "mae_usd")
    op.drop_column("positions", "mfe_usd")
    op.drop_column("positions", "entry_slippage_bps")
    op.drop_column("positions", "actual_stop_distance_pct")
    op.drop_column("positions", "planned_risk_usd")
    op.drop_column("positions", "planned_entry_price")
