"""
Phase 3: Evidence-Based Learning & A/B Attribution Analytics (Read-Only).

Compares Stream A (rule-based) vs. Stream B (AI discovery) on isolated PAPER ledgers,
computes risk-adjusted metrics (net return, profit factor, expectancy, drawdown,
Sharpe, Sortino, MFE/MAE, fees/funding), attribution by agent/strategy/instrument,
AI confidence calibration (with explicit INSUFFICIENT_SAMPLE guards), statistical
power (raw N vs overlap-adjusted N_eff), and benchmarks (No-Trade & BTC buy-and-hold).

NEVER mutates strategy parameters or trading configuration.
"""

from __future__ import annotations

from datetime import datetime, timezone
import math
from typing import Any, Optional

import numpy as np
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.agents.shadow import compute_evaluation_power_summary
from app.core.config import Settings, get_settings
from app.models.domain import AccountState, Candle, PositionRecord, TradeProposal
from app.services.paper_trading import STREAM_A, STREAM_B


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        f = float(v)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def _compute_stream_metrics(
    db: Session,
    stream: str,
    initial_equity: float,
) -> dict[str, Any]:
    closed = list(
        db.execute(
            select(PositionRecord)
            .where(
                PositionRecord.mode == "PAPER",
                PositionRecord.research_stream == stream,
                PositionRecord.status == "CLOSED",
            )
            .order_by(PositionRecord.closed_at.asc())
        )
        .scalars()
        .all()
    )
    open_pos = list(
        db.execute(
            select(PositionRecord).where(
                PositionRecord.mode == "PAPER",
                PositionRecord.research_stream == stream,
                PositionRecord.status == "OPEN",
            )
        )
        .scalars()
        .all()
    )
    latest_acct = (
        db.execute(
            select(AccountState)
            .where(AccountState.mode == "PAPER", AccountState.research_stream == stream)
            .order_by(desc(AccountState.recorded_at))
            .limit(1)
        )
        .scalars()
        .first()
    )
    acct_history = list(
        db.execute(
            select(AccountState)
            .where(AccountState.mode == "PAPER", AccountState.research_stream == stream)
            .order_by(AccountState.recorded_at.asc())
            .limit(1000)
        )
        .scalars()
        .all()
    )

    equity = float(latest_acct.equity) if latest_acct else initial_equity
    net_return_pct = ((equity - initial_equity) / initial_equity * 100.0) if initial_equity > 0 else 0.0
    max_dd = max([float(a.drawdown_pct or 0.0) for a in acct_history], default=0.0)

    pnls = [float(p.realised_pnl or 0.0) for p in closed]
    r_mults: list[float] = []
    for p in closed:
        risk_denom = float(p.planned_risk_usd or p.risk_usd or 0.0)
        if risk_denom > 0:
            r_mults.append(float(p.realised_pnl or 0.0) / risk_denom)

    wins = [x for x in pnls if x > 0]
    losses = [x for x in pnls if x < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor: Optional[float] = (
        round(gross_profit / gross_loss, 3) if gross_loss > 0 else (None if not wins else 999.0)
    )
    win_rate_pct = round((len(wins) / len(pnls)) * 100.0, 2) if pnls else 0.0
    expectancy_usd = round(float(np.mean(pnls)), 4) if pnls else 0.0
    expectancy_r = round(float(np.mean(r_mults)), 4) if r_mults else None

    # Trade-level Sharpe & Sortino (per-trade R-multiple basis when >= 5 closed trades)
    sharpe: Optional[float] = None
    sortino: Optional[float] = None
    if len(r_mults) >= 5:
        arr = np.array(r_mults, dtype=float)
        std_all = float(np.std(arr, ddof=1))
        if std_all > 1e-9:
            sharpe = round(float(np.mean(arr)) / std_all, 3)
        downside = arr[arr < 0]
        if len(downside) >= 2:
            std_down = float(np.std(downside, ddof=1))
            if std_down > 1e-9:
                sortino = round(float(np.mean(arr)) / std_down, 3)

    total_fees = round(sum(float(p.fees_paid or 0.0) for p in closed + open_pos), 4)
    total_funding = round(sum(float(p.funding_paid or 0.0) for p in closed + open_pos), 4)
    avg_mfe_r = round(float(np.mean([float(p.mfe_r or 0.0) for p in closed])), 3) if closed else None
    avg_mae_r = round(float(np.mean([float(p.mae_r or 0.0) for p in closed])), 3) if closed else None

    proposals_total = int(
        len(
            db.execute(
                select(TradeProposal.id).where(TradeProposal.research_stream == stream)
            )
            .scalars()
            .all()
        )
    )

    return {
        "stream": stream,
        "initial_equity": initial_equity,
        "equity": round(equity, 2),
        "net_return_pct": round(net_return_pct, 3),
        "closed_trades": len(closed),
        "open_positions": len(open_pos),
        "proposals_total": proposals_total,
        "win_rate_pct": win_rate_pct,
        "profit_factor": profit_factor,
        "expectancy_usd": expectancy_usd,
        "expectancy_r": expectancy_r,
        "max_drawdown_pct": round(max_dd, 3),
        "sharpe_per_trade": sharpe,
        "sortino_per_trade": sortino,
        "total_fees_usd": total_fees,
        "total_funding_usd": total_funding,
        "avg_mfe_r": avg_mfe_r,
        "avg_mae_r": avg_mae_r,
        "power_summary": compute_evaluation_power_summary(r_mults),
    }


def _build_attribution(
    closed_positions: list[PositionRecord],
    proposal_map: dict[str, TradeProposal],
) -> dict[str, list[dict[str, Any]]]:
    def _agg(key_fn: Any) -> list[dict[str, Any]]:
        buckets: dict[str, list[PositionRecord]] = {}
        for p in closed_positions:
            k = str(key_fn(p) or "UNKNOWN")
            buckets.setdefault(k, []).append(p)
        out: list[dict[str, Any]] = []
        for k, rows in sorted(buckets.items(), key=lambda kv: sum(r.realised_pnl for r in kv[1]), reverse=True):
            pnls = [float(r.realised_pnl or 0.0) for r in rows]
            wins = sum(1 for x in pnls if x > 0)
            out.append(
                {
                    "key": k,
                    "trades": len(rows),
                    "win_rate_pct": round(wins / len(rows) * 100.0, 1),
                    "net_pnl_usd": round(sum(pnls), 4),
                    "avg_pnl_usd": round(sum(pnls) / len(rows), 4),
                }
            )
        return out

    return {
        "by_strategy": _agg(lambda p: p.strategy_name or "unknown"),
        "by_symbol": _agg(lambda p: p.symbol),
        "by_agent": _agg(
            lambda p: (
                proposal_map[p.proposal_uid].source_agent
                if (p.proposal_uid and p.proposal_uid in proposal_map)
                else "UNKNOWN"
            )
        ),
        "by_stream": _agg(lambda p: p.research_stream),
    }


def _build_confidence_calibration(
    closed_positions: list[PositionRecord],
    proposal_map: dict[str, TradeProposal],
) -> list[dict[str, Any]]:
    bands = [
        ("0.35-0.50", 0.0, 0.50),
        ("0.50-0.65", 0.50, 0.65),
        ("0.65-1.00", 0.65, 1.01),
    ]
    rows_out: list[dict[str, Any]] = []
    for label, lo, hi in bands:
        paired: list[tuple[float, int]] = []
        for p in closed_positions:
            if not p.proposal_uid or p.proposal_uid not in proposal_map:
                continue
            conf = _safe_float(proposal_map[p.proposal_uid].confidence, -1.0)
            if lo <= conf < hi:
                paired.append((conf, 1 if float(p.realised_pnl or 0.0) > 0 else 0))
        n = len(paired)
        if n == 0:
            rows_out.append(
                {
                    "bucket": label,
                    "sample_size": 0,
                    "mean_confidence": None,
                    "empirical_win_rate": None,
                    "brier_score": None,
                    "calibration_status": "INSUFFICIENT_SAMPLE",
                }
            )
            continue
        mean_conf = float(np.mean([c for c, _ in paired]))
        emp_wr = float(np.mean([y for _, y in paired]))
        brier = float(np.mean([(c - y) ** 2 for c, y in paired]))
        rows_out.append(
            {
                "bucket": label,
                "sample_size": n,
                "mean_confidence": round(mean_conf, 4),
                "empirical_win_rate": round(emp_wr, 4),
                "brier_score": round(brier, 4),
                "calibration_status": "CALIBRATED" if n >= 20 else "INSUFFICIENT_SAMPLE",
            }
        )
    return rows_out


def _compute_benchmarks(db: Session, stream_a_start: Optional[datetime]) -> dict[str, Any]:
    no_trade = {"name": "NO_TRADE_BASELINE", "return_pct": 0.0, "max_drawdown_pct": 0.0}

    btc_ret: Optional[float] = None
    btc_bars = 0
    if stream_a_start is not None:
        rows = list(
            db.execute(
                select(Candle.close)
                .where(Candle.symbol == "BTC", Candle.interval == "1h", Candle.open_time >= stream_a_start)
                .order_by(Candle.open_time.asc())
            )
            .scalars()
            .all()
        )
        btc_bars = len(rows)
        if len(rows) >= 2 and float(rows[0]) > 0:
            btc_ret = round(((float(rows[-1]) - float(rows[0])) / float(rows[0])) * 100.0, 3)

    return {
        "no_trade": no_trade,
        "btc_buy_and_hold": {
            "name": "BTC_BUY_AND_HOLD",
            "return_pct": btc_ret,
            "bars_observed": btc_bars,
            "status": "OK" if btc_ret is not None else "INSUFFICIENT_HISTORY",
        },
    }


class LearningAnalyticsService:
    """Read-only Phase 3 evaluation & attribution service."""

    def __init__(self, db: Session, settings: Optional[Settings] = None):
        self.db = db
        self.settings = settings or get_settings()

    def build_report(self) -> dict[str, Any]:
        stream_a = _compute_stream_metrics(self.db, STREAM_A, float(self.settings.paper_initial_equity))
        stream_b = _compute_stream_metrics(self.db, STREAM_B, float(self.settings.stream_b_initial_equity))

        all_closed = list(
            self.db.execute(
                select(PositionRecord)
                .where(PositionRecord.mode == "PAPER", PositionRecord.status == "CLOSED")
                .order_by(PositionRecord.closed_at.asc())
            )
            .scalars()
            .all()
        )
        prop_uids = [p.proposal_uid for p in all_closed if p.proposal_uid]
        prop_map: dict[str, TradeProposal] = {}
        if prop_uids:
            for pr in (
                self.db.execute(select(TradeProposal).where(TradeProposal.proposal_uid.in_(prop_uids)))
                .scalars()
                .all()
            ):
                prop_map[pr.proposal_uid] = pr

        first_acct = (
            self.db.execute(
                select(AccountState.recorded_at)
                .where(AccountState.mode == "PAPER", AccountState.research_stream == STREAM_A)
                .order_by(AccountState.recorded_at.asc())
                .limit(1)
            )
            .scalars()
            .first()
        )

        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "stream_b_enabled": bool(self.settings.enable_stream_b_ai_discovery),
            "streams": {
                STREAM_A: stream_a,
                STREAM_B: stream_b,
            },
            "benchmarks": _compute_benchmarks(self.db, first_acct),
            "attribution": _build_attribution(all_closed, prop_map),
            "confidence_calibration": _build_confidence_calibration(all_closed, prop_map),
            "governance_note": (
                "Read-only evidence analytics. AI agents cannot auto-rewrite production strategies; "
                "N=100 trades is a review checkpoint and ~465 independent trades are needed for 80% power on +0.15R."
            ),
        }
