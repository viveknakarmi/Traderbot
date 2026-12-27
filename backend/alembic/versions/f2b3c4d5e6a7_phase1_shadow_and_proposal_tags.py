"""Phase 1 additive shadow schema and proposal provenance tags.

Revision ID: f2b3c4d5e6a7
Revises: e1a0b2c3d4f5
Create Date: 2026-12-28 04:48:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f2b3c4d5e6a7"
down_revision: Union[str, Sequence[str], None] = "e1a0b2c3d4f5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "shadow_decisions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("cycle_uid", sa.String(length=64), nullable=False),
        sa.Column("evaluated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("component", sa.String(length=32), nullable=False),
        sa.Column("proposal_uid", sa.String(length=64), nullable=True),
        sa.Column("signal_uid", sa.String(length=64), nullable=True),
        sa.Column("symbol", sa.String(length=32), nullable=True),
        sa.Column("strategy_name", sa.String(length=64), nullable=True),
        sa.Column("verdict", sa.String(length=32), nullable=False),
        sa.Column("rejection_code", sa.String(length=64), nullable=True),
        sa.Column("quota_status", sa.String(length=40), nullable=False, server_default="OK"),
        sa.Column("fallback_used", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("rr_net", sa.Float(), nullable=True),
        sa.Column("cost_drag", sa.Float(), nullable=True),
        sa.Column("breakeven_win_prob", sa.Float(), nullable=True),
        sa.Column("ranking_score", sa.Float(), nullable=True),
        sa.Column("payload_json", sa.JSON(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_shadow_decisions_cycle_uid", "shadow_decisions", ["cycle_uid"], unique=False)
    op.create_index("ix_shadow_decisions_evaluated_at", "shadow_decisions", ["evaluated_at"], unique=False)
    op.create_index("ix_shadow_decisions_proposal_uid", "shadow_decisions", ["proposal_uid"], unique=False)
    op.create_index("ix_shadow_decisions_signal_uid", "shadow_decisions", ["signal_uid"], unique=False)
    op.create_index("ix_shadow_decisions_symbol", "shadow_decisions", ["symbol"], unique=False)

    op.create_table(
        "counterfactual_outcomes",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("proposal_uid", sa.String(length=64), nullable=True),
        sa.Column("signal_uid", sa.String(length=64), nullable=True),
        sa.Column("source_gate", sa.String(length=32), nullable=False),
        sa.Column("rejection_code", sa.String(length=64), nullable=True),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("asset_class", sa.String(length=32), nullable=False),
        sa.Column("side", sa.String(length=8), nullable=False),
        sa.Column("strategy_name", sa.String(length=64), nullable=False),
        sa.Column("entry_price", sa.Float(), nullable=False),
        sa.Column("stop_loss", sa.Float(), nullable=False),
        sa.Column("take_profit", sa.Float(), nullable=False),
        sa.Column("horizon_hours", sa.Integer(), nullable=False),
        sa.Column("evaluated_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("evaluated_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="PENDING"),
        sa.Column("first_barrier_hit", sa.String(length=24), nullable=True),
        sa.Column("ambiguous_intrabar", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("hypothetical_r_net", sa.Float(), nullable=True),
        sa.Column("mfe_r", sa.Float(), nullable=True),
        sa.Column("mae_r", sa.Float(), nullable=True),
        sa.Column("details_json", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "proposal_uid",
            "source_gate",
            "horizon_hours",
            name="uq_counterfactual_prop_gate_horizon",
        ),
    )
    op.create_index("ix_counterfactual_outcomes_proposal_uid", "counterfactual_outcomes", ["proposal_uid"], unique=False)
    op.create_index("ix_counterfactual_outcomes_signal_uid", "counterfactual_outcomes", ["signal_uid"], unique=False)
    op.create_index("ix_counterfactual_outcomes_symbol", "counterfactual_outcomes", ["symbol"], unique=False)

    op.add_column(
        "trade_proposals",
        sa.Column(
            "discovery_source",
            sa.String(length=32),
            nullable=False,
            server_default="rule_based",
        ),
    )
    op.add_column(
        "trade_proposals",
        sa.Column("signal_uid", sa.String(length=64), nullable=True),
    )
    op.create_index("ix_trade_proposals_signal_uid", "trade_proposals", ["signal_uid"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_trade_proposals_signal_uid", table_name="trade_proposals")
    with op.batch_alter_table("trade_proposals") as batch_op:
        batch_op.drop_column("signal_uid")
        batch_op.drop_column("discovery_source")

    op.drop_index("ix_counterfactual_outcomes_symbol", table_name="counterfactual_outcomes")
    op.drop_index("ix_counterfactual_outcomes_signal_uid", table_name="counterfactual_outcomes")
    op.drop_index("ix_counterfactual_outcomes_proposal_uid", table_name="counterfactual_outcomes")
    op.drop_table("counterfactual_outcomes")

    op.drop_index("ix_shadow_decisions_symbol", table_name="shadow_decisions")
    op.drop_index("ix_shadow_decisions_signal_uid", table_name="shadow_decisions")
    op.drop_index("ix_shadow_decisions_proposal_uid", table_name="shadow_decisions")
    op.drop_index("ix_shadow_decisions_evaluated_at", table_name="shadow_decisions")
    op.drop_index("ix_shadow_decisions_cycle_uid", table_name="shadow_decisions")
    op.drop_table("shadow_decisions")
