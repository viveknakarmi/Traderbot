"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  CandlestickSeries,
  ColorType,
  HistogramSeries,
  LineStyle,
  createChart,
  createSeriesMarkers,
  type CandlestickData,
  type HistogramData,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type ISeriesMarkersPluginApi,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { Activity, Eye, EyeOff, RefreshCw, TrendingDown, TrendingUp } from "lucide-react";
import { apiRequest, displaySymbol, type ChartCandlePoint, type ChartDataResponse, type ChartPositionOverlay } from "@/lib/api";

const TIMEFRAMES = [
  { id: "1m", label: "1m" },
  { id: "5m", label: "5m" },
  { id: "15m", label: "15m" },
  { id: "1h", label: "1h" },
  { id: "4h", label: "4h" },
  { id: "1d", label: "1D" },
  { id: "1w", label: "1W" },
] as const;

type TimeframeId = (typeof TIMEFRAMES)[number]["id"];

export interface ChartSymbolOption {
  symbol: string;
  asset_class: string;
}

interface CandlestickChartProps {
  token: string;
  symbol: string;
  onSymbolChange: (symbol: string) => void;
  availableSymbols: ChartSymbolOption[];
}

function fmtPrice(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  if (Math.abs(v) >= 1000) {
    return `$${v.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  }
  if (Math.abs(v) >= 1) {
    return `$${v.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 4 })}`;
  }
  return `$${v.toLocaleString(undefined, { minimumFractionDigits: 4, maximumFractionDigits: 6 })}`;
}

function fmtUsd(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "$0.00";
  const sign = v < 0 ? "-" : "+";
  return `${sign}$${Math.abs(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function fmtCompact(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  if (v >= 1_000_000_000) return `$${(v / 1_000_000_000).toFixed(2)}B`;
  if (v >= 1_000_000) return `$${(v / 1_000_000).toFixed(2)}M`;
  if (v >= 1_000) return `$${(v / 1_000).toFixed(1)}K`;
  return `$${v.toFixed(0)}`;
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
    hour12: true,
  });
}

function snapToCandleTime(ts: number, candleTimes: number[]): UTCTimestamp | null {
  const first = candleTimes[0];
  const last = candleTimes[candleTimes.length - 1];
  if (first === undefined || last === undefined) return null;
  if (ts < first || ts > last + 86400 * 7) return null;
  let best = first;
  let bestDiff = Math.abs(ts - first);
  for (const t of candleTimes) {
    const diff = Math.abs(ts - t);
    if (diff < bestDiff) {
      bestDiff = diff;
      best = t;
    }
  }
  return best as UTCTimestamp;
}

