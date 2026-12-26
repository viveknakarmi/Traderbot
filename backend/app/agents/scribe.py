from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.models.domain import (
    AccountState,
    AgentRunLog,
    AuditEvent,
    OrderRecord,
    PositionRecord,
    ReportRecord,
    RiskEvent,
    TradeProposal,
)


class ScribeAgent:
    """
    Agent 9: SCRIBE — Audit and Reporting Agent.
    Persistently records every system event and generates daily, weekly, and monthly reports.
    """

    def __init__(self, db: Session):
        self.db = db

    def record_event(
        self,
        *,
        event_type: str,
        actor: str,
        summary: str,
        severity: str = "INFO",
        proposal_uid: Optional[str] = None,
        symbol: Optional[str] = None,
        payload: Optional[dict[str, Any]] = None,
        commit: bool = True,
    ) -> AuditEvent:
        event = AuditEvent(
            event_type=event_type,
            actor=actor,
            severity=severity,
            proposal_uid=proposal_uid,
            symbol=symbol,
            summary=summary,
            payload_json=payload or {},
        )
        self.db.add(event)
        if commit:
            self.db.commit()
        return event

    def record_agent_run(
        self,
        *,
        agent_name: str,
        task_type: str,
        status: str,
        model_used: str,
        prompt_version: str,
        input_summary: str,
        output_json: dict[str, Any],
        latency_ms: float = 0.0,
        proposal_uid: Optional[str] = None,
        symbol: Optional[str] = None,
        confidence: Optional[float] = None,
        error_message: Optional[str] = None,
        commit: bool = True,
    ) -> AgentRunLog:
        log = AgentRunLog(
            agent_name=agent_name,
            task_type=task_type,
            model_used=model_used,
            prompt_version=prompt_version,
            status=status,
            proposal_uid=proposal_uid,
            symbol=symbol,
            confidence=confidence,
            input_summary=input_summary,
            output_json=output_json,
            latency_ms=latency_ms,
            error_message=error_message,
        )
        self.db.add(log)
        if commit:
            self.db.commit()
        return log

    def generate_report(self, report_type: str = "DAILY", generated_by: str = "SCRIBE") -> ReportRecord:
        rtype = report_type.upper()
        days = {"DAILY": 1, "WEEKLY": 7, "MONTHLY": 30}.get(rtype, 1)
        now = datetime.now(timezone.utc)
        period_start = now - timedelta(days=days)

        proposals = (
            self.db.execute(
                select(TradeProposal).where(TradeProposal.created_at >= period_start)
            )
            .scalars()
            .all()
        )
        orders = (
            self.db.execute(
                select(OrderRecord).where(OrderRecord.created_at >= period_start)
            )
            .scalars()
            .all()
        )
        closed_positions = (
            self.db.execute(
                select(PositionRecord).where(
                    PositionRecord.status == "CLOSED",
                    PositionRecord.closed_at >= period_start,
                )
            )
            .scalars()
            .all()
        )
        open_positions = (
            self.db.execute(select(PositionRecord).where(PositionRecord.status == "OPEN"))
            .scalars()
            .all()
        )
        risk_events = (
            self.db.execute(
                select(RiskEvent).where(RiskEvent.created_at >= period_start)
            )
            .scalars()
            .all()
        )
        latest_account = (
            self.db.execute(select(AccountState).order_by(desc(AccountState.recorded_at)).limit(1))
            .scalars()
            .first()
        )

        approved_count = sum(1 for p in proposals if p.state in ("COMPLETED", "EXECUTING", "FINAL_RISK_APPROVED"))
        rejected_count = sum(1 for p in proposals if p.state == "REJECTED")
        realised_pnl = sum(p.realised_pnl for p in closed_positions)
        fees_paid = sum(p.fees_paid for p in closed_positions) + sum(p.fees_paid for p in open_positions)
        wins = [p for p in closed_positions if p.realised_pnl > 0]
        win_rate = (len(wins) / len(closed_positions) * 100.0) if closed_positions else 0.0

        metrics = {
            "report_type": rtype,
            "period_days": days,
            "proposals_total": len(proposals),
            "proposals_approved": approved_count,
            "proposals_rejected": rejected_count,
            "orders_total": len(orders),
            "closed_trades": len(closed_positions),
            "open_positions": len(open_positions),
            "win_rate_pct": round(win_rate, 2),
            "period_realised_pnl_usd": round(realised_pnl, 4),
            "period_fees_usd": round(fees_paid, 4),
            "risk_events_count": len(risk_events),
            "current_equity": round(latest_account.equity, 2) if latest_account else None,
            "current_drawdown_pct": round(latest_account.drawdown_pct, 2) if latest_account else None,
        }

        summary_md = (
            f"# {rtype} Fund Audit Report\n"
            f"- **Period:** {period_start.isoformat()} to {now.isoformat()}\n"
            f"- **Account Equity:** ${metrics['current_equity'] if metrics['current_equity'] is not None else 'N/A'}\n"
            f"- **Drawdown:** {metrics['current_drawdown_pct'] if metrics['current_drawdown_pct'] is not None else 0.0}%\n"
            f"- **Proposals:** {len(proposals)} total ({approved_count} approved, {rejected_count} rejected)\n"
            f"- **Orders Executed:** {len(orders)}\n"
            f"- **Closed Trades:** {len(closed_positions)} (Win Rate: {win_rate:.1f}%)\n"
            f"- **Period Realised PnL:** ${realised_pnl:.2f} | **Fees:** ${fees_paid:.2f}\n"
            f"- **Risk Interventions:** {len(risk_events)}\n"
        )

        record = ReportRecord(
            report_type=rtype,
            period_start=period_start,
            period_end=now,
            generated_by=generated_by,
            summary_markdown=summary_md,
            metrics_json=metrics,
        )
        self.db.add(record)
        self.record_event(
            event_type="REPORT_GENERATED",
            actor=generated_by,
            summary=f"Generated {rtype} performance and audit report.",
            payload=metrics,
            commit=False,
        )
        self.db.commit()
        self.db.refresh(record)
        return record
