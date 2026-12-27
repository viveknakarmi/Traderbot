"use client";

import React, { useEffect, useMemo, useState } from "react";
import { Brain, RefreshCw } from "lucide-react";
import {
  apiRequest,
  displaySymbol,
  type CounterfactualsListResponse,
  type LearningAnalyticsResponse,
  type MarketIntelligenceResponse,
  type ShadowDecisionsListResponse,
} from "@/lib/api";

interface MetricObj {
  value?: number | null;
  status?: string;
  timeframe_label?: string;
  observations?: number;
}

interface SymbolIntelEntry {
  symbol: string;
  asset_class: string;
  correlation_group?: string;
  liquidity_status: string;
  is_stale?: boolean;
  age_seconds?: number | null;
  metrics?: Record<string, MetricObj>;
  volatility_regime_30d?: {
    regime?: string;
    percentile?: number | null;
    ratio_to_median?: number | null;
  };
}

interface RegimeBlock {
  regime?: string;
  breadth_positive?: number;
  breadth_total?: number;
  breadth_pct?: number | null;
  active_symbols_classified?: number;
}

interface NyseSessionBlock {
  session_state?: string;
  is_regular_open?: boolean;
  is_early_close?: boolean;
  early_close_reason?: string | null;
  holiday_name?: string | null;
  et_timestamp?: string;
}

function regimeBadgeClass(regime: string | undefined): string {
  switch (regime) {
    case "TRENDING_UP":
    case "REGULAR_OPEN":
    case "LOW":
    case "PASS":
    case "SELECT":
      return "bg-emerald-500/15 text-emerald-300 border-emerald-500/30";
    case "TRENDING_DOWN":
    case "EXTREME":
    case "KILL":
    case "REJECT":
      return "bg-red-500/15 text-red-300 border-red-500/30";
    case "ELEVATED":
    case "DIVERGENT":
    case "DISLOCATED":
    case "EXTENDED_HOURS":
    case "NO_TRADE":
    case "NO_TRADE_PORTFOLIO_FULL":
    case "INSUFFICIENT_DATA":
    case "INSUFFICIENT_HISTORY":
      return "bg-amber-500/15 text-amber-300 border-amber-500/30";
    default:
      return "bg-slate-800 text-slate-300 border-slate-700";
  }
}

function fmtLocal(iso: string | null | undefined): string {
  if (!iso) return "—";
  const hasTz = /[zZ]|[+-]\d{2}:\d{2}$/.test(iso);
  const d = new Date(hasTz ? iso : `${iso}Z`);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("en-AU", {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: true,
  });
}

function fmtEt(iso: string | undefined): string {
  if (!iso) return "—";
  return iso.replace("T", " ").slice(0, 16) + " ET";
}

