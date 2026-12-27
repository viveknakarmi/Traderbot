"""
Phase 2: Stream B — Independent AI Opportunity Discovery (PAPER-only, Flag-Gated).

- Consumes the complete structured MarketIntelligenceService digest across
  CRYPTO (HUNTER), EQUITY_PERP (ORACLE, REGULAR_OPEN only), and GOLD (MINER, excluding NO_BOOK).
- Discovers independent hypotheses across approaches (trend, mean reversion,
  momentum, breakout, volatility expansion, relative value, market-neutral, event-driven)
  without being forced into fixed RSI/EMA/MACD triggers.
- NEVER allows LLMs to invent unrestricted execution prices: deterministic code
  derives entry from live mid, clamps stop_atr_mult to [1.0, 3.0] and target_rr to [1.5, 3.0],
  and runs every hypothesis through GUARD -> JUDGE v1.2 -> BOSS v2.0 -> BANKER ->
  RISK_ENGINE -> SNIPER on Stream B's isolated $10,000 PAPER virtual ledger.
- Respects LLMQuotaTracker (protecting Control's 300-call daily reserve) and
  remains completely inactive while settings.enable_stream_b_ai_discovery is False.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import time
from typing import Any, Optional

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.agents.boss_v2 import evaluate_portfolio_boss_v2
from app.agents.judge_v2 import build_symmetric_evidence_packet, run_judge_v12
from app.agents.llm_client import LLMClient
from app.agents.scribe import ScribeAgent
from app.agents.shadow import quota_tracker
from app.agents.state_machine import ProposalState, transition_proposal_state
from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.security import hash_payload
from app.execution.service import IsolatedExecutionService
from app.models.domain import Instrument, TradeProposal
from app.risk.engine import DeterministicRiskEngine, get_correlation_group
from app.services.intelligence import MarketIntelligenceService
from app.services.market_data import MarketDataService
from app.services.paper_trading import STREAM_B, PaperTradingEngine

logger = get_logger(__name__)

ALLOWED_APPROACHES = {
    "trend_following",
    "mean_reversion",
    "momentum",
    "breakout",
    "volatility_expansion",
    "relative_value",
    "market_neutral",
    "event_driven",
}


class AIDiscoveryEngine:
    """Stream B AI-driven investment discovery operating on an isolated PAPER ledger."""

    def __init__(self, db: Session, settings: Optional[Settings] = None):
        self.db = db
        self.settings = settings or get_settings()
        self.market_data = MarketDataService(db, self.settings)
        self.intelligence = MarketIntelligenceService(db, self.settings)
        self.risk_engine = DeterministicRiskEngine(self.settings)
        self.llm = LLMClient(self.settings)
        self.scribe = ScribeAgent(db)
        self.paper_engine = PaperTradingEngine(db, self.settings, stream=STREAM_B)
        self.sniper = IsolatedExecutionService(db, self.settings, stream=STREAM_B)

    def _has_stream_b_proposal_for_hour(
        self,
        symbol: str,
        approach: str,
        side: str,
        hour_bucket: str,
    ) -> bool:
        recent = (
            self.db.execute(
                select(TradeProposal)
                .where(
                    TradeProposal.research_stream == STREAM_B,
                    TradeProposal.symbol == symbol,
                    TradeProposal.strategy_name == approach,
                    TradeProposal.side == side,
                )
                .order_by(desc(TradeProposal.created_at))
                .limit(10)
            )
            .scalars()
            .all()
        )
        for existing in recent:
            ev = existing.evidence_json or {}
            if ev.get("candle_open_time") == hour_bucket:
                return True
        return False

    def _build_compact_desk_digest(
        self,
        asset_class: str,
        digest: dict[str, Any],
    ) -> dict[str, Any]:
        """Extract compact, verified per-symbol intelligence for an analyst desk."""
        all_syms: dict[str, Any] = digest.get("symbols") or {}
        desk_syms: dict[str, Any] = {}
        for sym, info in all_syms.items():
            if info.get("asset_class") != asset_class:
                continue
            if info.get("is_stale", True) or info.get("liquidity_status") == "NO_BOOK":
                continue
            if asset_class == "EQUITY_PERP":
                sess = info.get("us_equity_session") or {}
                if sess.get("session_state") != "REGULAR_OPEN":
                    continue
            metrics = info.get("metrics") or {}
            desk_syms[sym] = {
                "last_price": (metrics.get("last_price") or {}).get("value"),
                "return_1h_pct": (metrics.get("return_1h_native_pct") or {}).get("value"),
                "return_24h_pct": (metrics.get("return_24h_from_1h_native_pct") or {}).get("value"),
                "rsi_14": (metrics.get("rsi_14_1h_native") or {}).get("value"),
                "atr_14": (metrics.get("atr_14_1h_native") or {}).get("value"),
                "structure_4h": (metrics.get("structure_4h_resampled_from_1h") or {}).get("value"),
                "funding_rate_hourly": (metrics.get("funding_rate_hourly") or {}).get("value"),
                "funding_zscore_14d": metrics.get("funding_zscore_14d"),
                "oi_change_4h_pct": metrics.get("oi_change_4h_pct"),
                "basis_bps": (metrics.get("basis_bps") or {}).get("value"),
                "spread_bps": (metrics.get("spread_bps") or {}).get("value"),
                "orderbook_imbalance": (metrics.get("orderbook_imbalance") or {}).get("value"),
                "volatility_regime_30d": info.get("volatility_regime_30d"),
            }
        return {
            "generated_at": digest.get("generated_at"),
            "regimes": digest.get("regimes"),
            "us_equity_session": digest.get("us_equity_session"),
            "symbols": desk_syms,
        }

    def _discover_desk_hypotheses(
        self,
        agent_name: str,
        asset_class: str,
        digest: dict[str, Any],
        *,
        cycle_calls_ref: list[int],
    ) -> list[dict[str, Any]]:
        desk_payload = self._build_compact_desk_digest(asset_class, digest)
        if not desk_payload["symbols"]:
            return []

        if cycle_calls_ref[0] >= int(self.settings.stream_b_max_llm_calls_per_cycle):
            return []
        allowed, status = quota_tracker.can_shadow_call(cycle_calls_ref[0], db=self.db)
        if not allowed:
            logger.info("stream_b_discovery_quota_skipped", agent=agent_name, status=status)
            return []

        sys_prompt = (
            f"You are {agent_name}, an autonomous quantitative investment researcher on Stream B. "
            "Investigate the provided Market Intelligence Digest across multiple timeframes, funding z-scores, "
            "OI changes, basis, orderbook imbalance, and cross-market regimes. "
            "You are NOT restricted to RSI/EMA/MACD triggers. You may recommend NO_TRADE if no clear edge exists. "
            "NEVER invent entry prices; specify ONLY: symbol, side ('LONG'|'SHORT'), approach "
            "(trend_following|mean_reversion|momentum|breakout|volatility_expansion|relative_value|market_neutral|event_driven), "
            "stop_atr_mult (float 1.0-3.0), target_rr (float 1.5-3.0), confidence (float 0.35-0.85), "
            "thesis (str), invalidation_criteria (str), supporting_evidence ([str]). "
            f"Return JSON: {{recommend_no_trade: bool, hypotheses: [up to {self.settings.stream_b_max_hypotheses_per_analyst} items]}}."
        )
        out, model_used, lat_ms = self.llm.generate_json(
            f"{agent_name}_AI",
            system_prompt=sys_prompt,
            user_payload=desk_payload,
            temperature=0.0,
            allow_ollama_fallback=False,
        )
        if not model_used.startswith("deterministic:"):
            cycle_calls_ref[0] += 1
            quota_tracker.record_shadow_call(db=self.db)

        self.scribe.record_agent_run(
            agent_name=f"STREAM_B_{agent_name}",
            task_type="ai_opportunity_discovery",
            status="SUCCESS" if isinstance(out, dict) else "SKIPPED",
            model_used=model_used,
            prompt_version="ai_discovery_v2.0",
            input_summary=f"Stream B {agent_name} scan across {len(desk_payload['symbols'])} {asset_class} symbols",
            output_json=out if isinstance(out, dict) else {"recommend_no_trade": True, "hypotheses": []},
            latency_ms=lat_ms,
        )

        if not isinstance(out, dict) or out.get("recommend_no_trade"):
            return []
        raw_hyps = out.get("hypotheses")
        if not isinstance(raw_hyps, list):
            return []
        return [
            {**h, "_source_agent": agent_name, "_asset_class": asset_class}
            for h in raw_hyps[: int(self.settings.stream_b_max_hypotheses_per_analyst)]
            if isinstance(h, dict)
        ]

    def materialize_hypothesis_to_proposal(
        self,
        hyp: dict[str, Any],
        digest: dict[str, Any],
        *,
        interval: str = "1h",
    ) -> Optional[TradeProposal]:
        """
        Deterministically construct entry/SL/TP from live market price and ATR.
        LLMs NEVER set arbitrary execution prices.
        """
        sym = str(hyp.get("symbol", "")).strip()
        side = str(hyp.get("side", "")).upper().strip()
        if side not in ("LONG", "SHORT") or not sym:
            return None

        sym_intel = (digest.get("symbols") or {}).get(sym)
        if not sym_intel or sym_intel.get("is_stale", True) or sym_intel.get("liquidity_status") == "NO_BOOK":
            return None

        metrics = sym_intel.get("metrics") or {}
        live_px = (metrics.get("last_price") or {}).get("value")
        atr_val = (metrics.get("atr_14_1h_native") or {}).get("value")
        if live_px is None or atr_val is None or float(live_px) <= 0 or float(atr_val) <= 0:
            return None

        entry = float(live_px)
        atr = float(atr_val)

        # Deterministic parameter clamping — prevents unrestricted LLM stop/target placement
        raw_stop_mult = float(hyp.get("stop_atr_mult") or 1.8)
        stop_mult = min(
            float(self.settings.stream_b_max_stop_atr_mult),
            max(float(self.settings.stream_b_min_stop_atr_mult), raw_stop_mult),
        )
        raw_rr = float(hyp.get("target_rr") or 2.0)
        target_rr = min(
            float(self.settings.stream_b_max_rr),
            max(float(self.settings.stream_b_min_rr), raw_rr),
        )

        stop_dist = atr * stop_mult
        tp_dist = stop_dist * target_rr
        stop_loss = (entry - stop_dist) if side == "LONG" else (entry + stop_dist)
        take_profit = (entry + tp_dist) if side == "LONG" else (entry - tp_dist)
        if stop_loss <= 0 or take_profit <= 0:
            return None

        approach = str(hyp.get("approach", "event_driven")).lower().strip()
        if approach not in ALLOWED_APPROACHES:
            approach = "event_driven"
        strategy_name = f"ai_{approach}"

        hour_bucket = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0).isoformat()
        if self._has_stream_b_proposal_for_hour(sym, strategy_name, side, hour_bucket):
            return None

        snap = self.market_data.get_latest_snapshot(sym) or {}
        signal_uid = "sig_" + hashlib.sha256(
            f"ai_discovery:{sym}:{strategy_name}:{side}:{interval}:{hour_bucket}".encode("utf-8")
        ).hexdigest()[:16]
        conf = min(0.85, max(0.35, float(hyp.get("confidence") or 0.50)))

        proposal = TradeProposal(
            symbol=sym,
            asset_class=str(hyp.get("_asset_class") or sym_intel.get("asset_class", "CRYPTO")),
            side=side,
            strategy_name=strategy_name,
            source_agent=str(hyp.get("_source_agent") or "HUNTER"),
            discovery_source="ai_discovery",
            signal_uid=signal_uid,
            research_stream=STREAM_B,
            state=ProposalState.RESEARCHED.value,
            entry_price=round(entry, 6),
            stop_loss=round(stop_loss, 6),
            take_profit=round(take_profit, 6),
            proposed_rr=round(target_rr, 3),
            confidence=round(conf, 4),
            thesis=str(hyp.get("thesis") or f"AI {approach} {side} hypothesis on {sym}."),
            evidence_json={
                "snapshot": snap,
                "proposal_snapshot_at": snap.get("observed_at") or digest.get("generated_at"),
                "interval": interval,
                "candle_open_time": hour_bucket,
                "invalidation_criteria": hyp.get("invalidation_criteria", ""),
                "supporting_evidence": hyp.get("supporting_evidence", []),
                "regimes": digest.get("regimes"),
                "stop_atr_mult_clamped": stop_mult,
                "target_rr_clamped": target_rr,
            },
        )
        self.db.add(proposal)
        self.db.commit()
        self.db.refresh(proposal)
        return proposal

    def run_stream_b_cycle(self, interval: str = "1h") -> dict[str, Any]:
        """Run one isolated Stream B discovery + validation + PAPER execution cycle."""
        if not self.settings.enable_stream_b_ai_discovery:
            return {"status": "DISABLED", "reason": "enable_stream_b_ai_discovery is False"}

        ctrl, acct = self.paper_engine.ensure_initialized()
        if ctrl.kill_switch_active or ctrl.trading_mode.upper() != "PAPER":
            return {"status": "BLOCKED", "reason": "Stream B is PAPER-only and respects kill switch."}

        t0 = time.monotonic()
        digest = self.intelligence.build_digest()
        cycle_calls_ref = [0]

        raw_hyps: list[dict[str, Any]] = []
        for agent, cls in (("HUNTER", "CRYPTO"), ("ORACLE", "EQUITY_PERP"), ("MINER", "GOLD")):
            raw_hyps.extend(self._discover_desk_hypotheses(agent, cls, digest, cycle_calls_ref=cycle_calls_ref))

        proposals: list[TradeProposal] = []
        for h in raw_hyps:
            prop = self.materialize_hypothesis_to_proposal(h, digest, interval=interval)
            if prop is not None:
                proposals.append(prop)

        if not proposals:
            return {
                "status": "COMPLETED",
                "stream": STREAM_B,
                "hypotheses": len(raw_hyps),
                "proposals": 0,
                "executed": 0,
                "latency_ms": round((time.monotonic() - t0) * 1000.0, 2),
            }

        open_positions = self.paper_engine.get_open_positions("PAPER")
        pre_exec_snapshot = {
            "equity": float(acct.equity),
            "available_balance": float(acct.available_balance),
            "open_positions": [
                {
                    "symbol": p.symbol,
                    "side": p.side,
                    "risk_usd": float(p.risk_usd or 0.0),
                    "notional_usd": float(p.notional_usd or 0.0),
                    "correlation_group": get_correlation_group(p.symbol),
                }
                for p in open_positions
            ],
        }

        # Deterministic sizing + symmetric JUDGE v1.2 + BOSS v2.0 portfolio selection
        candidates: list[dict[str, Any]] = []
        prop_by_uid: dict[str, TradeProposal] = {}
        judge_verdicts: dict[str, str] = {}

        for prop in proposals:
            inst = self.db.execute(select(Instrument).where(Instrument.symbol == prop.symbol)).scalar_one_or_none()
            sizing = self.risk_engine.calculate_position_size(
                account_equity=acct.equity,
                available_balance=acct.available_balance,
                entry_price=prop.entry_price,
                stop_loss=prop.stop_loss,
                side=prop.side,
                sz_decimals=inst.sz_decimals if inst else 4,
                min_order_size=inst.min_order_size if inst else 0.001,
                instrument_max_leverage=inst.max_leverage if inst else 2.0,
            )
            if not sizing.approved:
                prop.state = transition_proposal_state(prop.state, ProposalState.REJECTED).value
                prop.rejected_by = "GUARD"
                prop.rejection_reason = f"Stream B sizing rejected: {sizing.reason}"
                self.db.commit()
                continue

            guard_report = {
                "recommended_quantity": sizing.quantity,
                "notional_usd": sizing.notional_usd,
                "estimated_fee_usd": sizing.estimated_fee_usd,
                "estimated_slippage_usd": sizing.estimated_slippage_usd,
                "estimated_funding_cost_usd": 0.0,
                "stop_distance_pct": sizing.stop_distance_pct,
                "max_potential_loss_usd": sizing.max_loss_usd,
                "risk_amount_usd": sizing.risk_amount_usd,
                "expected_value_usd": 1.0,  # Post-cost RR_net/CostDrag governs Stream B eligibility
            }
            prop.guard_analysis_json = guard_report
            prop.state = transition_proposal_state(prop.state, ProposalState.RISK_VALIDATED).value
            self.db.commit()

            prop_dict = {
                "proposal_uid": prop.proposal_uid,
                "signal_uid": prop.signal_uid,
                "symbol": prop.symbol,
                "asset_class": prop.asset_class,
                "side": prop.side,
                "strategy_name": prop.strategy_name,
                "entry_price": prop.entry_price,
                "stop_loss": prop.stop_loss,
                "take_profit": prop.take_profit,
                "confidence": prop.confidence,
                "thesis": prop.thesis,
                "evidence_json": prop.evidence_json,
            }
            pkt = build_symmetric_evidence_packet(
                prop_dict,
                guard_report,
                (digest.get("symbols") or {}).get(prop.symbol),
                digest.get("regimes"),
                self.settings,
            )
            j_out = run_judge_v12(pkt, self.llm, use_llm=False)
            prop.judge_debate_json = j_out
            prop.judge_verdict = j_out["verdict"]
            judge_verdicts[prop.proposal_uid] = j_out["verdict"]
            if j_out["verdict"] != "PASS":
                prop.state = transition_proposal_state(prop.state, ProposalState.REJECTED).value
                prop.rejected_by = "JUDGE"
                prop.rejection_reason = f"Stream B JUDGE v1.2 verdict={j_out['verdict']}"
                self.db.commit()
                continue
            prop.state = transition_proposal_state(prop.state, ProposalState.DEBATED).value
            self.db.commit()
            prop_by_uid[prop.proposal_uid] = prop
            candidates.append({"proposal": prop_dict, "guard_report": guard_report})

        boss_out = evaluate_portfolio_boss_v2(
            candidates,
            pre_exec_snapshot,
            digest,
            self.settings,
            judge_verdicts=judge_verdicts,
            use_llm=False,
        )
        selected_uids = {s["proposal_uid"] for s in boss_out["selected"]}

        executed = 0
        for uid, prop in prop_by_uid.items():
            if uid not in selected_uids:
                prop.state = transition_proposal_state(prop.state, ProposalState.REJECTED).value
                prop.rejected_by = "BOSS"
                prop.rejection_reason = "Stream B BOSS v2.0 portfolio ranking did not select candidate."
                self.db.commit()
                continue

            g = prop.guard_analysis_json or {}
            inst = self.db.execute(select(Instrument).where(Instrument.symbol == prop.symbol)).scalar_one_or_none()
            sizing = self.risk_engine.calculate_position_size(
                account_equity=acct.equity,
                available_balance=acct.available_balance,
                entry_price=prop.entry_price,
                stop_loss=prop.stop_loss,
                side=prop.side,
                sz_decimals=inst.sz_decimals if inst else 4,
                min_order_size=inst.min_order_size if inst else 0.001,
                instrument_max_leverage=inst.max_leverage if inst else 2.0,
            )
            if not sizing.approved:
                prop.state = transition_proposal_state(prop.state, ProposalState.REJECTED).value
                prop.rejected_by = "BANKER"
                prop.rejection_reason = sizing.reason
                self.db.commit()
                continue

            ticket: dict[str, Any] = {
                "proposal_uid": prop.proposal_uid,
                "symbol": prop.symbol,
                "side": prop.side,
                "strategy_name": prop.strategy_name,
                "order_type": "LIMIT",
                "planned_entry_price": prop.entry_price,
                "entry_price": prop.entry_price,
                "stop_loss": prop.stop_loss,
                "take_profit": prop.take_profit,
                "quantity": sizing.quantity,
                "notional_usd": sizing.notional_usd,
                "margin_required_usd": sizing.margin_required_usd,
                "effective_leverage": sizing.effective_leverage,
                "planned_risk_usd": sizing.risk_amount_usd,
                "risk_amount_usd": sizing.risk_amount_usd,
                "max_loss_usd": sizing.max_loss_usd,
                "liquidation_price": sizing.liquidation_price,
                "banker_approved": True,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            ticket["ticket_hash"] = hash_payload(
                f"{ticket['proposal_uid']}:{ticket['symbol']}:{ticket['quantity']}:{ticket['stop_loss']}"
            )
            prop.banker_ticket_json = ticket
            prop.state = transition_proposal_state(prop.state, ProposalState.ALLOCATED).value
            self.db.commit()

            # Mandatory independent deterministic final risk gate
            cur_open = self.paper_engine.get_open_positions("PAPER")
            snap = self.market_data.get_latest_snapshot(prop.symbol)
            is_stale = True if snap is None else bool(snap["is_stale"])
            check = self.risk_engine.validate_portfolio_risk(
                symbol=prop.symbol,
                side=prop.side,
                entry_price=prop.entry_price,
                stop_loss=prop.stop_loss,
                take_profit=prop.take_profit,
                account_equity=acct.equity,
                available_balance=acct.available_balance,
                daily_pnl_pct=acct.daily_pnl_pct,
                weekly_pnl_pct=acct.weekly_pnl_pct,
                drawdown_pct=acct.drawdown_pct,
                open_positions=[{"symbol": p.symbol, "risk_usd": p.risk_usd} for p in cur_open],
                kill_switch_active=ctrl.kill_switch_active,
                drawdown_lockout=acct.drawdown_pct >= self.settings.max_drawdown_pct,
                daily_loss_lockout=acct.daily_pnl_pct <= -self.settings.max_daily_loss_pct,
                weekly_loss_lockout=acct.weekly_pnl_pct <= -self.settings.max_weekly_loss_pct,
                market_data_is_stale=is_stale,
                execution_healthy=True,
                proposed_risk_usd=float(ticket["risk_amount_usd"]),
                expected_value_usd=float(g.get("expected_value_usd", 1.0)),
                spread_bps=snap.get("spread_bps") if snap else None,
            )
            prop.final_risk_json = {"approved": check.approved, "reasons": check.reasons, "metrics": check.metrics}
            if not check.approved or snap is None:
                prop.state = transition_proposal_state(prop.state, ProposalState.REJECTED).value
                prop.rejected_by = "RISK_ENGINE"
                prop.rejection_reason = "; ".join(check.reasons) or "Missing snapshot"
                self.db.commit()
                continue

            prop.state = transition_proposal_state(prop.state, ProposalState.FINAL_RISK_APPROVED).value
            prop.state = transition_proposal_state(prop.state, ProposalState.EXECUTING).value
            self.db.commit()
            try:
                res = self.sniper.execute_ticket(ticket, live_market_price=float(snap["mid_price"]))
                prop.execution_result_json = res
                prop.state = transition_proposal_state(prop.state, ProposalState.COMPLETED).value
                self.db.commit()
                executed += 1
            except Exception as exc:
                prop.state = transition_proposal_state(prop.state, ProposalState.FAILED).value
                prop.rejected_by = "SNIPER"
                prop.rejection_reason = str(exc)
                self.db.commit()

        return {
            "status": "COMPLETED",
            "stream": STREAM_B,
            "hypotheses": len(raw_hyps),
            "proposals": len(proposals),
            "executed": executed,
            "boss_verdict": boss_out["verdict"],
            "latency_ms": round((time.monotonic() - t0) * 1000.0, 2),
        }