export function CandlestickChart({
  token,
  symbol,
  onSymbolChange,
  availableSymbols,
}: CandlestickChartProps) {
  const [interval, setInterval] = useState<TimeframeId>("1h");
  const [showPositions, setShowPositions] = useState(true);
  const [data, setData] = useState<ChartDataResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [priceFlash, setPriceFlash] = useState<"up" | "down" | null>(null);
  const [hoveredCandle, setHoveredCandle] = useState<ChartCandlePoint | null>(null);
  const prevPriceRef = useRef<number | null>(null);

  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const candleSeriesRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const volumeSeriesRef = useRef<ISeriesApi<"Histogram"> | null>(null);
  const markersPluginRef = useRef<ISeriesMarkersPluginApi<Time> | null>(null);
  const priceLinesRef = useRef<IPriceLine[]>([]);
  const candlesMapRef = useRef<Map<number, ChartCandlePoint>>(new Map());
  const shouldFitRef = useRef(true);

  const groupedSymbols = useMemo(() => {
    const fallback: ChartSymbolOption[] = [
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
    const map = new Map<string, ChartSymbolOption>();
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
      OTHER: all
        .filter((i) => !["CRYPTO", "EQUITY_PERP", "GOLD"].includes(i.asset_class))
        .sort((a, b) => a.symbol.localeCompare(b.symbol)),
    };
  }, [availableSymbols, symbol]);

  const quickPicks = useMemo(() => {
    const preferred = ["BTC", "ETH", "SOL", "xyz:NVDA", "xyz:TSLA", "xyz:AAPL", "PAXG", "xyz:GOLD", "xyz:SILVER", "xyz:CL"];
    const present = new Set(availableSymbols.map((s) => s.symbol));
    const list = preferred.filter((p) => present.size === 0 || present.has(p));
    return list.length > 0 ? list.slice(0, 8) : ["BTC", "ETH", "SOL", "PAXG"];
  }, [availableSymbols]);

  const loadChart = useCallback(
    async (silent = false) => {
      if (!token) return;
      if (!silent) setLoading(true);
      try {
        const qs = new URLSearchParams({
          symbol,
          interval,
          limit: "200",
          live: "true",
        });
        const resp = await apiRequest<ChartDataResponse>(`/api/market-data/chart?${qs.toString()}`, { token });
        const nextPrice = resp.ticker.price ?? null;
        if (nextPrice !== null && prevPriceRef.current !== null && nextPrice !== prevPriceRef.current) {
          setPriceFlash(nextPrice > prevPriceRef.current ? "up" : "down");
          window.setTimeout(() => setPriceFlash(null), 650);
        }
        prevPriceRef.current = nextPrice;
        setData(resp);
        setError(null);
      } catch (err) {
        if (!silent) {
          setError(err instanceof Error ? err.message : "Failed to load candlestick data");
        }
      } finally {
        if (!silent) setLoading(false);
      }
    },
    [token, symbol, interval]
  );

  // Trigger fitContent when symbol or timeframe changes
  useEffect(() => {
    shouldFitRef.current = true;
    prevPriceRef.current = null;
    setHoveredCandle(null);
    void loadChart(false);
  }, [symbol, interval, loadChart]);

  // Live ticker & candle refresh every 5 seconds
  useEffect(() => {
    const id = window.setInterval(() => {
      void loadChart(true);
    }, 5000);
    return () => window.clearInterval(id);
  }, [loadChart]);

  // Initialize lightweight-charts instance once
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const chart = createChart(el, {
      layout: {
        background: { type: ColorType.Solid, color: "#0b1120" },
        textColor: "#94a3b8",
        fontSize: 12,
      },
      grid: {
        vertLines: { color: "rgba(51, 65, 85, 0.35)" },
        horzLines: { color: "rgba(51, 65, 85, 0.35)" },
      },
      crosshair: {
        vertLine: { color: "#64748b", labelBackgroundColor: "#1e293b" },
        horzLine: { color: "#64748b", labelBackgroundColor: "#1e293b" },
      },
      rightPriceScale: {
        borderColor: "#1e293b",
      },
      timeScale: {
        borderColor: "#1e293b",
        timeVisible: true,
        secondsVisible: false,
      },
      width: el.clientWidth || 800,
      height: 440,
    });

    const candleSeries = chart.addSeries(CandlestickSeries, {
      upColor: "#10b981",
      downColor: "#ef4444",
      borderUpColor: "#10b981",
      borderDownColor: "#ef4444",
      wickUpColor: "#10b981",
      wickDownColor: "#ef4444",
    });

    const volumeSeries = chart.addSeries(HistogramSeries, {
      priceFormat: { type: "volume" },
      priceScaleId: "volume",
    });
    chart.priceScale("volume").applyOptions({
      scaleMargins: { top: 0.8, bottom: 0 },
    });

    const markersPlugin = createSeriesMarkers(candleSeries, []);

    chart.subscribeCrosshairMove((param) => {
      if (!param.time || typeof param.time !== "number") {
        setHoveredCandle(null);
        return;
      }
      setHoveredCandle(candlesMapRef.current.get(param.time) ?? null);
    });

    const resizeObserver = new ResizeObserver((entries) => {
      const rect = entries[0]?.contentRect;
      if (rect && rect.width > 0) {
        chart.applyOptions({ width: Math.floor(rect.width) });
      }
    });
    resizeObserver.observe(el);

    chartRef.current = chart;
    candleSeriesRef.current = candleSeries;
    volumeSeriesRef.current = volumeSeries;
    markersPluginRef.current = markersPlugin;

    return () => {
      resizeObserver.disconnect();
      chart.remove();
      chartRef.current = null;
      candleSeriesRef.current = null;
      volumeSeriesRef.current = null;
      markersPluginRef.current = null;
      priceLinesRef.current = [];
    };
  }, []);

  // Push candles, volume, price lines, and historical markers into the chart
  useEffect(() => {
    const candleSeries = candleSeriesRef.current;
    const volumeSeries = volumeSeriesRef.current;
    const markersPlugin = markersPluginRef.current;
    const chart = chartRef.current;
    if (!candleSeries || !volumeSeries || !markersPlugin || !chart || !data) return;

    const sortedCandles = [...data.candles].sort((a, b) => a.time - b.time);
    const dedupedCandles: ChartCandlePoint[] = [];
    const seen = new Set<number>();
    for (const c of sortedCandles) {
      if (!seen.has(c.time)) {
        seen.add(c.time);
        dedupedCandles.push(c);
      }
    }

    const cmap = new Map<number, ChartCandlePoint>();
    for (const c of dedupedCandles) {
      cmap.set(c.time, c);
    }
    candlesMapRef.current = cmap;

    const candleData: CandlestickData<Time>[] = dedupedCandles.map((c) => ({
      time: c.time as UTCTimestamp,
      open: c.open,
      high: c.high,
      low: c.low,
      close: c.close,
    }));
    const volumeData: HistogramData<Time>[] = dedupedCandles.map((c) => ({
      time: c.time as UTCTimestamp,
      value: c.volume,
      color: c.close >= c.open ? "rgba(16, 185, 129, 0.28)" : "rgba(239, 68, 68, 0.28)",
    }));

    candleSeries.setData(candleData);
    volumeSeries.setData(volumeData);

    // Clear previous price lines
    for (const line of priceLinesRef.current) {
      candleSeries.removePriceLine(line);
    }
    priceLinesRef.current = [];

    if (showPositions && dedupedCandles.length > 0) {
      const candleTimes = dedupedCandles.map((c) => c.time);
      const markers: SeriesMarker<Time>[] = [];

      for (const pos of data.positions) {
        if (pos.status === "OPEN") {
          priceLinesRef.current.push(
            candleSeries.createPriceLine({
              price: pos.entry_price,
              color: "#38bdf8",
              lineWidth: 2,
              lineStyle: LineStyle.Solid,
              axisLabelVisible: true,
              title: `${pos.side} ENTRY`,
            }),
            candleSeries.createPriceLine({
              price: pos.take_profit,
              color: "#10b981",
              lineWidth: 1,
              lineStyle: LineStyle.Dashed,
              axisLabelVisible: true,
              title: "TP",
            }),
            candleSeries.createPriceLine({
              price: pos.stop_loss,
              color: "#ef4444",
              lineWidth: 1,
              lineStyle: LineStyle.Dashed,
              axisLabelVisible: true,
              title: "SL",
            })
          );
        }

        const openTime = snapToCandleTime(pos.opened_ts, candleTimes);
        if (openTime !== null) {
          const isLong = pos.side.toUpperCase() === "LONG";
          markers.push({
            time: openTime,
            position: isLong ? "belowBar" : "aboveBar",
            color: isLong ? "#10b981" : "#f43f5e",
            shape: isLong ? "arrowUp" : "arrowDown",
            text: `${pos.side} @ ${pos.entry_price.toFixed(2)}`,
          });
        }

        if (pos.status === "CLOSED" && pos.closed_ts !== null && pos.closed_ts !== undefined) {
          const closeTime = snapToCandleTime(pos.closed_ts, candleTimes);
          if (closeTime !== null) {
            const won = pos.realised_pnl >= 0;
            markers.push({
              time: closeTime,
              position: won ? "aboveBar" : "belowBar",
              color: won ? "#34d399" : "#fb7185",
              shape: "circle",
              text: `${pos.close_reason || "CLOSED"} (${fmtUsd(pos.realised_pnl)})`,
            });
          }
        }
      }

      markers.sort((a, b) => Number(a.time) - Number(b.time));
      markersPlugin.setMarkers(markers);
    } else {
      markersPlugin.setMarkers([]);
    }

    if (shouldFitRef.current && dedupedCandles.length > 0) {
      chart.timeScale().fitContent();
      shouldFitRef.current = false;
    }
  }, [data, showPositions]);

  const activeCandle = hoveredCandle ?? (data && data.candles.length > 0 ? data.candles[data.candles.length - 1] ?? null : null);
  const ticker = data?.ticker;
  const changePct = ticker?.change_pct ?? null;
  const isUp = (changePct ?? 0) >= 0;
  const openPositions = useMemo(
    () => (data?.positions ?? []).filter((p) => p.status === "OPEN"),
    [data]
  );

  return (
    <div className="space-y-4">
      {/* Live Ticker & Controls Header */}
      <div className="bg-slate-900 border border-slate-800 rounded-xl p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          {/* Symbol Selector + Live Price */}
          <div className="flex flex-wrap items-center gap-3">
            <select
              value={symbol}
              onChange={(e) => onSymbolChange(e.target.value)}
              className="bg-slate-950 border border-slate-700 rounded-lg px-3 py-2 text-sm font-semibold text-white focus:outline-none focus:border-blue-500"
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
              {groupedSymbols.OTHER.length > 0 && (
                <optgroup label="Other">
                  {groupedSymbols.OTHER.map((s) => (
                    <option key={s.symbol} value={s.symbol}>
                      {displaySymbol(s.symbol)}
                    </option>
                  ))}
                </optgroup>
              )}
            </select>

            <div className="flex items-baseline gap-2.5">
              <span
                className={`text-2xl font-bold font-mono transition-colors duration-300 ${
                  priceFlash === "up"
                    ? "text-emerald-300"
                    : priceFlash === "down"
                      ? "text-rose-400"
                      : isUp
                        ? "text-emerald-400"
                        : "text-rose-400"
                }`}
              >
                {fmtPrice(ticker?.price)}
              </span>
              {changePct !== null && (
                <span
                  className={`inline-flex items-center gap-1 px-2 py-0.5 rounded text-xs font-semibold font-mono ${
                    isUp ? "bg-emerald-500/15 text-emerald-400" : "bg-rose-500/15 text-rose-400"
                  }`}
                >
                  {isUp ? <TrendingUp className="w-3.5 h-3.5" /> : <TrendingDown className="w-3.5 h-3.5" />}
                  {changePct >= 0 ? "+" : ""}
                  {changePct.toFixed(2)}%
                </span>
              )}
              <span className="inline-flex items-center gap-1 text-[11px] text-emerald-400 bg-emerald-500/10 border border-emerald-500/30 px-2 py-0.5 rounded-full">
                <Activity className="w-3 h-3 animate-pulse" />
                LIVE · 5s
              </span>
            </div>
          </div>

          {/* Period Stats */}
          <div className="flex flex-wrap items-center gap-4 text-xs">
            <div>
              <span className="text-slate-500 block">Range High</span>
              <span className="font-mono text-slate-200">{fmtPrice(ticker?.period_high)}</span>
            </div>
            <div>
              <span className="text-slate-500 block">Range Low</span>
              <span className="font-mono text-slate-200">{fmtPrice(ticker?.period_low)}</span>
            </div>
            <div>
              <span className="text-slate-500 block">24h Vol</span>
              <span className="font-mono text-slate-200">{fmtCompact(ticker?.volume_24h)}</span>
            </div>
            <div>
              <span className="text-slate-500 block">Funding</span>
              <span className="font-mono text-slate-200">
                {ticker?.funding_rate !== null && ticker?.funding_rate !== undefined
                  ? `${(ticker.funding_rate * 100).toFixed(4)}%`
                  : "—"}
              </span>
            </div>
          </div>
        </div>

        {/* Quick-Pick Symbols + Timeframe Selector */}
        <div className="flex flex-wrap items-center justify-between gap-3 pt-2 border-t border-slate-800">
          <div className="flex flex-wrap items-center gap-1.5">
            {quickPicks.map((sym) => (
              <button
                key={sym}
                type="button"
                onClick={() => onSymbolChange(sym)}
                className={`px-2.5 py-1 rounded text-xs font-mono transition ${
                  sym === symbol
                    ? "bg-blue-600 text-white font-semibold"
                    : "bg-slate-800/80 text-slate-300 hover:bg-slate-700"
                }`}
              >
                {displaySymbol(sym)}
              </button>
            ))}
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {TIMEFRAMES.map((tf) => (
              <button
                key={tf.id}
                type="button"
                onClick={() => setInterval(tf.id)}
                className={`px-2.5 py-1 rounded text-xs font-semibold transition ${
                  interval === tf.id
                    ? "bg-emerald-600 text-white"
                    : "bg-slate-800 text-slate-300 hover:bg-slate-700"
                }`}
              >
                {tf.label}
              </button>
            ))}
            <button
              type="button"
              onClick={() => setShowPositions((v) => !v)}
              className={`ml-1 inline-flex items-center gap-1 px-2.5 py-1 rounded text-xs border transition ${
                showPositions
                  ? "bg-blue-500/15 border-blue-500/40 text-blue-300"
                  : "bg-slate-800 border-slate-700 text-slate-400"
              }`}
              title="Toggle Entry / SL / TP lines and trade markers"
            >
              {showPositions ? <Eye className="w-3.5 h-3.5" /> : <EyeOff className="w-3.5 h-3.5" />}
              Positions
            </button>
            <button
              type="button"
              onClick={() => void loadChart(false)}
              disabled={loading}
              className="p-1.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-300 disabled:opacity-50"
              title="Refresh candles"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} />
            </button>
          </div>
        </div>
      </div>

      {/* Candlestick Chart Container */}
      <div className="relative bg-[#0b1120] border border-slate-800 rounded-xl overflow-hidden">
        {/* OHLCV Hover Legend */}
        <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2 border-b border-slate-800/80 text-xs font-mono">
          <div className="flex flex-wrap items-center gap-3">
            <span className="font-semibold text-white">
              {displaySymbol(symbol)} · {interval.toUpperCase()}
            </span>
            {activeCandle && (
              <>
                <span className="text-slate-400">
                  O <span className="text-slate-200">{fmtPrice(activeCandle.open)}</span>
                </span>
                <span className="text-slate-400">
                  H <span className="text-emerald-400">{fmtPrice(activeCandle.high)}</span>
                </span>
                <span className="text-slate-400">
                  L <span className="text-rose-400">{fmtPrice(activeCandle.low)}</span>
                </span>
                <span className="text-slate-400">
                  C{" "}
                  <span className={activeCandle.close >= activeCandle.open ? "text-emerald-400" : "text-rose-400"}>
                    {fmtPrice(activeCandle.close)}
                  </span>
                </span>
                <span className="text-slate-400">
                  Vol <span className="text-slate-200">{activeCandle.volume.toLocaleString(undefined, { maximumFractionDigits: 2 })}</span>
                </span>
              </>
            )}
          </div>
          {openPositions.length > 0 && showPositions && (
            <div className="flex items-center gap-3 text-[11px]">
              <span className="text-sky-400">━ Entry</span>
              <span className="text-emerald-400">┄ Take-Profit</span>
              <span className="text-rose-400">┄ Stop-Loss</span>
            </div>
          )}
        </div>

        {error && (
          <div className="px-4 py-2 bg-rose-950/60 border-b border-rose-800/60 text-xs text-rose-300">
            {error}
          </div>
        )}

        <div ref={containerRef} className="w-full h-[440px]" />
      </div>

      {/* Open & Historical Positions for this Symbol */}
      <div className="bg-slate-900 border border-slate-800 rounded-xl p-4">
        <div className="flex items-center justify-between mb-3">
          <h3 className="text-sm font-semibold text-white">
            Position History for <span className="font-mono text-blue-400">{displaySymbol(symbol)}</span> ({data?.positions.length ?? 0})
          </h3>
          <span className="text-xs text-slate-400">
            Open positions show live Entry / SL / TP lines; closed trades show markers on the candles.
          </span>
        </div>
        {!data || data.positions.length === 0 ? (
          <p className="text-xs text-slate-500">
            No open or historical trades recorded for {displaySymbol(symbol)} yet.
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-xs text-left">
              <thead className="text-slate-400 border-b border-slate-800">
                <tr>
                  <th className="py-2 pr-3">Status</th>
                  <th className="py-2 pr-3">Side</th>
                  <th className="py-2 pr-3">Entry</th>
                  <th className="py-2 pr-3">Current / Exit</th>
                  <th className="py-2 pr-3">SL / TP</th>
                  <th className="py-2 pr-3">PnL</th>
                  <th className="py-2 pr-3">Opened</th>
                  <th className="py-2">Closed / Reason</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70 font-mono">
                {data.positions.map((pos: ChartPositionOverlay) => {
                  const pnl = pos.status === "OPEN" ? pos.unrealised_pnl : pos.realised_pnl;
                  return (
                    <tr key={pos.position_uid} className="hover:bg-slate-800/40">
                      <td className="py-2 pr-3">
                        <span
                          className={`px-2 py-0.5 rounded text-[11px] font-sans font-semibold ${
                            pos.status === "OPEN"
                              ? "bg-blue-500/20 text-blue-300"
                              : "bg-slate-800 text-slate-300"
                          }`}
                        >
                          {pos.status}
                        </span>
                      </td>
                      <td
                        className={`py-2 pr-3 font-semibold ${
                          pos.side === "LONG" ? "text-emerald-400" : "text-rose-400"
                        }`}
                      >
                        {pos.side}
                      </td>
                      <td className="py-2 pr-3 text-slate-200">{fmtPrice(pos.entry_price)}</td>
                      <td className="py-2 pr-3 text-slate-200">{fmtPrice(pos.current_price)}</td>
                      <td className="py-2 pr-3 text-slate-400">
                        <span className="text-rose-400">{fmtPrice(pos.stop_loss)}</span>
                        {" / "}
                        <span className="text-emerald-400">{fmtPrice(pos.take_profit)}</span>
                      </td>
                      <td className={`py-2 pr-3 font-semibold ${pnl >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                        {fmtUsd(pnl)}
                      </td>
                      <td className="py-2 pr-3 font-sans text-slate-400">{fmtLocal(pos.opened_at)}</td>
                      <td className="py-2 font-sans text-slate-400">
                        {pos.closed_at ? `${fmtLocal(pos.closed_at)} (${pos.close_reason || "CLOSED"})` : "Active"}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