export function ShadowIntelligencePanel({
  token,
  onOpenChart,
}: {
  token: string;
  onOpenChart: (symbol: string) => void;
}) {
  const [subTab, setSubTab] = useState<"symbols" | "decisions" | "counterfactuals" | "learning">("symbols");
  const [assetFilter, setAssetFilter] = useState<"ALL" | "CRYPTO" | "EQUITY_PERP" | "GOLD">("ALL");
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [lastUpdated, setLastUpdated] = useState<string | null>(null);
  const [refreshTick, setRefreshTick] = useState<number>(0);

  const [intel, setIntel] = useState<MarketIntelligenceResponse | null>(null);
  const [shadow, setShadow] = useState<ShadowDecisionsListResponse | null>(null);
  const [counterfactuals, setCounterfactuals] = useState<CounterfactualsListResponse | null>(null);
  const [learning, setLearning] = useState<LearningAnalyticsResponse | null>(null);

  useEffect(() => {
    let cancelled = false;
    async function loadAll() {
      setLoading(true);
      setError(null);
      try {
        const [intelRes, shadowRes, cfRes, learnRes] = await Promise.all([
          apiRequest<MarketIntelligenceResponse>("/api/market-data/intelligence", { token }),
          apiRequest<ShadowDecisionsListResponse>("/api/shadow/decisions?limit=100", { token }),
          apiRequest<CounterfactualsListResponse>("/api/shadow/counterfactuals?limit=100", { token }),
          apiRequest<LearningAnalyticsResponse>("/api/learning/analytics", { token }),
        ]);
        if (!cancelled) {
          setIntel(intelRes);
          setShadow(shadowRes);
          setCounterfactuals(cfRes);
          setLearning(learnRes);
          setLastUpdated(new Date().toISOString());
        }
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Failed to load AI Intelligence data.");
        }
      } finally {
        if (!cancelled) {
          setLoading(false);
        }
      }
    }
    void loadAll();
    return () => {
      cancelled = true;
    };
  }, [token, refreshTick]);

  const regimes = (intel?.regimes || {}) as Record<string, RegimeBlock>;
  const session = (intel?.us_equity_session || {}) as NyseSessionBlock;
  const quota = (shadow?.quota || {}) as Record<string, number | string>;
  const power = (counterfactuals?.power_summary || {}) as Record<string, number | string | null>;

  const controlCalls = Number(quota.control_calls_today ?? 0);
  const controlReserve = Number(quota.control_reserved ?? 300);
  const shadowCalls = Number(quota.shadow_calls_today ?? 0);
  const shadowDailyCap = Number(quota.shadow_daily_cap ?? 150);
  const shadowCycleCap = Number(quota.shadow_cycle_cap ?? 10);
  const dailyTotalBudget = Number(quota.daily_total_budget ?? 500);

  const symbolList = useMemo(() => {
    const raw = (intel?.symbols || {}) as Record<string, SymbolIntelEntry>;
    return Object.values(raw)
      .filter((s) => assetFilter === "ALL" || s.asset_class === assetFilter)
      .sort((a, b) => a.asset_class.localeCompare(b.asset_class) || a.symbol.localeCompare(b.symbol));
  }, [intel, assetFilter]);

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 bg-[#0d131f] border border-slate-800 rounded-xl p-4">
        <div>
          <div className="flex items-center gap-2">
            <Brain className="w-5 h-5 text-sky-400" />
            <h2 className="text-base font-semibold text-white">AI Intelligence &amp; Shadow Mode (Phase 1)</h2>
            <span className="px-2 py-0.5 rounded text-[10px] font-bold mono bg-sky-500/15 text-sky-300 border border-sky-500/30">
              SHADOW ONLY
            </span>
          </div>
          <p className="text-xs text-slate-400 mt-1">
            Read-only monitoring of live cross-market regimes, NYSE calendar gating, Shadow JUDGE v1.2 / BOSS v2.0 decisions, and SL-first counterfactuals. Control trading remains frozen.
          </p>
        </div>
        <div className="flex items-center gap-2 shrink-0">
          {lastUpdated && (
            <span className="text-[11px] text-slate-500 mono">
              Updated {fmtLocal(lastUpdated)}
              {intel?.build_ms ? ` (${Math.round(intel.build_ms)}ms)` : ""}
            </span>
          )}
          <button
            onClick={() => setRefreshTick((n) => n + 1)}
            disabled={loading}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 border border-slate-700 text-xs font-medium text-slate-200 transition disabled:opacity-50"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} />
            Refresh
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-red-500/40 bg-red-500/10 px-4 py-2.5 text-xs text-red-300">
          {error}
        </div>
      )}

      {/* Section 1: Cross-Market Regimes & NYSE Session */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
        <div className="bg-[#0d131f] border border-slate-800 rounded-xl p-4">
          <div className="text-[11px] font-medium uppercase tracking-wider text-slate-400">Crypto Regime</div>
          <div className="mt-2 flex items-center gap-2">
            <span className={`px-2 py-0.5 rounded text-xs font-bold mono border ${regimeBadgeClass(regimes.crypto?.regime)}`}>
              {regimes.crypto?.regime || "LOADING"}
            </span>
          </div>
          <div className="text-xs text-slate-400 mt-2 mono">
            Breadth: {regimes.crypto?.breadth_positive ?? 0}/{regimes.crypto?.breadth_total ?? 0}{" "}
            {regimes.crypto?.breadth_pct !== null && regimes.crypto?.breadth_pct !== undefined
              ? `(${regimes.crypto.breadth_pct}%)`
              : ""}
          </div>
        </div>

        <div className="bg-[#0d131f] border border-slate-800 rounded-xl p-4">
          <div className="text-[11px] font-medium uppercase tracking-wider text-slate-400">Equities &amp; NYSE Session</div>
          <div className="mt-2 flex flex-wrap items-center gap-1.5">
            <span className={`px-2 py-0.5 rounded text-xs font-bold mono border ${regimeBadgeClass(session.session_state)}`}>
              {session.session_state || "LOADING"}
            </span>
            {session.is_early_close && (
              <span className="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-amber-500/20 text-amber-300 border border-amber-500/30">
                13:00 ET EARLY CLOSE
              </span>
            )}
          </div>
          <div className="text-xs text-slate-400 mt-2 mono">
            {session.holiday_name ? session.holiday_name : fmtEt(session.et_timestamp)}
          </div>
          <div className="text-[11px] text-slate-500 mt-0.5">
            Regime: {regimes.equities?.regime || "—"} (REGULAR_OPEN only in Shadow BOSS)
          </div>
        </div>

        <div className="bg-[#0d131f] border border-slate-800 rounded-xl p-4">
          <div className="text-[11px] font-medium uppercase tracking-wider text-slate-400">Commodities Regime</div>
          <div className="mt-2 flex items-center gap-2">
            <span className={`px-2 py-0.5 rounded text-xs font-bold mono border ${regimeBadgeClass(regimes.commodities?.regime)}`}>
              {regimes.commodities?.regime || "LOADING"}
            </span>
          </div>
          <div className="text-xs text-slate-400 mt-2 mono">
            Active breadth: {regimes.commodities?.breadth_positive ?? 0}/{regimes.commodities?.breadth_total ?? 0}{" "}
            {regimes.commodities?.breadth_pct !== null && regimes.commodities?.breadth_pct !== undefined
              ? `(${regimes.commodities.breadth_pct}%)`
              : ""}
          </div>
          <div className="text-[11px] text-slate-500 mt-0.5">Excludes NO_BOOK instruments</div>
        </div>

        <div className="bg-[#0d131f] border border-slate-800 rounded-xl p-4">
          <div className="text-[11px] font-medium uppercase tracking-wider text-slate-400">Volatility Regime (30–90d)</div>
          <div className="mt-2 flex items-center gap-2">
            <span className={`px-2 py-0.5 rounded text-xs font-bold mono border ${regimeBadgeClass(regimes.volatility?.regime)}`}>
              {regimes.volatility?.regime || "LOADING"}
            </span>
          </div>
          <div className="text-xs text-slate-400 mt-2 mono">
            Classified: {regimes.volatility?.active_symbols_classified ?? 0} active symbols
          </div>
          <div className="text-[11px] text-slate-500 mt-0.5">Upper-quartile realized vol</div>
        </div>
      </div>

      {/* Section 2: LLM Quota Meter & Statistical Power */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
        <div className="bg-[#0d131f] border border-slate-800 rounded-xl p-4 space-y-3">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold text-white">Daily LLM Quota Protection (UTC Day)</span>
            <span className="text-[11px] text-slate-400 mono">
              Total ceiling: {dailyTotalBudget}/day · Cycle cap: {shadowCycleCap}/cycle
            </span>
          </div>
          <div className="space-y-2">
            <div>
              <div className="flex justify-between text-[11px] mb-1">
                <span className="text-slate-300">Control Calls (Reserved)</span>
                <span className="mono text-slate-300">{controlCalls} / {controlReserve}</span>
              </div>
              <div className="h-2 rounded-full bg-slate-800 overflow-hidden">
                <div
                  className="h-full bg-sky-500 transition-all"
                  style={{ width: `${Math.min(100, (controlCalls / Math.max(1, controlReserve)) * 100)}%` }}
                />
              </div>
            </div>
            <div>
              <div className="flex justify-between text-[11px] mb-1">
                <span className="text-slate-300">Shadow Calls (Capped)</span>
                <span className="mono text-slate-300">{shadowCalls} / {shadowDailyCap}</span>
              </div>
              <div className="h-2 rounded-full bg-slate-800 overflow-hidden">
                <div
                  className="h-full bg-emerald-500 transition-all"
                  style={{ width: `${Math.min(100, (shadowCalls / Math.max(1, shadowDailyCap)) * 100)}%` }}
                />
              </div>
            </div>
          </div>
        </div>

        <div className="bg-[#0d131f] border border-slate-800 rounded-xl p-4 flex flex-col justify-between">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-semibold text-white">Counterfactual Statistical Power</span>
            <span className={`px-2 py-0.5 rounded text-[10px] font-bold mono border ${regimeBadgeClass(String(power.status || "PRELIMINARY"))}`}>
              {String(power.status || "PRELIMINARY")}
            </span>
          </div>
          <div className="grid grid-cols-3 gap-2 mt-3">
            <div className="bg-slate-900/60 border border-slate-800 rounded-lg p-2.5">
              <div className="text-[10px] text-slate-400">Raw N / Effective N</div>
              <div className="text-sm font-semibold text-white mono mt-0.5">
                {String(power.n_raw ?? 0)} / {String(power.n_eff ?? 0)}
              </div>
            </div>
            <div className="bg-slate-900/60 border border-slate-800 rounded-lg p-2.5">
              <div className="text-[10px] text-slate-400">Mean Net R</div>
              <div className="text-sm font-semibold text-white mono mt-0.5">
                {power.mean_r !== null && power.mean_r !== undefined ? `${Number(power.mean_r).toFixed(3)}R` : "—"}
              </div>
            </div>
            <div className="bg-slate-900/60 border border-slate-800 rounded-lg p-2.5">
              <div className="text-[10px] text-slate-400">80% Power Target</div>
              <div className="text-sm font-semibold text-white mono mt-0.5">
                {String(power.required_n_indep_for_80pct_power ?? 465)} indep.
              </div>
            </div>
          </div>
          <div className="text-[11px] text-slate-500 mt-2">
            SL-first conservative intra-bar rule active. Phase 1 CostDrag &lt;= 0.25 gate mainly reflects CRYPTO.
          </div>
        </div>
      </div>

      {/* Section 3: Sub-Tabs */}
      <div className="bg-[#0d131f] border border-slate-800 rounded-xl overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3 border-b border-slate-800">
          <div className="flex items-center gap-1.5">
            <button
              onClick={() => setSubTab("symbols")}
              className={`px-3 py-1.5 rounded-lg text-xs font-medium transition ${
                subTab === "symbols"
                  ? "bg-sky-600/20 text-sky-300 border border-sky-500/40"
                  : "text-slate-400 hover:text-slate-200 hover:bg-slate-800/60 border border-transparent"
              }`}
            >
              Symbol Intelligence ({intel?.symbols_count ?? 0})
            </button>
            <button
              onClick={() => setSubTab("decisions")}
              className={`px-3 py-1.5 rounded-lg text-xs font-medium transition ${
                subTab === "decisions"
                  ? "bg-sky-600/20 text-sky-300 border border-sky-500/40"
                  : "text-slate-400 hover:text-slate-200 hover:bg-slate-800/60 border border-transparent"
              }`}
            >
              Shadow Decisions ({shadow?.count ?? 0})
            </button>
            <button
              onClick={() => setSubTab("counterfactuals")}
              className={`px-3 py-1.5 rounded-lg text-xs font-medium transition ${
                subTab === "counterfactuals"
                  ? "bg-sky-600/20 text-sky-300 border border-sky-500/40"
                  : "text-slate-400 hover:text-slate-200 hover:bg-slate-800/60 border border-transparent"
              }`}
            >
              Counterfactuals ({counterfactuals?.count ?? 0})
            </button>
            <button
              onClick={() => setSubTab("learning")}
              className={`px-3 py-1.5 rounded-lg text-xs font-medium transition ${
                subTab === "learning"
                  ? "bg-sky-600/20 text-sky-300 border border-sky-500/40"
                  : "text-slate-400 hover:text-slate-200 hover:bg-slate-800/60 border border-transparent"
              }`}
            >
              A/B &amp; Learning
            </button>
          </div>

          {subTab === "symbols" && (
            <div className="flex items-center gap-1">
              {(["ALL", "CRYPTO", "EQUITY_PERP", "GOLD"] as const).map((cls) => (
                <button
                  key={cls}
                  onClick={() => setAssetFilter(cls)}
                  className={`px-2 py-1 rounded text-[11px] font-medium transition ${
                    assetFilter === cls
                      ? "bg-slate-700 text-white"
                      : "text-slate-400 hover:text-slate-200 hover:bg-slate-800/60"
                  }`}
                >
                  {cls === "EQUITY_PERP" ? "EQUITIES" : cls === "GOLD" ? "COMMODITIES" : cls}
                </button>
              ))}
            </div>
          )}
        </div>

        {/* Sub-tab 1: Symbol Intelligence */}
        {subTab === "symbols" && (
          <div className="overflow-x-auto">
            <table className="w-full text-xs text-left">
              <thead className="bg-slate-900/60 text-slate-400 uppercase text-[10px] tracking-wider border-b border-slate-800">
                <tr>
                  <th className="py-2.5 px-4">Symbol</th>
                  <th className="py-2.5 px-3">Class</th>
                  <th className="py-2.5 px-3">Liquidity</th>
                  <th className="py-2.5 px-3 text-right">1h RSI</th>
                  <th className="py-2.5 px-3 text-right">4h Resampled</th>
                  <th className="py-2.5 px-3 text-right">Funding Z (14d)</th>
                  <th className="py-2.5 px-3 text-right">OI Δ 4h</th>
                  <th className="py-2.5 px-4">Vol Regime</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {symbolList.map((s) => {
                  const m = s.metrics || {};
                  const rsi = m.rsi_14_1h_native;
                  const s4h = m.structure_4h_resampled_from_1h;
                  const fz = m.funding_zscore_14d;
                  const oi4 = m.oi_change_4h_pct;
                  const vol = s.volatility_regime_30d;
                  return (
                    <tr
                      key={s.symbol}
                      onClick={() => onOpenChart(s.symbol)}
                      className="hover:bg-slate-800/40 cursor-pointer transition"
                      title="Click to open candlestick chart"
                    >
                      <td className="py-2.5 px-4 font-semibold text-white mono">{displaySymbol(s.symbol)}</td>
                      <td className="py-2.5 px-3 text-slate-400 text-[11px]">{s.asset_class}</td>
                      <td className="py-2.5 px-3">
                        <span
                          className={`px-1.5 py-0.5 rounded text-[10px] font-bold mono border ${
                            s.liquidity_status === "NO_BOOK"
                              ? "bg-red-500/15 text-red-300 border-red-500/30"
                              : "bg-emerald-500/10 text-emerald-300 border-emerald-500/20"
                          }`}
                        >
                          {s.liquidity_status}
                        </span>
                      </td>
                      <td className="py-2.5 px-3 text-right mono text-slate-200">
                        {rsi?.status === "OK" && rsi.value !== null && rsi.value !== undefined
                          ? Number(rsi.value).toFixed(1)
                          : "—"}
                      </td>
                      <td className="py-2.5 px-3 text-right mono">
                        {s4h?.status === "OK" && s4h.value !== null && s4h.value !== undefined ? (
                          <span className={Number(s4h.value) >= 0 ? "text-emerald-400" : "text-red-400"}>
                            {Number(s4h.value) >= 0 ? "+" : ""}
                            {Number(s4h.value).toFixed(2)}%
                          </span>
                        ) : (
                          <span className="text-slate-500 text-[10px]">{s4h?.status || "—"}</span>
                        )}
                      </td>
                      <td className="py-2.5 px-3 text-right mono">
                        {fz?.status === "OK" && fz.value !== null && fz.value !== undefined ? (
                          <span className={Math.abs(Number(fz.value)) >= 2.0 ? "text-amber-300 font-semibold" : "text-slate-200"}>
                            {Number(fz.value).toFixed(2)}σ
                          </span>
                        ) : (
                          <span className="text-amber-400/80 text-[10px]">{fz?.status || "—"}</span>
                        )}
                      </td>
                      <td className="py-2.5 px-3 text-right mono">
                        {oi4?.status === "OK" && oi4.value !== null && oi4.value !== undefined ? (
                          <span className={Number(oi4.value) >= 0 ? "text-emerald-400" : "text-red-400"}>
                            {Number(oi4.value) >= 0 ? "+" : ""}
                            {Number(oi4.value).toFixed(2)}%
                          </span>
                        ) : (
                          <span className="text-slate-500 text-[10px]">{oi4?.status || "—"}</span>
                        )}
                      </td>
                      <td className="py-2.5 px-4">
                        <span className={`px-1.5 py-0.5 rounded text-[10px] font-semibold mono border ${regimeBadgeClass(vol?.regime)}`}>
                          {vol?.regime || "INSUFFICIENT_HISTORY"}
                        </span>
                      </td>
                    </tr>
                  );
                })}
                {symbolList.length === 0 && (
                  <tr>
                    <td colSpan={8} className="py-8 text-center text-slate-500">
                      {loading ? "Loading intelligence digest..." : "No symbols loaded yet."}
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        )}

        {/* Sub-tab 2: Shadow Decisions */}
        {subTab === "decisions" && (
          <div className="overflow-x-auto">
            <table className="w-full text-xs text-left">
              <thead className="bg-slate-900/60 text-slate-400 uppercase text-[10px] tracking-wider border-b border-slate-800">
                <tr>
                  <th className="py-2.5 px-4">Time</th>
                  <th className="py-2.5 px-3">Component</th>
                  <th className="py-2.5 px-3">Symbol</th>
                  <th className="py-2.5 px-3">Strategy</th>
                  <th className="py-2.5 px-3">Verdict</th>
                  <th className="py-2.5 px-3">Code</th>
                  <th className="py-2.5 px-3 text-right">RR_net</th>
                  <th className="py-2.5 px-3 text-right">CostDrag</th>
                  <th className="py-2.5 px-4">Quota / Mode</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {(shadow?.decisions || []).map((d) => (
                  <tr key={d.id} className="hover:bg-slate-800/30">
                    <td className="py-2.5 px-4 text-slate-400 mono whitespace-nowrap">{fmtLocal(d.evaluated_at)}</td>
                    <td className="py-2.5 px-3 text-slate-300 mono text-[11px]">{d.component}</td>
                    <td className="py-2.5 px-3 font-semibold text-white mono">{d.symbol ? displaySymbol(d.symbol) : "PORTFOLIO"}</td>
                    <td className="py-2.5 px-3 text-slate-400">{d.strategy_name || "—"}</td>
                    <td className="py-2.5 px-3">
                      <span className={`px-1.5 py-0.5 rounded text-[10px] font-bold mono border ${regimeBadgeClass(d.verdict)}`}>
                        {d.verdict}
                      </span>
                    </td>
                    <td className="py-2.5 px-3 text-[11px] mono text-slate-400">{d.rejection_code || "—"}</td>
                    <td className="py-2.5 px-3 text-right mono text-slate-200">
                      {d.rr_net !== null && d.rr_net !== undefined ? d.rr_net.toFixed(2) : "—"}
                    </td>
                    <td className="py-2.5 px-3 text-right mono">
                      {d.cost_drag !== null && d.cost_drag !== undefined ? (
                        <span className={d.cost_drag > 0.25 ? "text-red-400" : "text-emerald-400"}>
                          {d.cost_drag.toFixed(3)}
                        </span>
                      ) : (
                        "—"
                      )}
                    </td>
                    <td className="py-2.5 px-4 text-[10px] mono text-slate-400">
                      {d.quota_status}
                      {d.fallback_used ? " (fallback)" : ""}
                    </td>
                  </tr>
                ))}
                {(!shadow || shadow.decisions.length === 0) && (
                  <tr>
                    <td colSpan={9} className="py-10 text-center text-slate-500">
                      No shadow decisions recorded yet. Turn <strong className="text-slate-300">AUTO: ON</strong> or click <strong className="text-slate-300">Run Pipeline</strong> to populate shadow JUDGE v1.2 &amp; BOSS v2.0 evaluations.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        )}

        {/* Sub-tab 3: Counterfactual Outcomes */}
        {subTab === "counterfactuals" && (
          <div className="overflow-x-auto">
            <table className="w-full text-xs text-left">
              <thead className="bg-slate-900/60 text-slate-400 uppercase text-[10px] tracking-wider border-b border-slate-800">
                <tr>
                  <th className="py-2.5 px-4">Gate</th>
                  <th className="py-2.5 px-3">Rejection Code</th>
                  <th className="py-2.5 px-3">Symbol</th>
                  <th className="py-2.5 px-3">Side</th>
                  <th className="py-2.5 px-3">Horizon</th>
                  <th className="py-2.5 px-3">Status</th>
                  <th className="py-2.5 px-3">Barrier</th>
                  <th className="py-2.5 px-3 text-right">Net R</th>
                  <th className="py-2.5 px-4 text-right">MFE / MAE (R)</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {(counterfactuals?.outcomes || []).map((c) => (
                  <tr key={c.id} className="hover:bg-slate-800/30">
                    <td className="py-2.5 px-4 text-slate-300 mono text-[11px]">{c.source_gate}</td>
                    <td className="py-2.5 px-3 text-[11px] mono text-amber-300">{c.rejection_code || "—"}</td>
                    <td className="py-2.5 px-3 font-semibold text-white mono">{displaySymbol(c.symbol)}</td>
                    <td className="py-2.5 px-3 mono text-[11px] text-slate-300">{c.side}</td>
                    <td className="py-2.5 px-3 mono text-slate-400">{c.horizon_hours}h</td>
                    <td className="py-2.5 px-3">
                      <span className={`px-1.5 py-0.5 rounded text-[10px] font-bold mono border ${regimeBadgeClass(c.status)}`}>
                        {c.status}
                      </span>
                    </td>
                    <td className="py-2.5 px-3 mono text-[11px] text-slate-200">
                      {c.first_barrier_hit || "—"}
                      {c.ambiguous_intrabar && (
                        <span className="ml-1 px-1 py-0.5 rounded text-[9px] bg-amber-500/20 text-amber-300 border border-amber-500/30">
                          SL-first
                        </span>
                      )}
                    </td>
                    <td className="py-2.5 px-3 text-right mono">
                      {c.hypothetical_r_net !== null && c.hypothetical_r_net !== undefined ? (
                        <span className={c.hypothetical_r_net >= 0 ? "text-emerald-400" : "text-red-400"}>
                          {c.hypothetical_r_net >= 0 ? "+" : ""}
                          {c.hypothetical_r_net.toFixed(2)}R
                        </span>
                      ) : (
                        "—"
                      )}
                    </td>
                    <td className="py-2.5 px-4 text-right mono text-slate-400">
                      {c.mfe_r !== null && c.mfe_r !== undefined ? `${c.mfe_r.toFixed(2)}` : "—"} /{" "}
                      {c.mae_r !== null && c.mae_r !== undefined ? `${c.mae_r.toFixed(2)}` : "—"}
                    </td>
                  </tr>
                ))}
                {(!counterfactuals || counterfactuals.outcomes.length === 0) && (
                  <tr>
                    <td colSpan={9} className="py-10 text-center text-slate-500">
                      No counterfactual outcomes tracked yet. Rejected proposals (including extended-hours &amp; high-cost-drag rejections) are queued automatically after each cycle and resolved over 24h / 48h horizons.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        )}

        {/* Sub-tab 4: A/B Stream Comparison & Learning Analytics (Phase 2 & 3) */}
        {subTab === "learning" && (() => {
          const streams = (learning?.streams || {}) as Record<string, Record<string, unknown>>;
          const streamA = streams.stream_a_rules || {};
          const streamB = streams.stream_b_ai || {};
          const benchmarks = (learning?.benchmarks || {}) as Record<string, Record<string, unknown>>;
          const btcBm = benchmarks.btc_buy_and_hold || {};
          const attr = (learning?.attribution || {}) as Record<
            string,
            Array<{ key: string; trades: number; win_rate_pct: number; net_pnl_usd: number }>
          >;
          const byStrat = attr.by_strategy || [];
          const byAgent = attr.by_agent || [];
          const calRows = (learning?.confidence_calibration || []) as Array<Record<string, unknown>>;

          return (
            <div className="p-4 space-y-4">
              <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                <div className="bg-slate-900/60 border border-slate-800 rounded-xl p-4">
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-semibold text-white">Stream A — Rule-Based</span>
                    <span className="px-1.5 py-0.5 rounded text-[10px] font-bold mono bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">
                      ACTIVE
                    </span>
                  </div>
                  <div className="text-lg font-bold text-white mono mt-2">
                    ${Number(streamA.equity ?? 10000).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                    <span className={`ml-2 text-xs ${Number(streamA.net_return_pct ?? 0) >= 0 ? "text-emerald-400" : "text-red-400"}`}>
                      {Number(streamA.net_return_pct ?? 0) >= 0 ? "+" : ""}
                      {Number(streamA.net_return_pct ?? 0).toFixed(2)}%
                    </span>
                  </div>
                  <div className="text-[11px] text-slate-400 mono mt-1">
                    Closed: {String(streamA.closed_trades ?? 0)} · Open: {String(streamA.open_positions ?? 0)} · Win: {String(streamA.win_rate_pct ?? 0)}%
                  </div>
                  <div className="text-[11px] text-slate-500 mono mt-0.5">
                    Max DD: {String(streamA.max_drawdown_pct ?? 0)}% · PF: {streamA.profit_factor !== null && streamA.profit_factor !== undefined ? String(streamA.profit_factor) : "—"} · Fees: ${Number(streamA.total_fees_usd ?? 0).toFixed(2)}
                  </div>
                </div>

                <div className="bg-slate-900/60 border border-slate-800 rounded-xl p-4">
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-semibold text-white">Stream B — AI Discovery</span>
                    <span
                      className={`px-1.5 py-0.5 rounded text-[10px] font-bold mono border ${
                        learning?.stream_b_enabled
                          ? "bg-emerald-500/15 text-emerald-300 border-emerald-500/30"
                          : "bg-slate-800 text-slate-400 border-slate-700"
                      }`}
                    >
                      {learning?.stream_b_enabled ? "ACTIVE (PAPER)" : "OFF (FLAG-GATED)"}
                    </span>
                  </div>
                  <div className="text-lg font-bold text-white mono mt-2">
                    ${Number(streamB.equity ?? 10000).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                    <span className={`ml-2 text-xs ${Number(streamB.net_return_pct ?? 0) >= 0 ? "text-emerald-400" : "text-red-400"}`}>
                      {Number(streamB.net_return_pct ?? 0) >= 0 ? "+" : ""}
                      {Number(streamB.net_return_pct ?? 0).toFixed(2)}%
                    </span>
                  </div>
                  <div className="text-[11px] text-slate-400 mono mt-1">
                    Closed: {String(streamB.closed_trades ?? 0)} · Open: {String(streamB.open_positions ?? 0)} · Win: {String(streamB.win_rate_pct ?? 0)}%
                  </div>
                  <div className="text-[11px] text-slate-500 mono mt-0.5">
                    Isolated $10,000 PAPER ledger · Zero Stream A interference
                  </div>
                </div>

                <div className="bg-slate-900/60 border border-slate-800 rounded-xl p-4">
                  <div className="text-xs font-semibold text-white">Benchmarks (Matching Window)</div>
                  <div className="mt-2 space-y-1.5 text-xs mono">
                    <div className="flex justify-between">
                      <span className="text-slate-400">No-Trade Cash</span>
                      <span className="text-slate-200">+0.00%</span>
                    </div>
                    <div className="flex justify-between">
                      <span className="text-slate-400">BTC Buy &amp; Hold</span>
                      <span className={Number(btcBm.return_pct ?? 0) >= 0 ? "text-emerald-400" : "text-red-400"}>
                        {btcBm.return_pct !== null && btcBm.return_pct !== undefined
                          ? `${Number(btcBm.return_pct) >= 0 ? "+" : ""}${Number(btcBm.return_pct).toFixed(2)}%`
                          : "—"}
                      </span>
                    </div>
                  </div>
                  <div className="text-[11px] text-slate-500 mt-2">
                    {learning?.governance_note || "Read-only evidence analytics."}
                  </div>
                </div>
              </div>

              <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                <div className="border border-slate-800 rounded-xl overflow-hidden">
                  <div className="px-3 py-2 bg-slate-900/60 border-b border-slate-800 text-xs font-semibold text-white">
                    Strategy &amp; Agent Attribution (Closed Paper Trades)
                  </div>
                  <table className="w-full text-xs text-left">
                    <thead className="text-slate-400 text-[10px] uppercase border-b border-slate-800">
                      <tr>
                        <th className="py-2 px-3">Group</th>
                        <th className="py-2 px-3 text-right">Trades</th>
                        <th className="py-2 px-3 text-right">Win %</th>
                        <th className="py-2 px-3 text-right">Net PnL</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-800/70">
                      {[...byStrat.map((r) => ({ ...r, _lbl: `strat:${String(r.key)}` })), ...byAgent.map((r) => ({ ...r, _lbl: `agent:${String(r.key)}` }))].map((row) => (
                        <tr key={row._lbl}>
                          <td className="py-2 px-3 mono text-slate-200">{row._lbl}</td>
                          <td className="py-2 px-3 text-right mono text-slate-300">{String(row.trades)}</td>
                          <td className="py-2 px-3 text-right mono text-slate-300">{String(row.win_rate_pct)}%</td>
                          <td className={`py-2 px-3 text-right mono ${Number(row.net_pnl_usd) >= 0 ? "text-emerald-400" : "text-red-400"}`}>
                            ${Number(row.net_pnl_usd).toFixed(2)}
                          </td>
                        </tr>
                      ))}
                      {byStrat.length === 0 && (
                        <tr>
                          <td colSpan={4} className="py-6 text-center text-slate-500">No closed trades yet.</td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>

                <div className="border border-slate-800 rounded-xl overflow-hidden">
                  <div className="px-3 py-2 bg-slate-900/60 border-b border-slate-800 text-xs font-semibold text-white">
                    AI Confidence Calibration (Requires n &gt;= 20 / bucket)
                  </div>
                  <table className="w-full text-xs text-left">
                    <thead className="text-slate-400 text-[10px] uppercase border-b border-slate-800">
                      <tr>
                        <th className="py-2 px-3">Band</th>
                        <th className="py-2 px-3 text-right">n</th>
                        <th className="py-2 px-3 text-right">Pred Conf</th>
                        <th className="py-2 px-3 text-right">Emp Win</th>
                        <th className="py-2 px-3">Status</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-800/70">
                      {calRows.map((row) => (
                        <tr key={String(row.bucket)}>
                          <td className="py-2 px-3 mono text-slate-200">{String(row.bucket)}</td>
                          <td className="py-2 px-3 text-right mono text-slate-300">{String(row.sample_size)}</td>
                          <td className="py-2 px-3 text-right mono text-slate-300">
                            {row.mean_confidence !== null && row.mean_confidence !== undefined ? `${(Number(row.mean_confidence) * 100).toFixed(1)}%` : "—"}
                          </td>
                          <td className="py-2 px-3 text-right mono text-slate-300">
                            {row.empirical_win_rate !== null && row.empirical_win_rate !== undefined ? `${(Number(row.empirical_win_rate) * 100).toFixed(1)}%` : "—"}
                          </td>
                          <td className="py-2 px-3 text-[10px] mono text-amber-300">{String(row.calibration_status)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          );
        })()}
      </div>
    </div>
  );
}
