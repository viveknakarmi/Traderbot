"use client";

import React, { useMemo, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  HelpCircle,
  Info,
  Play,
  Sparkles,
  ToggleLeft,
  ToggleRight,
  X,
} from "lucide-react";
import { displaySymbol } from "@/lib/api";

export interface BacktestSymbolOption {
  symbol: string;
  asset_class: string;
}

export interface StrategyStatusItem {
  strategy_name: string;
  enabled: boolean;
}

interface BacktestMetrics {
  initial_equity: number;
  final_equity: number;
  net_profit_usd: number;
  return_pct: number;
  max_drawdown_pct: number;
  sharpe_ratio: number;
  sortino_ratio: number;
  profit_factor: number;
  win_rate_pct: number;
  avg_win_usd: number;
  avg_loss_usd: number;
  expectancy_usd: number;
  num_trades: number;
  avg_exposure_pct: number;
  time_in_market_pct: number;
  total_fees_usd: number;
  total_funding_usd: number;
}

interface BacktestingPanelProps {
  symbol: string;
  onSymbolChange: (symbol: string) => void;
  strategy: string;
  onStrategyChange: (strategy: string) => void;
  interval: string;
  onIntervalChange: (interval: string) => void;
  onRunBacktest: (override?: { symbol?: string; strategy?: string; interval?: string }) => Promise<void>;
  running: boolean;
  result: any;
  savedRuns: any[];
  availableSymbols: BacktestSymbolOption[];
  strategiesStatus: StrategyStatusItem[];
  onToggleStrategy: (name: string, enabled: boolean) => Promise<void>;
}

interface StrategyMeta {
  id: string;
  label: string;
  tagline: string;
  howItWorks: string;
  bestIn: string;
  watchOut: string;
}

const STRATEGY_CATALOG: StrategyMeta[] = [
  {
    id: "trend_following",
    label: "Trend Following",
    tagline: "Rides established directional moves using EMA12/26 + 20-bar breakout",
    howItWorks:
      "Enters when fast EMA aligns with slow EMA and price breaks a 20-bar high/low with healthy ATR volatility. Uses a 2x ATR stop-loss and 4x ATR take-profit (2:1 R:R).",
    bestIn: "Strong trending crypto (BTC, ETH, SOL) and momentum stocks (xyz:NVDA, xyz:TSLA).",
    watchOut: "Can take small stop-outs in flat, sideways markets.",
  },
  {
    id: "mean_reversion",
    label: "Mean Reversion",
    tagline: "Fades oversold/overbought extremes back toward the average",
    howItWorks:
      "Looks for RSI <= 30 / >= 70 combined with price piercing a 2σ Bollinger Band while the trend slope is calm, targeting a bounce back to the mid-band.",
    bestIn: "Range-bound / choppy markets and steady metals (PAXG, xyz:GOLD).",
    watchOut: "Avoids runaway trends via a slope filter, so it may stay quiet during big breakouts.",
  },
  {
    id: "momentum_breakout",
    label: "Momentum Breakout",
    tagline: "Catches high-volume range breakouts with directional confirmation",
    howItWorks:
      "Triggers when price breaks a 20-bar range backed by >= 1.3x average volume and consecutive directional bars. Targets 2:1 R:R.",
    bestIn: "High-volatility breakouts on crypto and active earnings/news stocks.",
    watchOut: "Needs volume surges — quieter intervals may produce fewer trades.",
  },
  {
    id: "trend_pullback",
    label: "Trend Pullback (EMA)",
    tagline: "Waits for a confirmed trend, then buys dips (or sells rallies) to EMA20",
    howItWorks:
      "Confirms EMA20 vs EMA50 direction, then waits for price to pull back near EMA20 with mid-zone RSI and a reversal candle. Tight 1.5x ATR stop, 3.0x ATR target.",
    bestIn: "Steady multi-day trends where chasing breakouts feels late.",
    watchOut: "Starts OFF by default — backtest across 3+ assets before enabling in Settings.",
  },
  {
    id: "volatility_squeeze",
    label: "Volatility Squeeze (BB/KC)",
    tagline: "Waits for tight quiet compression, then trades the explosive expansion",
    howItWorks:
      "Detects Bollinger Bands squeezing inside Keltner Channels for >= 3 bars, then enters on the band breakout with >= 1.2x volume (1.6x ATR stop, 3.5x ATR target).",
    bestIn: "Consolidating BTC, xyz:NVDA, xyz:TSLA, xyz:GOLD, and xyz:CL right before big moves.",
    watchOut: "Starts OFF by default — rare, selective setups, so test on 1h or 15m for more trades.",
  },
];

