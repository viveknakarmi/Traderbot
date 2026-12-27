from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import time
from typing import Any, Optional
import uuid

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.agents.llm_client import LLMClient, PROMPT_VERSIONS
from app.agents.scribe import ScribeAgent
from app.agents.shadow import schedule_shadow_evaluation
from app.agents.state_machine import ProposalState, transition_proposal_state
from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.security import hash_payload
from app.execution.service import IsolatedExecutionService
from app.models.domain import Instrument, StrategyConfig, TradeProposal
from app.risk.engine import DeterministicRiskEngine, get_correlation_group
from app.services.market_data import MarketDataService
from app.services.paper_trading import STREAM_A, PaperTradingEngine
from app.strategies.engine import DEFAULT_STRATEGY_ENABLED, DEFAULT_STRATEGY_PARAMS, QuantitativeStrategyEngine

logger = get_logger(__name__)


class MultiAgentTradingPipeline:
    """
    Coordinates all 9 specialized agents in strict sequence:
      HUNTER / ORACLE / MINER -> GUARD -> JUDGE -> BANKER -> RISK ENGINE FINAL VALIDATION -> SNIPER -> SCRIBE -> BOSS MONITORING
    No stage can be skipped. Any rejection immediately terminates the proposal.
    """

    def __init__(self, db: Session, settings: Optional[Settings] = None, stream: str = STREAM_A):
        self.db = db
        self.settings = settings or get_settings()
        self.stream = stream
        self.market_data = MarketDataService(db, self.settings)
        self.strategy_engine = QuantitativeStrategyEngine()
        self.risk_engine = DeterministicRiskEngine(self.settings)
        self.llm = LLMClient(self.settings)
        self.scribe = ScribeAgent(db)
        self.paper_engine = PaperTradingEngine(db, self.settings, stream=stream)
        self.sniper = IsolatedExecutionService(db, self.settings, stream=stream)

    def _get_enabled_strategies(self) -> dict[str, dict[str, Any]]:
        rows = list(self.db.execute(select(StrategyConfig)).scalars().all())
        existing_names = {r.strategy_name for r in rows}
        added = False
        for name, params in DEFAULT_STRATEGY_PARAMS.items():
            if name not in existing_names:
                self.db.add(
                    StrategyConfig(
                        strategy_name=name,
                        enabled=DEFAULT_STRATEGY_ENABLED.get(name, False),
                        parameters_json=params,
                        updated_by="system",
                    )
                )
                added = True
        if added:
            self.db.commit()
            rows = list(self.db.execute(select(StrategyConfig)).scalars().all())
        return {
            r.strategy_name: (r.parameters_json or DEFAULT_STRATEGY_PARAMS.get(r.strategy_name, {}))
            for r in rows
            if r.enabled
        }

    def _has_proposal_for_candle(
        self,
        symbol: str,
        strategy_name: str,
        side: str,
        interval: str,
        candle_open_time: str,
    ) -> bool:
        """Prevent duplicate proposals and LLM calls for the exact same (symbol, strategy, side, candle)."""
        recent = (
            self.db.execute(
                select(TradeProposal)
                .where(
                    TradeProposal.research_stream == self.stream,
                    TradeProposal.symbol == symbol,
                    TradeProposal.strategy_name == strategy_name,
                    TradeProposal.side == side,
                )
                .order_by(desc(TradeProposal.created_at))
                .limit(20)
            )
            .scalars()
            .all()
        )
        for existing in recent:
            ev = existing.evidence_json or {}
            if ev.get("candle_open_time") == candle_open_time and ev.get("interval") == interval:
                return True
        return False

    # ------------------------------------------------------------------
    # AGENTS 2, 3, 4: HUNTER (Crypto), ORACLE (Equities), MINER (Gold)
    # ------------------------------------------------------------------
    def _run_analyst_agent(self, agent_name: str, asset_class: str, symbols: list[str], interval: str = "1h") -> list[TradeProposal]:
        proposals: list[TradeProposal] = []
        enabled_strategies = self._get_enabled_strategies()

        if not symbols:
            msg = (
                f"{agent_name} found NO tradable {asset_class} instruments in current Hyperliquid metadata. "
                "Reporting limitation transparently rather than substituting unrelated instruments."
            )
            self.scribe.record_agent_run(
                agent_name=agent_name,
                task_type=f"scan_{asset_class.lower()}",
                status="SKIPPED",
                model_used="deterministic:metadata_discovery",
                prompt_version=PROMPT_VERSIONS[agent_name],
                input_summary=f"Asset class {asset_class}",
                output_json={"available_symbols": [], "limitation": msg},
            )
            self.scribe.record_event(
                event_type="INSTRUMENT_UNAVAILABLE",
                actor=agent_name,
                severity="WARNING",
                summary=msg,
            )
            return proposals

        for sym in symbols:
            t0 = time.monotonic()
            snap = self.market_data.get_latest_snapshot(sym)
            candles = self.market_data.get_candles(sym, interval=interval, limit=150)

            if snap is None or not candles:
                self.scribe.record_agent_run(
                    agent_name=agent_name,
                    task_type="market_analysis",
                    status="SKIPPED",
                    model_used="deterministic:data_check",
                    prompt_version=PROMPT_VERSIONS[agent_name],
                    symbol=sym,
                    input_summary=f"Inspect {sym} ({interval})",
                    output_json={"reason": "Missing snapshot or historical candles"},
                )
                continue

            if snap["is_stale"]:
                self.scribe.record_agent_run(
                    agent_name=agent_name,
                    task_type="market_analysis",
                    status="REJECTED",
                    model_used="deterministic:staleness_guard",
                    prompt_version=PROMPT_VERSIONS[agent_name],
                    symbol=sym,
                    input_summary=f"Inspect {sym} ({interval})",
                    output_json={"is_stale": True, "age_seconds": snap["age_seconds"]},
                    error_message="Market data is stale; analysis halted.",
                )
                continue

            signals = self.strategy_engine.evaluate_all(
                symbol=sym,
                candles=candles,
                snapshot=snap,
                enabled_strategies=enabled_strategies,
            )

            if not signals:
                self.scribe.record_agent_run(
                    agent_name=agent_name,
                    task_type="market_analysis",
                    status="SUCCESS",
                    model_used="deterministic:quant_strategies",
                    prompt_version=PROMPT_VERSIONS[agent_name],
                    symbol=sym,
                    input_summary=f"Scanned {sym} across {len(enabled_strategies)} strategies",
                    output_json={"signals_found": 0, "mid_price": snap["mid_price"], "funding_rate": snap["funding_rate"]},
                    latency_ms=round((time.monotonic() - t0) * 1000.0, 2),
                )
                continue

            candle_open_time = str(candles[-1].get("open_time", ""))
            for sig in signals:
                # Deduplicate: never emit multiple proposals for the exact same candle bar
                if candle_open_time and self._has_proposal_for_candle(
                    sym, sig.strategy_name, sig.side, interval, candle_open_time
                ):
                    logger.debug(
                        "proposal_deduplicated_same_candle",
                        agent=agent_name,
                        symbol=sym,
                        strategy=sig.strategy_name,
                        side=sig.side,
                        candle_open_time=candle_open_time,
                    )
                    continue

                # Avoid burning an LLM call when stop distance already violates GUARD's hard 0.05% floor
                stop_dist_pct = (
                    (abs(sig.entry_price - sig.stop_loss) / sig.entry_price) * 100.0
                    if sig.entry_price > 0
                    else 0.0
                )
                if stop_dist_pct < 0.05:
                    llm_out, model_used, llm_ms = None, "deterministic:pre_guard_skip", 0.0
                else:
                    # Optional LLM commentary enrichment (never fabricates prices or overrides quant stop/TP)
                    llm_out, model_used, llm_ms = self.llm.generate_json(
                        agent_name,
                        system_prompt=(
                            f"You are {agent_name}, a quantitative market analyst. Review the indicator evidence "
                            "and return JSON with keys: qualitative_notes (string), key_risks (list of strings)."
                        ),
                        user_payload={"symbol": sym, "snapshot": snap, "signal": sig.__dict__},
                    )
                evidence = {
                    "snapshot": snap,
                    "proposal_snapshot_at": snap.get("observed_at"),
                    "indicators": sig.indicators,
                    "llm_notes": llm_out if isinstance(llm_out, dict) else None,
                    "data_is_stale": snap["is_stale"],
                    "interval": interval,
                    "candle_open_time": candle_open_time,
                }
                discovery_source = "rule_based"
                signal_uid = "sig_" + hashlib.sha256(
                    f"{discovery_source}:{sym}:{sig.strategy_name}:{sig.side}:{interval}:{candle_open_time}".encode("utf-8")
                ).hexdigest()[:16]
                proposal = TradeProposal(
                    symbol=sym,
                    asset_class=asset_class,
                    side=sig.side,
                    strategy_name=sig.strategy_name,
                    source_agent=agent_name,
                    discovery_source=discovery_source,
                    signal_uid=signal_uid,
                    research_stream=self.stream,
                    state=ProposalState.RESEARCHED.value,
                    entry_price=sig.entry_price,
                    stop_loss=sig.stop_loss,
                    take_profit=sig.take_profit,
                    proposed_rr=sig.proposed_rr,
                    confidence=sig.signal_strength,
                    thesis=sig.thesis,
                    evidence_json=evidence,
                )
                self.db.add(proposal)
                self.db.commit()
                self.db.refresh(proposal)
                proposals.append(proposal)

                self.scribe.record_agent_run(
                    agent_name=agent_name,
                    task_type="generate_proposal",
                    status="SUCCESS",
                    model_used=model_used,
                    prompt_version=PROMPT_VERSIONS[agent_name],
                    proposal_uid=proposal.proposal_uid,
                    symbol=sym,
                    confidence=sig.signal_strength,
                    input_summary=f"{sig.strategy_name} {sig.side} on {sym}",
                    output_json={"proposal_uid": proposal.proposal_uid, "rr": sig.proposed_rr, "thesis": sig.thesis},
                    latency_ms=round((time.monotonic() - t0) * 1000.0 + llm_ms, 2),
                )
        return proposals

    # ------------------------------------------------------------------
    # AGENT 5: GUARD — Quantitative Risk Validator
    # ------------------------------------------------------------------
    def _run_guard(self, proposal: TradeProposal) -> bool:
        t0 = time.monotonic()
        _, acct = self.paper_engine.ensure_initialized()
        open_positions = self.paper_engine.get_open_positions("PAPER")
        snap = proposal.evidence_json.get("snapshot") or {}

        if not snap or snap.get("is_stale", True):
            return self._reject_proposal(proposal, "GUARD", "Missing or stale market snapshot.")

        inst = self.db.execute(select(Instrument).where(Instrument.symbol == proposal.symbol)).scalar_one_or_none()
        sz_decimals = inst.sz_decimals if inst else 4
        min_order_size = inst.min_order_size if inst else 0.001
        inst_max_lev = inst.max_leverage if inst else 2.0

        sizing = self.risk_engine.calculate_position_size(
            account_equity=acct.equity,
            available_balance=acct.available_balance,
            entry_price=proposal.entry_price,
            stop_loss=proposal.stop_loss,
            side=proposal.side,
            sz_decimals=sz_decimals,
            min_order_size=min_order_size,
            instrument_max_leverage=inst_max_lev,
        )
        if not sizing.approved:
            return self._reject_proposal(proposal, "GUARD", f"Position sizing rejected: {sizing.reason}")

        reward_dist = abs(proposal.take_profit - proposal.entry_price)
        stop_dist = abs(proposal.entry_price - proposal.stop_loss)
        if stop_dist <= 0 or reward_dist <= 0:
            return self._reject_proposal(proposal, "GUARD", "Zero stop or target distance.")

        rr = reward_dist / stop_dist
        if rr < 1.5:
            return self._reject_proposal(proposal, "GUARD", f"Risk-reward ratio ({rr:.2f}) below minimum 1.50.")

        # Skeptical conservative win-rate prior — NEVER treat AI confidence as proven statistical probability
        # Haircut signal strength conservatively to [0.35, 0.52]
        conservative_win_prob = min(0.52, max(0.35, 0.35 + (proposal.confidence - 0.35) * 0.30))
        loss_prob = 1.0 - conservative_win_prob

        funding_rate = float(snap.get("funding_rate") or 0.0)
        # Estimate 24h funding drag if paying funding (3 x 8h periods)
        paying_funding = (proposal.side == "LONG" and funding_rate > 0) or (proposal.side == "SHORT" and funding_rate < 0)
        est_funding_cost = sizing.notional_usd * abs(funding_rate) * 3.0 if paying_funding else 0.0
        total_costs = sizing.estimated_fee_usd + sizing.estimated_slippage_usd + est_funding_cost

        gross_win = sizing.quantity * reward_dist
        gross_loss = sizing.quantity * stop_dist
        expected_value_usd = (conservative_win_prob * gross_win) - (loss_prob * gross_loss) - total_costs

        target_group = get_correlation_group(proposal.symbol)
        correlated_open = [
            p.symbol
            for p in open_positions
            if get_correlation_group(p.symbol) == target_group
        ]
        concentration_pct = (sizing.notional_usd / acct.equity * 100.0) if acct.equity > 0 else 100.0

        guard_report = {
            "conservative_win_prob": round(conservative_win_prob, 4),
            "note_on_probability": "Conservative haircut applied; AI signal score is NOT treated as proven probability.",
            "risk_reward_ratio": round(rr, 3),
            "stop_distance": sizing.stop_distance,
            "stop_distance_pct": sizing.stop_distance_pct,
            "recommended_quantity": sizing.quantity,
            "notional_usd": sizing.notional_usd,
            "estimated_fee_usd": sizing.estimated_fee_usd,
            "estimated_slippage_usd": sizing.estimated_slippage_usd,
            "estimated_funding_cost_usd": round(est_funding_cost, 4),
            "max_potential_loss_usd": round(sizing.max_loss_usd + est_funding_cost, 4),
            "expected_value_usd": round(expected_value_usd, 4),
            "portfolio_concentration_pct": round(concentration_pct, 2),
            "correlated_open_positions": correlated_open,
        }
        proposal.guard_analysis_json = guard_report

        if expected_value_usd <= 0:
            guard_report["rejected_stage"] = "INTRINSIC_RISK"
            proposal.guard_analysis_json = guard_report
            return self._reject_proposal(
                proposal,
                "GUARD",
                f"Negative/zero expected value after costs (${expected_value_usd:.4f}) under conservative win-rate prior ({conservative_win_prob:.2%}).",
            )

        # Deterministic portfolio-capacity pre-checks BEFORE expensive JUDGE LLM debate.
        # Note: _run_final_risk_validation still independently re-validates every trade right before SNIPER.
        precheck_reasons: list[str] = []
        if len(open_positions) >= self.settings.max_concurrent_positions:
            precheck_reasons.append(
                f"Maximum concurrent positions reached ({len(open_positions)}/{self.settings.max_concurrent_positions})."
            )
        if any(p.symbol.upper() == proposal.symbol.upper() for p in open_positions):
            precheck_reasons.append(f"Equivalent position already exists for {proposal.symbol}.")
        if len(correlated_open) >= self.settings.max_correlated_positions:
            precheck_reasons.append(
                f"Correlation limit reached for group '{target_group}' "
                f"({len(correlated_open)}/{self.settings.max_correlated_positions})."
            )
        existing_risk_usd = sum(float(p.risk_usd or 0.0) for p in open_positions)
        projected_open_risk_pct = (
            ((existing_risk_usd + sizing.risk_amount_usd) / acct.equity) * 100.0
            if acct.equity > 0
            else 100.0
        )
        if projected_open_risk_pct > self.settings.max_total_open_risk_pct + 1e-6:
            precheck_reasons.append(
                f"Total open risk ({projected_open_risk_pct:.3f}%) would exceed cap "
                f"({self.settings.max_total_open_risk_pct:.2f}%)."
            )
        if precheck_reasons:
            guard_report["rejected_stage"] = "PORTFOLIO_CAPACITY"
            proposal.guard_analysis_json = guard_report
            return self._reject_proposal(proposal, "GUARD", "; ".join(precheck_reasons))

        proposal.state = transition_proposal_state(proposal.state, ProposalState.RISK_VALIDATED).value
        self.db.commit()
        self.scribe.record_agent_run(
            agent_name="GUARD",
            task_type="quantitative_risk_validation",
            status="SUCCESS",
            model_used="deterministic:quant_ev_model",
            prompt_version=PROMPT_VERSIONS["GUARD"],
            proposal_uid=proposal.proposal_uid,
            symbol=proposal.symbol,
            confidence=conservative_win_prob,
            input_summary=f"Validate {proposal.symbol} {proposal.side} RR={rr:.2f}",
            output_json=guard_report,
            latency_ms=round((time.monotonic() - t0) * 1000.0, 2),
        )
        return True

    # ------------------------------------------------------------------
    # AGENT 6: JUDGE — Adversarial Bull vs Bear Debate + Adjudicator
    # ------------------------------------------------------------------
    def _run_judge(self, proposal: TradeProposal) -> bool:
        t0 = time.monotonic()
        guard = proposal.guard_analysis_json or {}
        snap = proposal.evidence_json.get("snapshot") or {}
        indicators = proposal.evidence_json.get("indicators") or {}

        # Provide explicit breakeven & risk-vs-notional context so LLM judges mathematically
        rr = float(guard.get("risk_reward_ratio", 2.0))
        breakeven_win_prob = round(1.0 / (1.0 + rr), 4) if rr > 0 else 0.5
        judge_context = {
            "strategy_name": proposal.strategy_name,
            "side": proposal.side,
            "thesis": proposal.thesis,
            "indicators": indicators,
            "guard": guard,
            "math_context": {
                "breakeven_win_prob_for_rr": breakeven_win_prob,
                "actual_account_risk_pct": self.settings.risk_per_trade_pct,
                "note": (
                    "portfolio_concentration_pct is position NOTIONAL/equity (capped <= 25% by hard risk rules), "
                    "NOT capital at risk. Actual max loss is hard-capped by stop-loss at ~0.25% of equity. "
                    "At 2:1 R:R, breakeven win rate is 33.3%, so a 40-45% conservative win_prob has positive EV. "
                    "For trend_following/momentum_breakout, entering near prior_high (LONG) or prior_low (SHORT) "
                    "is intentional breakout/breakdown behavior."
                ),
            },
        }

        # 1. Bull Analyst
        bull_llm, bull_model, _ = self.llm.generate_json(
            "JUDGE_BULL",
            system_prompt=(
                "You are the Bull Analyst in an adversarial trading debate. Evaluate the quantitative setup "
                "using the provided math_context (positive EV above breakeven win rate, hard 0.25% stop-loss cap). "
                "Return JSON: {argument: str, strengths: [str], score: float (0-1)}."
            ),
            user_payload=judge_context,
        )
        bull_case: dict[str, Any] = bull_llm if isinstance(bull_llm, dict) and "argument" in bull_llm else {
            "argument": (
                f"{proposal.strategy_name} produced a structured {proposal.side} setup on {proposal.symbol} "
                f"with R:R={guard.get('risk_reward_ratio', 0):.2f} and positive conservative EV=${guard.get('expected_value_usd', 0):.2f}."
            ),
            "strengths": [
                f"Positive post-cost EV (${guard.get('expected_value_usd', 0):.2f})",
                f"Defined ATR/structure stop-loss ({guard.get('stop_distance_pct', 0):.2f}%)",
            ],
            "score": round(min(0.85, proposal.confidence), 3),
        }

        # 2. Bear Analyst — identifies contradictions, liquidity/spread risks, stop-hunting, noise
        bear_risks: list[str] = []
        spread_bps = snap.get("spread_bps")
        if spread_bps is not None and spread_bps > 10.0:
            bear_risks.append(f"Wide bid-ask spread ({spread_bps:.1f} bps) increases slippage and stop-hunt risk.")
        funding = float(snap.get("funding_rate") or 0.0)
        if (proposal.side == "LONG" and funding > 0.0002) or (proposal.side == "SHORT" and funding < -0.0002):
            bear_risks.append(f"Crowded positioning: funding rate ({funding*100:.4f}%) opposes trade edge.")
        if guard.get("stop_distance_pct", 0) < 0.35:
            bear_risks.append(f"Tight stop distance ({guard.get('stop_distance_pct', 0):.2f}%) is prone to intraday noise/stop hunting.")
        if len(guard.get("correlated_open_positions", [])) > 0:
            bear_risks.append(f"Portfolio already holds correlated exposure: {guard.get('correlated_open_positions')}.")
        if proposal.confidence < 0.45:
            bear_risks.append(f"Weak signal strength ({proposal.confidence:.2f}) leaves little margin of safety.")

        bear_llm, bear_model, _ = self.llm.generate_json(
            "JUDGE_BEAR",
            system_prompt=(
                "You are the Bear Analyst. Focus on REAL structural flaws (contradictory indicators, wide spread, "
                "crowded funding opposing the trade, choppy/flat EMA with weak momentum, or tight <0.5% stops). "
                "Do NOT confuse position notional with capital at risk (max loss is hard-capped at 0.25% of equity) "
                "and do NOT reject a 2:1 R:R trade solely because conservative win_prob is 40-48% (breakeven is 33.3%). "
                "Return JSON: {argument: str, risks: [str], severity_score: float (0-1)}."
            ),
            user_payload={**judge_context, "detected_risks": bear_risks},
        )
        bear_case: dict[str, Any] = bear_llm if isinstance(bear_llm, dict) and "argument" in bear_llm else {
            "argument": (
                f"Adversarial review of {proposal.symbol} {proposal.side} identified {len(bear_risks)} structural risk factor(s)."
                if bear_risks
                else "No acute microstructure contradictions detected, though standard regime-shift and execution slippage risks remain."
            ),
            "risks": bear_risks or ["Standard market noise and unexpected macro/news shock risk."],
            "severity_score": round(min(0.95, 0.25 + 0.18 * len(bear_risks)), 3),
        }

        # 3. Separate Adjudicator — calibrated discipline (PASS clean positive-EV setups, KILL genuine flaws)
        adj_llm, adj_model, _ = self.llm.generate_json(
            "JUDGE_ADJUDICATOR",
            system_prompt=(
                "You are the independent Adjudicator. Review Bull and Bear arguments objectively. "
                "Remember: BANKER & RISK_ENGINE already cap actual max loss at 0.25% of equity and notional <= 25%; "
                "at 2:1 R:R, a 40-48% conservative win_prob is mathematically positive EV (breakeven is 33.3%). "
                "Output PASS when the setup is clean, indicators align with the strategy, EV is positive, and Bear "
                "raises only generic market risk. Output KILL when Bear identifies concrete contradictions, wide spreads, "
                "crowded opposing funding, choppy/exhausted structure, or weak evidence. Output INSUFFICIENT_DATA if data is missing. "
                "Return JSON: {verdict: 'PASS' | 'KILL' | 'INSUFFICIENT_DATA', rationale: str}."
            ),
            user_payload={"bull": bull_case, "bear": bear_case, "math_context": judge_context["math_context"], "guard": guard},
        )

        verdict = "KILL"
        rationale = "Defaulting to KILL due to insufficient conviction over bear risks."
        if isinstance(adj_llm, dict) and adj_llm.get("verdict") in ("PASS", "KILL", "INSUFFICIENT_DATA"):
            verdict = adj_llm["verdict"]
            rationale = str(adj_llm.get("rationale", rationale))
        else:
            # Deterministic adjudication: require bull score clearly exceeding bear severity & positive EV
            bull_s = float(bull_case.get("score", 0.0))
            bear_s = float(bear_case.get("severity_score", 1.0))
            if not indicators:
                verdict = "INSUFFICIENT_DATA"
                rationale = "Indicator payload missing; cannot adjudicate."
            elif bull_s >= 0.45 and (bull_s - bear_s) >= 0.05 and float(guard.get("expected_value_usd", 0)) > 0:
                verdict = "PASS"
                rationale = f"Bull evidence ({bull_s:.2f}) outweighs Bear risks ({bear_s:.2f}) with positive conservative EV."
            else:
                verdict = "KILL"
                rationale = f"Adjudicator killed proposal: Bear risk severity ({bear_s:.2f}) too high relative to Bull score ({bull_s:.2f})."

        debate_payload = {
            "bull": bull_case,
            "bear": bear_case,
            "adjudicator": {"verdict": verdict, "rationale": rationale},
            "models": {"bull": bull_model, "bear": bear_model, "adjudicator": adj_model},
            "judge_snapshot_at": snap.get("observed_at"),
            "judge_completed_at": datetime.now(timezone.utc).isoformat(),
        }
        proposal.judge_debate_json = debate_payload
        proposal.judge_verdict = verdict

        if verdict != "PASS":
            return self._reject_proposal(proposal, "JUDGE", f"Adversarial verdict={verdict}: {rationale}")

        proposal.state = transition_proposal_state(proposal.state, ProposalState.DEBATED).value
        self.db.commit()
        self.scribe.record_agent_run(
            agent_name="JUDGE",
            task_type="adversarial_debate",
            status="SUCCESS",
            model_used=adj_model,
            prompt_version=PROMPT_VERSIONS["JUDGE_ADJUDICATOR"],
            proposal_uid=proposal.proposal_uid,
            symbol=proposal.symbol,
            confidence=float(bull_case.get("score", 0.0)),
            input_summary=f"Debate {proposal.symbol} {proposal.side}",
            output_json=debate_payload,
            latency_ms=round((time.monotonic() - t0) * 1000.0, 2),
        )
        return True

    # ------------------------------------------------------------------
    # AGENT 7: BANKER — Portfolio and Position Manager
    # ------------------------------------------------------------------
    def _run_banker(self, proposal: TradeProposal) -> bool:
        t0 = time.monotonic()
        _, acct = self.paper_engine.ensure_initialized()
        inst = self.db.execute(select(Instrument).where(Instrument.symbol == proposal.symbol)).scalar_one_or_none()
        sz_decimals = inst.sz_decimals if inst else 4
        min_order_size = inst.min_order_size if inst else 0.001
        inst_max_lev = inst.max_leverage if inst else 2.0

        sizing = self.risk_engine.calculate_position_size(
            account_equity=acct.equity,
            available_balance=acct.available_balance,
            entry_price=proposal.entry_price,
            stop_loss=proposal.stop_loss,
            side=proposal.side,
            sz_decimals=sz_decimals,
            min_order_size=min_order_size,
            instrument_max_leverage=inst_max_lev,
        )
        if not sizing.approved:
            return self._reject_proposal(proposal, "BANKER", f"Capital allocation denied: {sizing.reason}")

        order_type = "MARKET" if proposal.strategy_name == "momentum_breakout" else "LIMIT"
        ticket = {
            "proposal_uid": proposal.proposal_uid,
            "symbol": proposal.symbol,
            "side": proposal.side,
            "strategy_name": proposal.strategy_name,
            "order_type": order_type,
            "planned_entry_price": proposal.entry_price,
            "entry_price": proposal.entry_price,
            "stop_loss": proposal.stop_loss,
            "take_profit": proposal.take_profit,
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
        ticket["ticket_hash"] = hash_payload(f"{ticket['proposal_uid']}:{ticket['symbol']}:{ticket['quantity']}:{ticket['stop_loss']}")
        proposal.banker_ticket_json = ticket
        proposal.state = transition_proposal_state(proposal.state, ProposalState.ALLOCATED).value
        self.db.commit()

        self.scribe.record_agent_run(
            agent_name="BANKER",
            task_type="portfolio_allocation",
            status="SUCCESS",
            model_used="deterministic:risk_based_sizing",
            prompt_version=PROMPT_VERSIONS["BANKER"],
            proposal_uid=proposal.proposal_uid,
            symbol=proposal.symbol,
            input_summary=f"Allocate capital for {proposal.symbol} {proposal.side}",
            output_json=ticket,
            latency_ms=round((time.monotonic() - t0) * 1000.0, 2),
        )
        return True

    # ------------------------------------------------------------------
    # STAGE 5: DETERMINISTIC RISK ENGINE FINAL VALIDATION
    # ------------------------------------------------------------------
    def _run_final_risk_validation(self, proposal: TradeProposal) -> bool:
        ctrl, acct = self.paper_engine.ensure_initialized()
        open_positions = self.paper_engine.get_open_positions("PAPER")
        snap = self.market_data.get_latest_snapshot(proposal.symbol)
        # Refresh live snapshot if JUDGE/pipeline latency aged the snapshot (>15s) or it is stale
        if snap is None or snap["is_stale"] or float(snap.get("age_seconds", 0.0)) > 15.0:
            snap = self.market_data.refresh_symbol_snapshot(proposal.symbol)

        is_stale = True if snap is None else bool(snap["is_stale"])
        exec_health = self.sniper.health_check()
        ticket = dict(proposal.banker_ticket_json or {})
        guard = proposal.guard_analysis_json or {}

        # Re-price & re-validate trade geometry against the refreshed live market price
        effective_entry = proposal.entry_price
        if snap is not None and not is_stale and float(snap.get("mid_price") or 0.0) > 0:
            live_mid = float(snap["mid_price"])
            drift_pct = abs(live_mid - proposal.entry_price) / proposal.entry_price * 100.0
            if drift_pct > self.settings.max_slippage_pct + 1e-6:
                return self._reject_proposal(
                    proposal,
                    "RISK_ENGINE",
                    f"Market drifted {drift_pct:.3f}% during pipeline latency (planned={proposal.entry_price}, "
                    f"live={live_mid}, max_slippage={self.settings.max_slippage_pct:.2f}%).",
                )

            side_u = proposal.side.upper()
            if (side_u == "LONG" and not (proposal.stop_loss < live_mid < proposal.take_profit)) or (
                side_u == "SHORT" and not (proposal.take_profit < live_mid < proposal.stop_loss)
            ):
                return self._reject_proposal(
                    proposal,
                    "RISK_ENGINE",
                    f"Refreshed live price ({live_mid}) invalidated original SL ({proposal.stop_loss}) / TP ({proposal.take_profit}).",
                )

            inst = self.db.execute(select(Instrument).where(Instrument.symbol == proposal.symbol)).scalar_one_or_none()
            refreshed_sizing = self.risk_engine.calculate_position_size(
                account_equity=acct.equity,
                available_balance=acct.available_balance,
                entry_price=live_mid,
                stop_loss=proposal.stop_loss,
                side=proposal.side,
                sz_decimals=inst.sz_decimals if inst else 4,
                min_order_size=inst.min_order_size if inst else 0.001,
                instrument_max_leverage=inst.max_leverage if inst else 2.0,
            )
            if not refreshed_sizing.approved:
                return self._reject_proposal(
                    proposal,
                    "RISK_ENGINE",
                    f"Refreshed sizing rejected at live price {live_mid}: {refreshed_sizing.reason}",
                )

            refreshed_rr = abs(proposal.take_profit - live_mid) / abs(live_mid - proposal.stop_loss)
            if refreshed_rr < 1.5:
                return self._reject_proposal(
                    proposal,
                    "RISK_ENGINE",
                    f"Refreshed R:R ({refreshed_rr:.2f}) at live price {live_mid} fell below minimum 1.50.",
                )

            effective_entry = live_mid
            ticket["planned_entry_price"] = ticket.get("planned_entry_price", proposal.entry_price)
            ticket["planned_risk_usd"] = ticket.get("planned_risk_usd", ticket.get("risk_amount_usd"))
            ticket["entry_price"] = live_mid
            ticket["quantity"] = refreshed_sizing.quantity
            ticket["notional_usd"] = refreshed_sizing.notional_usd
            ticket["margin_required_usd"] = refreshed_sizing.margin_required_usd
            ticket["effective_leverage"] = refreshed_sizing.effective_leverage
            ticket["risk_amount_usd"] = refreshed_sizing.risk_amount_usd
            ticket["max_loss_usd"] = refreshed_sizing.max_loss_usd
            ticket["liquidation_price"] = refreshed_sizing.liquidation_price
            ticket["refreshed_snapshot_at"] = snap.get("observed_at")
            ticket["ticket_hash"] = hash_payload(
                f"{ticket.get('proposal_uid')}:{ticket.get('symbol')}:{ticket['quantity']}:{ticket.get('stop_loss')}"
            )
            proposal.banker_ticket_json = ticket

        check = self.risk_engine.validate_portfolio_risk(
            symbol=proposal.symbol,
            side=proposal.side,
            entry_price=effective_entry,
            stop_loss=proposal.stop_loss,
            take_profit=proposal.take_profit,
            account_equity=acct.equity,
            available_balance=acct.available_balance,
            daily_pnl_pct=acct.daily_pnl_pct,
            weekly_pnl_pct=acct.weekly_pnl_pct,
            drawdown_pct=acct.drawdown_pct,
            open_positions=[{"symbol": p.symbol, "risk_usd": p.risk_usd} for p in open_positions],
            kill_switch_active=ctrl.kill_switch_active,
            drawdown_lockout=ctrl.drawdown_lockout,
            daily_loss_lockout=ctrl.daily_loss_lockout,
            weekly_loss_lockout=ctrl.weekly_loss_lockout,
            market_data_is_stale=is_stale,
            execution_healthy=exec_health["healthy"],
            proposed_risk_usd=float(ticket.get("risk_amount_usd", 0.0)),
            expected_value_usd=float(guard.get("expected_value_usd", -1.0)),
            spread_bps=snap.get("spread_bps") if snap else None,
        )
        proposal.final_risk_json = {
            "approved": check.approved,
            "reasons": check.reasons,
            "breach_type": check.breach_type,
            "metrics": check.metrics,
            "refreshed_snapshot_at": snap.get("observed_at") if snap else None,
            "refreshed_mid_price": snap.get("mid_price") if snap else None,
        }
        if not check.approved:
            return self._reject_proposal(proposal, "RISK_ENGINE", "; ".join(check.reasons))

        proposal.state = transition_proposal_state(proposal.state, ProposalState.FINAL_RISK_APPROVED).value
        self.db.commit()
        return True

    # ------------------------------------------------------------------
    # STAGE 6: SNIPER EXECUTION
    # ------------------------------------------------------------------
    def _run_sniper(self, proposal: TradeProposal) -> bool:
        t0 = time.monotonic()
        snap = self.market_data.get_latest_snapshot(proposal.symbol)
        if snap is None or snap["is_stale"]:
            return self._reject_proposal(proposal, "SNIPER", "Stale or missing price at execution time.")

        ticket = proposal.banker_ticket_json
        if not isinstance(ticket, dict):
            return self._reject_proposal(proposal, "SNIPER", "Missing BANKER trade ticket at execution time.")

        proposal.state = transition_proposal_state(proposal.state, ProposalState.EXECUTING).value
        self.db.commit()
        try:
            res = self.sniper.execute_ticket(ticket, live_market_price=snap["mid_price"])
            proposal.execution_result_json = res
            proposal.state = transition_proposal_state(proposal.state, ProposalState.COMPLETED).value
            self.db.commit()
            self.scribe.record_agent_run(
                agent_name="SNIPER",
                task_type="execute_ticket",
                status="SUCCESS",
                model_used="deterministic:execution_service",
                prompt_version=PROMPT_VERSIONS["SNIPER"],
                proposal_uid=proposal.proposal_uid,
                symbol=proposal.symbol,
                input_summary=f"Execute BANKER ticket {proposal.proposal_uid}",
                output_json=res,
                latency_ms=round((time.monotonic() - t0) * 1000.0, 2),
            )
            return True
        except Exception as exc:
            proposal.state = transition_proposal_state(proposal.state, ProposalState.FAILED).value
            proposal.rejection_reason = str(exc)
            proposal.rejected_by = "SNIPER"
            self.db.commit()
            self.scribe.record_agent_run(
                agent_name="SNIPER",
                task_type="execute_ticket",
                status="ERROR",
                model_used="deterministic:execution_service",
                prompt_version=PROMPT_VERSIONS["SNIPER"],
                proposal_uid=proposal.proposal_uid,
                symbol=proposal.symbol,
                input_summary=f"Execute BANKER ticket {proposal.proposal_uid}",
                output_json={},
                error_message=str(exc),
                latency_ms=round((time.monotonic() - t0) * 1000.0, 2),
            )
            return False

    def _reject_proposal(self, proposal: TradeProposal, actor: str, reason: str) -> bool:
        proposal.state = transition_proposal_state(proposal.state, ProposalState.REJECTED).value
        proposal.rejection_reason = reason
        proposal.rejected_by = actor
        self.db.commit()
        self.scribe.record_agent_run(
            agent_name=actor,
            task_type="reject_proposal",
            status="REJECTED",
            model_used="deterministic:risk_gate",
            prompt_version=PROMPT_VERSIONS.get(actor, "v1.0"),
            proposal_uid=proposal.proposal_uid,
            symbol=proposal.symbol,
            input_summary=f"Evaluate {proposal.symbol} {proposal.side}",
            output_json={"rejected": True, "reason": reason},
        )
        self.scribe.record_event(
            event_type="PROPOSAL_REJECTED",
            actor=actor,
            severity="WARNING",
            proposal_uid=proposal.proposal_uid,
            symbol=proposal.symbol,
            summary=f"{actor} rejected {proposal.symbol} {proposal.side}: {reason}",
        )
        return False

    def _resolve_opposing_signal_conflicts(self, proposals: list[TradeProposal]) -> list[TradeProposal]:
        """
        Deterministic conflict layer BEFORE GUARD/JUDGE:
        If different strategies emit opposing LONG and SHORT signals on the same instrument
        within the same cycle, mark all conflicting proposals as REJECTED with full audit trail
        instead of evaluating them independently or letting an LLM pick a winner.
        """
        by_symbol: dict[str, list[TradeProposal]] = {}
        for prop in proposals:
            by_symbol.setdefault(prop.symbol, []).append(prop)

        clear_proposals: list[TradeProposal] = []
        for sym, group in by_symbol.items():
            sides = {p.side.upper() for p in group}
            if len(sides) > 1:
                desc_parts = [f"{p.strategy_name}:{p.side}" for p in group]
                candle_times = sorted(
                    {str((p.evidence_json or {}).get("candle_open_time", "")) for p in group}
                )
                reason = (
                    f"Opposing same-cycle signals on {sym} ({', '.join(desc_parts)}); "
                    "rejected conservatively under deterministic conflict policy."
                )
                self.scribe.record_event(
                    event_type="SIGNAL_CONFLICT",
                    actor="CONFLICT_RESOLVER",
                    severity="WARNING",
                    symbol=sym,
                    summary=reason,
                    payload={
                        "symbol": sym,
                        "proposal_uids": [p.proposal_uid for p in group],
                        "strategies": desc_parts,
                        "candle_open_times": candle_times,
                    },
                )
                for p in group:
                    self._reject_proposal(p, "CONFLICT_RESOLVER", reason)
            else:
                clear_proposals.extend(group)
        return clear_proposals

    # ------------------------------------------------------------------
    # AGENT 1: BOSS — Fund Manager Coordinator
    # ------------------------------------------------------------------
    def run_cycle(self, interval: str = "1h") -> dict[str, Any]:
        """
        BOSS orchestrates one full pipeline pass across HUNTER, ORACLE, and MINER.
        BOSS never creates or executes trades directly.
        """
        t0 = time.monotonic()
        ctrl, acct = self.paper_engine.ensure_initialized()

        if ctrl.kill_switch_active or ctrl.drawdown_lockout or ctrl.daily_loss_lockout or ctrl.weekly_loss_lockout:
            reason = (
                "Kill switch active"
                if ctrl.kill_switch_active
                else "Risk lockout active (drawdown/daily/weekly limit)"
            )
            self.scribe.record_agent_run(
                agent_name="BOSS",
                task_type="pipeline_cycle",
                status="SKIPPED",
                model_used="deterministic:coordinator",
                prompt_version=PROMPT_VERSIONS["BOSS"],
                input_summary=f"Pipeline cycle ({interval})",
                output_json={"blocked": True, "reason": reason},
            )
            return {"status": "BLOCKED", "reason": reason, "proposals": []}

        # Discover instruments by class from local synced metadata
        crypto_syms = [i.symbol for i in self.market_data.get_instruments_by_class("CRYPTO")]
        equity_syms = [i.symbol for i in self.market_data.get_instruments_by_class("EQUITY_PERP")]
        gold_syms = [i.symbol for i in self.market_data.get_instruments_by_class("GOLD")]

        proposals: list[TradeProposal] = []
        proposals.extend(self._run_analyst_agent("HUNTER", "CRYPTO", crypto_syms, interval=interval))
        proposals.extend(self._run_analyst_agent("ORACLE", "EQUITY_PERP", equity_syms, interval=interval))
        proposals.extend(self._run_analyst_agent("MINER", "GOLD", gold_syms, interval=interval))

        results: list[dict[str, Any]] = []
        active_proposals = self._resolve_opposing_signal_conflicts(proposals)
        for prop in proposals:
            if prop.state == ProposalState.REJECTED.value:
                results.append(
                    {
                        "proposal_uid": prop.proposal_uid,
                        "symbol": prop.symbol,
                        "state": prop.state,
                        "rejected_by": prop.rejected_by,
                        "reason": prop.rejection_reason,
                    }
                )

        # Freeze pre-execution portfolio snapshot BEFORE any sequential control execution mutates slots
        cycle_uid = f"cyc_{uuid.uuid4().hex[:12]}"
        pre_open_positions = self.paper_engine.get_open_positions("PAPER")
        pre_exec_portfolio_snapshot = {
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
                for p in pre_open_positions
            ],
        }
        # Capture all non-conflicting proposals BEFORE slot-limit filtering for Shadow BOSS
        shadow_candidates_raw: list[dict[str, Any]] = []

        for prop in active_proposals:
            guard_ok = self._run_guard(prop)
            g_report = dict(prop.guard_analysis_json or {})
            shadow_candidates_raw.append(
                {
                    "proposal": {
                        "proposal_uid": prop.proposal_uid,
                        "signal_uid": prop.signal_uid,
                        "symbol": prop.symbol,
                        "asset_class": prop.asset_class,
                        "side": prop.side,
                        "strategy_name": prop.strategy_name,
                        "entry_price": float(prop.entry_price),
                        "stop_loss": float(prop.stop_loss),
                        "take_profit": float(prop.take_profit),
                        "proposed_rr": float(prop.proposed_rr),
                        "confidence": float(prop.confidence),
                        "thesis": prop.thesis,
                        "evidence_json": dict(prop.evidence_json or {}),
                    },
                    "guard_report": g_report,
                    "control_guard_ok": guard_ok,
                }
            )
            if not guard_ok:
                results.append({"proposal_uid": prop.proposal_uid, "symbol": prop.symbol, "state": prop.state, "rejected_by": prop.rejected_by, "reason": prop.rejection_reason})
                continue
            if not self._run_judge(prop):
                results.append({"proposal_uid": prop.proposal_uid, "symbol": prop.symbol, "state": prop.state, "rejected_by": prop.rejected_by, "reason": prop.rejection_reason})
                continue
            if not self._run_banker(prop):
                results.append({"proposal_uid": prop.proposal_uid, "symbol": prop.symbol, "state": prop.state, "rejected_by": prop.rejected_by, "reason": prop.rejection_reason})
                continue
            if not self._run_final_risk_validation(prop):
                results.append({"proposal_uid": prop.proposal_uid, "symbol": prop.symbol, "state": prop.state, "rejected_by": prop.rejected_by, "reason": prop.rejection_reason})
                continue
            self._run_sniper(prop)
            results.append({"proposal_uid": prop.proposal_uid, "symbol": prop.symbol, "state": prop.state, "rejected_by": prop.rejected_by, "reason": prop.rejection_reason})

        summary = {
            "status": "COMPLETED",
            "interval": interval,
            "scanned": {"CRYPTO": crypto_syms, "EQUITY_PERP": equity_syms, "GOLD": gold_syms},
            "proposals_total": len(proposals),
            "executed": sum(1 for r in results if r["state"] == "COMPLETED"),
            "rejected": sum(1 for r in results if r["state"] == "REJECTED"),
            "results": results,
            "equity": acct.equity,
            "drawdown_pct": acct.drawdown_pct,
        }
        self.scribe.record_agent_run(
            agent_name="BOSS",
            task_type="pipeline_cycle",
            status="SUCCESS",
            model_used="deterministic:coordinator",
            prompt_version=PROMPT_VERSIONS["BOSS"],
            input_summary=f"Coordinated full 9-agent pipeline cycle ({interval})",
            output_json=summary,
            latency_ms=round((time.monotonic() - t0) * 1000.0, 2),
        )

        # Out-of-band Shadow Mode evaluation (never affects Control return payload, orders, or slots)
        if self.settings.enable_phase1_shadow_mode and (shadow_candidates_raw or proposals):
            try:
                rej_ctrl = [
                    {
                        "proposal_uid": p.proposal_uid,
                        "signal_uid": p.signal_uid,
                        "rejected_by": p.rejected_by or "GUARD",
                        "rejection_code": (
                            (p.guard_analysis_json or {}).get("rejected_stage")
                            if p.rejected_by == "GUARD"
                            else p.rejected_by
                        ),
                        "symbol": p.symbol,
                        "asset_class": p.asset_class,
                        "side": p.side,
                        "strategy_name": p.strategy_name,
                        "entry_price": float(p.entry_price),
                        "stop_loss": float(p.stop_loss),
                        "take_profit": float(p.take_profit),
                    }
                    for p in proposals
                    if p.state == ProposalState.REJECTED.value
                ]
                schedule_shadow_evaluation(
                    cycle_uid=cycle_uid,
                    pre_exec_portfolio_snapshot=pre_exec_portfolio_snapshot,
                    cycle_candidates=shadow_candidates_raw,
                    rejected_control_proposals=rej_ctrl,
                    settings=self.settings,
                )
            except Exception as exc:
                logger.warning("shadow_schedule_failed", cycle_uid=cycle_uid, error=str(exc))

        return summary