const TOUR_STEPS = [
  {
    step: 1,
    title: "Pick an Asset & Strategy",
    body: "Choose any Crypto, US Stock (xyz:*), or Metal/Commodity and pick one of the 5 strategies. Read the plain-English Strategy Card right below to see what market conditions it likes.",
  },
  {
    step: 2,
    title: "Run the Historical Test",
    body: "Click 'Run Backtest'. The engine automatically splits past candles chronologically into Train (50%), Validation (25%), and Out-of-Sample Test (25%) — with realistic fees, slippage, and zero look-ahead cheating.",
  },
  {
    step: 3,
    title: "Read the Verdict & Toggle On/Off",
    body: "Focus on the Out-of-Sample (OOS) verdict card. If a strategy shows positive profit, Profit Factor >= 1.2, and low drawdown across several assets, use the one-click toggle to enable it for live/paper trading.",
  },
];

const FAQ_ITEMS = [
  {
    q: "What do Train (50%), Validation (25%), and Out-of-Sample Test (25%) mean?",
    a: "We split the historical candles in strict chronological order. 'Out-of-Sample Test' is the most recent 25% of history that the strategy has never been tuned on — it is the closest honest approximation of how the strategy behaves on unseen future data.",
  },
  {
    q: "What numbers tell me a strategy is actually good?",
    a: "Look at the Out-of-Sample card: Net Return > 0% (after fees), Profit Factor >= 1.25 (total $ won divided by total $ lost), Max Drawdown well under 5%, and at least 5–10+ trades so it isn't just one lucky win.",
  },
  {
    q: "Why did my backtest show 0 trades?",
    a: "Some strategies (like Volatility Squeeze or Trend Pullback) are selective and wait for specific market conditions. Try switching the timeframe to 15m or 1h, or test a more volatile asset like BTC, SOL, or xyz:NVDA.",
  },
  {
    q: "If a backtest is green, does it guarantee live profit?",
    a: "No. Backtesting filters out clearly broken ideas and shows how a strategy behaves across past regimes, but markets change. Always test on 3–5 different assets and let Paper Trading validate it before ever considering Live mode.",
  },
  {
    q: "How do I turn a new strategy ON (or OFF) after testing it?",
    a: "New research strategies (Trend Pullback and Volatility Squeeze) start OFF by default so they never affect your active paper account. Once you like a strategy's test results, click the 'Enable for Live/Paper' button right in the Strategy Card or in Settings → Strategies.",
  },
];

function fmtUsd(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "$0.00";
  const sign = v < 0 ? "-" : "";
  return `${sign}$${Math.abs(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function fmtPct(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "0.00%";
  return `${v >= 0 ? "+" : ""}${v.toFixed(2)}%`;
}

function computeVerdict(m: BacktestMetrics | undefined) {
  if (!m || m.num_trades < 3) {
    return {
      level: "insufficient" as const,
      title: "Not Enough Trades to Judge",
      summary:
        "Fewer than 3 trades occurred in the Out-of-Sample window. Try switching to 15m or 1h, or test a more active symbol like BTC, SOL, or xyz:NVDA.",
    };
  }
  if (m.net_profit_usd > 0 && m.profit_factor >= 1.2 && m.max_drawdown_pct < 5.0) {
    return {
      level: "promising" as const,
      title: "Promising Out-of-Sample Result",
      summary: `Positive net return (${fmtPct(m.return_pct)}) after fees with Profit Factor ${m.profit_factor.toFixed(2)} and controlled drawdown (${m.max_drawdown_pct.toFixed(2)}%). Test on 2–3 more symbols before enabling.`,
    };
  }
  if (m.net_profit_usd > 0) {
    return {
      level: "mixed" as const,
      title: "Marginal / Mixed Result",
      summary: `Slightly profitable (${fmtPct(m.return_pct)}), but Profit Factor (${m.profit_factor.toFixed(2)}) or Drawdown (${m.max_drawdown_pct.toFixed(2)}%) leaves thin margin after real-world slippage.`,
    };
  }
  return {
    level: "weak" as const,
    title: "Losing Out-of-Sample — Keep OFF for This Market",
    summary: `Net return was ${fmtPct(m.return_pct)} after fees and slippage (PF ${m.profit_factor.toFixed(2)}). Do not enable this strategy based on this run alone.`,
  };
}

function MetricRow({
  label,
  value,
  tip,
  valueClass = "text-slate-200",
}: {
  label: string;
  value: string;
  tip: string;
  valueClass?: string;
}) {
  return (
    <div className="flex items-center justify-between gap-2 py-1 border-b border-slate-800/60 last:border-b-0">
      <span className="text-slate-400 inline-flex items-center gap-1" title={tip}>
        {label}
        <HelpCircle className="w-3 h-3 text-slate-600 hover:text-sky-400 cursor-help shrink-0" />
      </span>
      <span className={`font-semibold mono ${valueClass}`}>{value}</span>
    </div>
  );
}

export function BacktestingPanel({
  symbol,
  onSymbolChange,
  strategy,
  onStrategyChange,
  interval,
  onIntervalChange,
  onRunBacktest,
  running,
  result,
  savedRuns,
  availableSymbols,
  strategiesStatus,
  onToggleStrategy,
}: BacktestingPanelProps) {
  const [showTour, setShowTour] = useState(true);
  const [activeTourStep, setActiveTourStep] = useState(1);
  const [openFaqIdx, setOpenFaqIdx] = useState<number | null>(0);
  const [toggling, setToggling] = useState(false);

  const selectedMeta = useMemo(
    () => STRATEGY_CATALOG.find((s) => s.id === strategy) ?? STRATEGY_CATALOG[0]!,
    [strategy]
  );

  const strategyStatus = useMemo(
    () => strategiesStatus.find((s) => s.strategy_name === strategy),
    [strategiesStatus, strategy]
  );
  const isStrategyEnabled = strategyStatus?.enabled ?? false;

  const groupedSymbols = useMemo(() => {
    const fallback: BacktestSymbolOption[] = [
      { symbol: "BTC", asset_class: "CRYPTO" },
      { symbol: "ETH", asset_class: "CRYPTO" },
      { symbol: "SOL", asset_class: "CRYPTO" },
      { symbol: "xyz:NVDA", asset_class: "EQUITY_PERP" },
      { symbol: "xyz:TSLA", asset_class: "EQUITY_PERP" },
      { symbol: "xyz:AAPL", asset_class: "EQUITY_PERP" },
      { symbol: "PAXG", asset_class: "GOLD" },
      { symbol: "xyz:GOLD", asset_class: "GOLD" },
    ];
    const source = availableSymbols.length > 0 ? availableSymbols : fallback;
    const map = new Map<string, BacktestSymbolOption>();
    for (const item of source) {
      if (!map.has(item.symbol)) map.set(item.symbol, item);
    }
    if (!map.has(symbol)) {
      map.set(symbol, { symbol, asset_class: "CRYPTO" });
    }
    const all = Array.from(map.values());
    return {
      CRYPTO: all.filter((i) => i.asset_class === "CRYPTO").sort((a, b) => a.symbol.localeCompare(b.symbol)),
      EQUITY_PERP: all.filter((i) => i.asset_class === "EQUITY_PERP").sort((a, b) => a.symbol.localeCompare(b.symbol)),
      GOLD: all.filter((i) => i.asset_class === "GOLD").sort((a, b) => a.symbol.localeCompare(b.symbol)),
    };
  }, [availableSymbols, symbol]);

  const quickPicks = ["BTC", "ETH", "SOL", "xyz:NVDA", "xyz:TSLA", "xyz:GOLD", "PAXG"];

  const verdict = result ? computeVerdict(result.out_of_sample_test_metrics) : null;

  const handleToggleCurrent = async () => {
    setToggling(true);
    try {
      await onToggleStrategy(strategy, !isStrategyEnabled);
    } finally {
      setToggling(false);
    }
  };

  return (
    <div className="space-y-5">
      {/* Header + Re-open Tour Button */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-base font-semibold text-white">Strategy Backtesting Lab</h2>
          <p className="text-xs text-slate-400">
            Test any strategy on real historical candles with fees &amp; slippage before turning it on for live/paper trading.
          </p>
        </div>
        {!showTour && (
          <button
            type="button"
            onClick={() => {
              setShowTour(true);
              setActiveTourStep(1);
            }}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-xs text-sky-300 border border-slate-700"
          >
            <Sparkles className="w-3.5 h-3.5" />
            Show Guided Tour
          </button>
        )}
      </div>

      {/* Interactive 3-Step Guided Tour Bubbles */}
      {showTour && (
        <div className="rounded-xl border border-sky-500/30 bg-sky-950/20 p-4 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-xs font-semibold text-sky-300">
              <Sparkles className="w-4 h-4" />
              Quick 3-Step Backtesting Tour
            </div>
            <button
              type="button"
              onClick={() => setShowTour(false)}
              className="text-slate-400 hover:text-white p-0.5"
              title="Hide tour"
            >
              <X className="w-4 h-4" />
            </button>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-3 gap-2.5">
            {TOUR_STEPS.map((t) => {
              const isActive = activeTourStep === t.step;
              return (
                <button
                  key={t.step}
                  type="button"
                  onClick={() => setActiveTourStep(t.step)}
                  className={`text-left rounded-lg p-3 border transition ${
                    isActive
                      ? "bg-sky-500/15 border-sky-400/60 text-white"
                      : "bg-slate-900/60 border-slate-800 text-slate-400 hover:border-slate-700"
                  }`}
                >
                  <div className="flex items-center gap-2 mb-1">
                    <span
                      className={`w-5 h-5 rounded-full text-[11px] font-bold inline-flex items-center justify-center ${
                        isActive ? "bg-sky-500 text-slate-950" : "bg-slate-800 text-slate-300"
                      }`}
                    >
                      {t.step}
                    </span>
                    <span className="text-xs font-semibold">{t.title}</span>
                  </div>
                  <p className="text-[11px] leading-relaxed text-slate-300">{t.body}</p>
                </button>
              );
            })}
          </div>
        </div>
      )}

      {/* Controls + Live Strategy Info Card */}
      <div className="rounded-xl border border-slate-800 bg-[#101722] p-5 space-y-4">
        <div className="flex flex-wrap items-end gap-4">
          {/* Grouped Symbol Picker (preserves xyz: casing!) */}
          <div>
            <label className="block text-xs text-slate-400 mb-1">1. Market / Asset</label>
            <select
              value={symbol}
              onChange={(e) => onSymbolChange(e.target.value)}
              className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white mono min-w-[140px]"
            >
              {groupedSymbols.CRYPTO.length > 0 && (
                <optgroup label="Crypto Perpetuals">
                  {groupedSymbols.CRYPTO.map((s) => (
                    <option key={s.symbol} value={s.symbol}>
                      {displaySymbol(s.symbol)}
                    </option>
                  ))}
                </optgroup>
              )}
              {groupedSymbols.EQUITY_PERP.length > 0 && (
                <optgroup label="US Stocks & Index (HIP-3)">
                  {groupedSymbols.EQUITY_PERP.map((s) => (
                    <option key={s.symbol} value={s.symbol}>
                      {displaySymbol(s.symbol)}
                    </option>
                  ))}
                </optgroup>
              )}
              {groupedSymbols.GOLD.length > 0 && (
                <optgroup label="Metals & Commodities">
                  {groupedSymbols.GOLD.map((s) => (
                    <option key={s.symbol} value={s.symbol}>
                      {displaySymbol(s.symbol)}
                    </option>
                  ))}
                </optgroup>
              )}
            </select>
          </div>

          {/* Strategy Picker */}
          <div>
            <label className="block text-xs text-slate-400 mb-1">2. Strategy</label>
            <select
              value={strategy}
              onChange={(e) => onStrategyChange(e.target.value)}
              className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white min-w-[210px]"
            >
              {STRATEGY_CATALOG.map((s) => {
                const st = strategiesStatus.find((x) => x.strategy_name === s.id);
                const tag = st ? (st.enabled ? " [ON]" : " [OFF]") : "";
                return (
                  <option key={s.id} value={s.id}>
                    {s.label}
                    {tag}
                  </option>
                );
              })}
            </select>
          </div>

          {/* Timeframe Picker */}
          <div>
            <label className="block text-xs text-slate-400 mb-1">3. Candle Interval</label>
            <select
              value={interval}
              onChange={(e) => onIntervalChange(e.target.value)}
              className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white"
            >
              <option value="15m">15m (More trades)</option>
              <option value="1h">1h (Recommended)</option>
              <option value="4h">4h (Swing)</option>
              <option value="1d">1D (Daily)</option>
            </select>
          </div>

          <button
            type="button"
            disabled={running}
            onClick={() => {
              setActiveTourStep(3);
              void onRunBacktest();
            }}
            className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-sky-600 hover:bg-sky-500 disabled:opacity-50 text-sm font-medium text-white transition"
          >
            <Play className="w-4 h-4" />
            {running ? "Running Backtest..." : "Run Out-of-Sample Backtest"}
          </button>
        </div>

        {/* Quick-Pick Asset Pills */}
        <div className="flex flex-wrap items-center gap-1.5 pt-1">
          <span className="text-[11px] text-slate-500 mr-1">Quick pick:</span>
          {quickPicks.map((sym) => (
            <button
              key={sym}
              type="button"
              onClick={() => onSymbolChange(sym)}
              className={`px-2 py-0.5 rounded text-xs mono transition ${
                sym === symbol
                  ? "bg-sky-600 text-white font-semibold"
                  : "bg-slate-800/80 text-slate-300 hover:bg-slate-700"
              }`}
            >
              {displaySymbol(sym)}
            </button>
          ))}
        </div>

        {/* Live Strategy Explainer Card + Direct On/Off Toggle */}
        <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-4 flex flex-col md:flex-row md:items-start justify-between gap-4">
          <div className="space-y-1.5 text-xs max-w-3xl">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-semibold text-white text-sm">{selectedMeta.label}</span>
              <span
                className={`px-2 py-0.5 rounded-full text-[10px] font-semibold ${
                  isStrategyEnabled
                    ? "bg-emerald-500/15 text-emerald-400 border border-emerald-500/30"
                    : "bg-slate-800 text-slate-400 border border-slate-700"
                }`}
              >
                {isStrategyEnabled ? "ACTIVE in Live/Paper Pipeline" : "OFF in Live/Paper (Test Only)"}
              </span>
            </div>
            <p className="text-slate-300">{selectedMeta.howItWorks}</p>
            <div className="flex flex-wrap gap-x-6 gap-y-1 text-[11px] pt-1">
              <span className="text-emerald-400/90">
                <strong>Best in:</strong> {selectedMeta.bestIn}
              </span>
              <span className="text-amber-300/90">
                <strong>Watch out:</strong> {selectedMeta.watchOut}
              </span>
            </div>
          </div>

          <button
            type="button"
            disabled={toggling}
            onClick={handleToggleCurrent}
            className={`shrink-0 inline-flex items-center gap-2 px-3 py-2 rounded-lg text-xs font-semibold border transition ${
              isStrategyEnabled
                ? "bg-emerald-500/15 border-emerald-500/40 text-emerald-300 hover:bg-emerald-500/25"
                : "bg-slate-800 border-slate-700 text-slate-200 hover:bg-slate-700"
            }`}
          >
            {isStrategyEnabled ? <ToggleRight className="w-4 h-4" /> : <ToggleLeft className="w-4 h-4" />}
            {toggling
              ? "Updating..."
              : isStrategyEnabled
                ? "Turn OFF in Pipeline"
                : "Enable for Live/Paper"}
          </button>
        </div>
      </div>

      {/* Results + Plain-English Verdict */}
      {result && verdict && (
        <div className="rounded-xl border border-slate-800 bg-[#101722] p-5 space-y-4">
          {/* Verdict Banner */}
          <div
            className={`rounded-lg border p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3 ${
              verdict.level === "promising"
                ? "bg-emerald-500/10 border-emerald-500/40 text-emerald-200"
                : verdict.level === "mixed"
                  ? "bg-amber-500/10 border-amber-500/40 text-amber-200"
                  : verdict.level === "weak"
                    ? "bg-rose-500/10 border-rose-500/40 text-rose-200"
                    : "bg-slate-800/70 border-slate-700 text-slate-200"
            }`}
          >
            <div className="flex items-start gap-2.5">
              {verdict.level === "promising" ? (
                <CheckCircle2 className="w-5 h-5 text-emerald-400 shrink-0 mt-0.5" />
              ) : verdict.level === "insufficient" ? (
                <Info className="w-5 h-5 text-sky-400 shrink-0 mt-0.5" />
              ) : (
                <AlertTriangle className="w-5 h-5 text-amber-400 shrink-0 mt-0.5" />
              )}
              <div className="space-y-0.5">
                <div className="text-sm font-bold">{verdict.title}</div>
                <p className="text-xs opacity-90">{verdict.summary}</p>
              </div>
            </div>

            {verdict.level === "promising" && !isStrategyEnabled && (
              <button
                type="button"
                disabled={toggling}
                onClick={handleToggleCurrent}
                className="shrink-0 px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-xs font-semibold text-white"
              >
                Enable {selectedMeta.label}
              </button>
            )}
          </div>

          <div className="text-[11px] text-slate-400">{result.methodology_note}</div>

          {/* 3-Slice Cards (OOS Highlighted) */}
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            {[
              { title: "Train (50%)", subtitle: "Earliest half of history", m: result.train_metrics as BacktestMetrics, highlight: false },
              { title: "Validation (25%)", subtitle: "Middle check slice", m: result.validation_metrics as BacktestMetrics, highlight: false },
              { title: "Out-of-Sample Test (25%)", subtitle: "Most recent unseen data — judge here", m: result.out_of_sample_test_metrics as BacktestMetrics, highlight: true },
            ].map(({ title, subtitle, m, highlight }) => (
              <div
                key={title}
                className={`rounded-lg p-4 text-xs border ${
                  highlight
                    ? "bg-sky-950/25 border-sky-500/50"
                    : "bg-slate-950/70 border-slate-800"
                }`}
              >
                <div className="mb-2.5">
                  <div className={`font-bold ${highlight ? "text-sky-300" : "text-slate-200"}`}>{title}</div>
                  <div className="text-[11px] text-slate-500">{subtitle}</div>
                </div>
                <MetricRow
                  label="Net Return"
                  value={`${fmtPct(m.return_pct)} (${fmtUsd(m.net_profit_usd)})`}
                  tip="Total profit or loss after trading fees, slippage, and funding."
                  valueClass={m.net_profit_usd >= 0 ? "text-emerald-400" : "text-rose-400"}
                />
                <MetricRow
                  label="Max Drawdown"
                  value={`${m.max_drawdown_pct}%`}
                  tip="Largest peak-to-trough drop during this test window. Lower is safer (your bot locks out at 5%)."
                  valueClass={m.max_drawdown_pct < 5 ? "text-slate-200" : "text-rose-400"}
                />
                <MetricRow
                  label="Trades / Win Rate"
                  value={`${m.num_trades} (${m.win_rate_pct}%)`}
                  tip="Number of completed trades and % that closed in profit. At 2:1 R:R, >38% win rate is profitable."
                />
                <MetricRow
                  label="Profit Factor"
                  value={String(m.profit_factor)}
                  tip="Gross profit divided by gross loss. Above 1.0 is profitable; >= 1.3 is solid."
                  valueClass={m.profit_factor >= 1.2 ? "text-emerald-400" : m.profit_factor >= 1.0 ? "text-amber-300" : "text-rose-400"}
                />
                <MetricRow
                  label="Sharpe / Sortino"
                  value={`${m.sharpe_ratio} / ${m.sortino_ratio}`}
                  tip="Risk-adjusted return. Higher means smoother equity growth per unit of volatility."
                />
                <MetricRow
                  label="Expectancy / Trade"
                  value={fmtUsd(m.expectancy_usd)}
                  tip="Average net dollar profit or loss expected per trade."
                  valueClass={m.expectancy_usd >= 0 ? "text-emerald-400" : "text-rose-400"}
                />
                <MetricRow
                  label="Fees + Funding"
                  value={`${fmtUsd(m.total_fees_usd)} / ${fmtUsd(m.total_funding_usd)}`}
                  tip="Estimated exchange taker fees and perpetual funding paid over this test."
                  valueClass="text-slate-400"
                />
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Saved Backtest Runs */}
      <div className="rounded-xl border border-slate-800 bg-[#101722] p-5">
        <h3 className="text-sm font-semibold text-white mb-3">Saved Backtest Runs ({savedRuns.length})</h3>
        <div className="space-y-2 text-xs mono">
          {savedRuns.length === 0 ? (
            <p className="text-slate-500 font-sans">
              No backtests run yet. Pick a market &amp; strategy above and click &quot;Run Out-of-Sample Backtest&quot;.
            </p>
          ) : (
            savedRuns.map((b) => {
              const ret = Number(b.test_metrics?.return_pct ?? 0);
              return (
                <div
                  key={b.run_uid}
                  className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 pb-2"
                >
                  <span className="text-slate-200">
                    <strong className="text-white">{displaySymbol(b.symbol)}</strong> · {b.strategy_name} ({b.interval})
                  </span>
                  <div className="flex items-center gap-3">
                    <span className={ret >= 0 ? "text-emerald-400" : "text-rose-400"}>
                      OOS: {fmtPct(ret)}
                    </span>
                    <span className="text-slate-400">DD: {b.test_metrics?.max_drawdown_pct ?? 0}%</span>
                    <span className="text-slate-400">Trades: {b.test_metrics?.num_trades ?? 0}</span>
                    <button
                      type="button"
                      onClick={() => {
                        onSymbolChange(b.symbol);
                        onStrategyChange(b.strategy_name);
                        onIntervalChange(b.interval);
                        void onRunBacktest({ symbol: b.symbol, strategy: b.strategy_name, interval: b.interval });
                      }}
                      className="px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-sky-300 font-sans text-[11px]"
                    >
                      Re-run
                    </button>
                  </div>
                </div>
              );
            })
          )}
        </div>
      </div>

      {/* Expandable Backtesting FAQ & Glossary */}
      <div className="rounded-xl border border-slate-800 bg-[#101722] p-5 space-y-3">
        <div className="flex items-center gap-2">
          <HelpCircle className="w-4 h-4 text-sky-400" />
          <h3 className="text-sm font-semibold text-white">Backtesting FAQ &amp; How to Read Results</h3>
        </div>
        <div className="divide-y divide-slate-800/80">
          {FAQ_ITEMS.map((item, idx) => {
            const isOpen = openFaqIdx === idx;
            return (
              <div key={item.q} className="py-2.5">
                <button
                  type="button"
                  onClick={() => setOpenFaqIdx(isOpen ? null : idx)}
                  className="w-full flex items-center justify-between gap-3 text-left text-xs font-medium text-slate-200 hover:text-sky-300"
                >
                  <span>{item.q}</span>
                  {isOpen ? (
                    <ChevronUp className="w-4 h-4 text-slate-500 shrink-0" />
                  ) : (
                    <ChevronDown className="w-4 h-4 text-slate-500 shrink-0" />
                  )}
                </button>
                {isOpen && <p className="mt-2 text-xs text-slate-400 leading-relaxed">{item.a}</p>}
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
