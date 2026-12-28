"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  Activity,
  AlertOctagon,
  BarChart3,
  BookOpen,
  Bot,
  Brain,
  Database,
  FileText,
  GitBranch,
  Layers,
  Lock,
  Play,
  RefreshCw,
  Settings as SettingsIcon,
  ShieldAlert,
  TrendingUp,
} from "lucide-react";
import {
  Area,
  AreaChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { apiRequest, displaySymbol } from "@/lib/api";
import { BacktestingPanel } from "@/components/BacktestingPanel";
import { CandlestickChart } from "@/components/CandlestickChart";
import { ShadowIntelligencePanel } from "@/components/ShadowIntelligencePanel";

type TabId =
  | "overview"
  | "charts"
  | "agents"
  | "intelligence"
  | "pipeline"
  | "positions"
  | "performance"
  | "backtesting"
  | "audit"
  | "settings"
  | "help";

const PIPELINE_STAGES = [
  "RESEARCHED",
  "RISK_VALIDATED",
  "DEBATED",
  "ALLOCATED",
  "FINAL_RISK_APPROVED",
  "EXECUTING",
  "COMPLETED",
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

function fmtLocalTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const hasTz = /[zZ]|[+-]\d{2}:\d{2}$/.test(iso);
  const d = new Date(hasTz ? iso : `${iso}Z`);
  if (Number.isNaN(d.getTime())) return String(iso);
  return d.toLocaleString("en-AU", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: true,
  });
}

const AGENT_ROLES: Record<string, string> = {
  BOSS: "Fund Manager — Supervises the team & runs scheduled scans",
  HUNTER: "Crypto Scout — Watches 10 major cryptocurrencies for setups",
  ORACLE: "Stock Scout — Watches US stock perpetuals on Hyperliquid HIP-3 (NVDA, TSLA, AAPL, MSFT, etc.)",
  MINER: "Commodities Scout — Watches gold, silver, oil & metals (PAXG, GOLD, SILVER, CL)",
  GUARD: "Math Skeptic — Checks fees, slippage & expected profit",
  JUDGE: "Debate Referee — Runs a Bull vs. Bear courtroom debate",
  BANKER: "Money Manager — Sizes each bet safely (max 0.25% risk)",
  SNIPER: "Order Executor — Places orders only after all checks pass",
  SCRIBE: "Record Keeper — Saves audit history & writes reports",
};

function describeAgentPlainEnglish(ag: any): string {
  const name = ag.agent_name;
  const out = ag.output_preview || {};
  if (ag.status === "IDLE") {
    if (["GUARD", "JUDGE", "BANKER", "SNIPER"].includes(name)) {
      return "Standing by — waiting for a scout (HUNTER/MINER) to find a trade setup worth reviewing.";
    }
    if (name === "SCRIBE") {
      return "Quietly recording all events in the background. Use Performance → Generate Report to view summaries.";
    }
    return "Has not run yet. Click 'Run Pipeline' or turn on Auto-Pilot.";
  }
  if (name === "BOSS") {
    if (out.blocked) return `Paused trading because: ${out.reason || "safety lock active"}.`;
    const total = out.proposals_total ?? 0;
    const exec = out.executed ?? 0;
    const rej = out.rejected ?? 0;
    return total === 0
      ? "Completed a full market scan. No strong setups were found this cycle, so the team stayed safely in cash."
      : `Completed a full cycle: ${total} setup(s) found — ${exec} traded, ${rej} rejected by safety checks.`;
  }
  if (name === "HUNTER" || name === "ORACLE" || name === "MINER") {
    const symLabel = displaySymbol(ag.symbol) || "markets";
    if (ag.status === "SKIPPED" && name === "ORACLE") {
      return "Waiting for stock perpetual sync — click 'Sync' to load Hyperliquid HIP-3 stocks (NVDA, TSLA, AAPL).";
    }
    if (ag.last_task === "generate_proposal") {
      return `Found a potential setup on ${displaySymbol(ag.symbol) || "an asset"} and sent it to GUARD for independent risk math.`;
    }
    if (out.signals_found === 0) {
      return `Scanned ${symLabel} — prices are in a normal range with no strong breakout or extreme right now.`;
    }
    return `Finished scanning ${symLabel}.`;
  }
  if (name === "GUARD") {
    if (ag.status === "REJECTED") return `Blocked ${displaySymbol(ag.symbol) || "a trade"}: ${out.reason || "risk/reward or expected profit was too weak."}`;
    return `Validated ${displaySymbol(ag.symbol) || "a trade"} math (R:R ${out.risk_reward_ratio ?? "—"}, positive expected value after fees).`;
  }
  if (name === "JUDGE") {
    const verdict = out?.adjudicator?.verdict;
    if (ag.status === "REJECTED" || verdict === "KILL") {
      return `Killed ${displaySymbol(ag.symbol) || "a trade"} after the Bull vs. Bear debate found too much downside risk.`;
    }
    return `Approved ${displaySymbol(ag.symbol) || "a trade"} after the Bull argument beat the Bear risks.`;
  }
  if (name === "BANKER") {
    if (ag.status === "REJECTED") return `Declined allocation for ${displaySymbol(ag.symbol) || "a trade"}: ${out.reason || "exceeds safe sizing limits."}`;
    return `Sized ${displaySymbol(ag.symbol) || "a trade"} safely (max risk ${fmtUsd(out.risk_amount_usd)}, leverage ${out.effective_leverage ?? 1}x).`;
  }
  if (name === "SNIPER") {
    if (ag.status === "ERROR" || ag.status === "REJECTED") return `Blocked execution on ${displaySymbol(ag.symbol) || "a trade"}: ${ag.error_message || "safety check failed."}`;
    return `Executed ${out.mode || "PAPER"} order on ${displaySymbol(ag.symbol) || "a trade"} at ${out.fill_price ?? "market price"}.`;
  }
  return ag.error_message || "Active and operating normally.";
}

export default function TradingTerminalPage() {
  const [token, setToken] = useState<string | null>(null);
  const [username, setUsername] = useState("admin");
  const [password, setPassword] = useState("");
  const [authError, setAuthError] = useState<string | null>(null);

  // 2-step MFA login & Invite Passkey state
  const [mfaPendingToken, setMfaPendingToken] = useState<string | null>(null);
  const [mfaCodeInput, setMfaCodeInput] = useState("");
  const [setupTokenFromUrl, setSetupTokenFromUrl] = useState<string | null>(null);
  const [newPasskeyInput, setNewPasskeyInput] = useState("");
  const [meInfo, setMeInfo] = useState<any>(null);
  const [mfaSetupData, setMfaSetupData] = useState<any>(null);
  const [mfaEnableCode, setMfaEnableCode] = useState("");
  const [recoveryCodes, setRecoveryCodes] = useState<string[] | null>(null);
  const [inviteUsername, setInviteUsername] = useState("");
  const [inviteRole, setInviteRole] = useState<"member" | "owner">("member");
  const [createdInviteUrl, setCreatedInviteUrl] = useState<string | null>(null);
  const [usersList, setUsersList] = useState<any[]>([]);

  const [tab, setTab] = useState<TabId>("overview");
  const [chartSymbol, setChartSymbol] = useState<string>("BTC");
  const [loading, setLoading] = useState(false);
  const [banner, setBanner] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  // Dashboard state
  const [overview, setOverview] = useState<any>(null);
  const [agents, setAgents] = useState<any[]>([]);
  const [proposals, setProposals] = useState<any[]>([]);
  const [positions, setPositions] = useState<any[]>([]);
  const [performance, setPerformance] = useState<any>(null);
  const [backtests, setBacktests] = useState<any[]>([]);
  const [auditEvents, setAuditEvents] = useState<any[]>([]);
  const [settingsData, setSettingsData] = useState<any>(null);
  const [reports, setReports] = useState<any[]>([]);
  const [marketWatch, setMarketWatch] = useState<any[]>([]);
  const [autopilot, setAutopilot] = useState<any>(null);

  // BYOK Gemini key state (never pre-populated from server)
  const [geminiKeyInput, setGeminiKeyInput] = useState("");
  const [geminiTestResult, setGeminiTestResult] = useState<string | null>(null);

  // Backtest form
  const [btSymbol, setBtSymbol] = useState("BTC");
  const [btStrategy, setBtStrategy] = useState("trend_following");
  const [btInterval, setBtInterval] = useState("1h");
  const [btResult, setBtResult] = useState<any>(null);
  const [btRunning, setBtRunning] = useState(false);

  // Audit filter
  const [auditActor, setAuditActor] = useState("");
  const [auditSymbol, setAuditSymbol] = useState("");

  // Trade Pipeline filter & sort
  const [pipeStateFilter, setPipeStateFilter] = useState<string>("ALL");
  const [pipeStreamFilter, setPipeStreamFilter] = useState<string>("ALL");
  const [pipeSymbolFilter, setPipeSymbolFilter] = useState<string>("ALL");
  const [pipeStrategyFilter, setPipeStrategyFilter] = useState<string>("ALL");
  const [pipeSortBy, setPipeSortBy] = useState<string>("NEWEST");
  const [posStreamFilter, setPosStreamFilter] = useState<string>("ALL");
  const [activeStream, setActiveStream] = useState<"stream_a_rules" | "stream_b_ai">("stream_a_rules");

  useEffect(() => {
    if (typeof window !== "undefined") {
      const saved = localStorage.getItem("tf_token");
      if (saved) setToken(saved);
      const params = new URLSearchParams(window.location.search);
      const st = params.get("setup_token");
      if (st) setSetupTokenFromUrl(st);
    }
  }, []);

  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    setAuthError(null);
    try {
      const res = await apiRequest<any>("/api/auth/login", {
        method: "POST",
        body: { username, password },
      });
      if (res.mfa_required && res.mfa_token) {
        setMfaPendingToken(res.mfa_token);
        setMfaCodeInput("");
        return;
      }
      localStorage.setItem("tf_token", res.access_token);
      setToken(res.access_token);
    } catch (err: any) {
      setAuthError(err.message || "Authentication failed");
    }
  };

  const handleVerifyMfaLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!mfaPendingToken) return;
    setAuthError(null);
    try {
      const res = await apiRequest<{ access_token: string }>("/api/auth/login/mfa", {
        method: "POST",
        body: { mfa_token: mfaPendingToken, code: mfaCodeInput.trim() },
      });
      localStorage.setItem("tf_token", res.access_token);
      setMfaPendingToken(null);
      setMfaCodeInput("");
      setToken(res.access_token);
    } catch (err: any) {
      setAuthError(err.message || "Invalid MFA code");
    }
  };

  const handleActivatePasskey = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!setupTokenFromUrl) return;
    setAuthError(null);
    try {
      const res = await apiRequest<{ access_token: string }>("/api/auth/setup-passkey", {
        method: "POST",
        body: { token: setupTokenFromUrl, passkey: newPasskeyInput },
      });
      localStorage.setItem("tf_token", res.access_token);
      setSetupTokenFromUrl(null);
      setNewPasskeyInput("");
      if (typeof window !== "undefined") {
        window.history.replaceState({}, "", "/");
      }
      setToken(res.access_token);
    } catch (err: any) {
      setAuthError(err.message || "Passkey activation failed");
    }
  };

  const handleLogout = async () => {
    if (token) {
      try {
        await apiRequest("/api/auth/logout", { method: "POST", token });
      } catch {
        // proceed with local sign-out even if token already expired
      }
    }
    localStorage.removeItem("tf_token");
    setToken(null);
  };

  const refreshAll = useCallback(async () => {
    if (!token) return;
    setLoading(true);
    setErrorMsg(null);
    try {
      const [ov, ag, pr, pos, perf, bts, aud, setg, reps, mw, ap, me] = await Promise.all([
        apiRequest<any>(`/api/overview?stream=${activeStream}`, { token }),
        apiRequest<any>("/api/agents/status", { token }),
        apiRequest<any>("/api/proposals?limit=150", { token }),
        apiRequest<any>("/api/positions", { token }),
        apiRequest<any>(`/api/performance?stream=${activeStream}`, { token }),
        apiRequest<any>("/api/backtests", { token }),
        apiRequest<any>(
          `/api/audit-log?limit=100${auditActor ? `&actor=${auditActor}` : ""}${auditSymbol ? `&symbol=${auditSymbol}` : ""}`,
          { token }
        ),
        apiRequest<any>("/api/settings", { token }),
        apiRequest<any>("/api/reports", { token }),
        apiRequest<any>("/api/market-data/watch?interval=1h", { token }),
        apiRequest<any>("/api/controls/autopilot", { token }),
        apiRequest<any>("/api/auth/me", { token }),
      ]);
      setOverview(ov);
      setAgents(ag.agents || []);
      setProposals(pr.proposals || []);
      setPositions(pos.positions || []);
      setPerformance(perf);
      setBacktests(bts.backtests || []);
      setAuditEvents(aud.events || []);
      setSettingsData(setg);
      setReports(reps.reports || []);
      setMarketWatch(mw.items || []);
      setAutopilot(ap);
      setMeInfo(me);
      if (me?.role === "owner") {
        apiRequest<any>("/api/users", { token })
          .then((u) => setUsersList(u.users || []))
          .catch(() => {});
      }
    } catch (err: any) {
      if (String(err.message).toLowerCase().includes("token")) {
        handleLogout();
      } else {
        setErrorMsg(err.message || "Failed to load dashboard data");
      }
    } finally {
      setLoading(false);
    }
  }, [token, auditActor, auditSymbol, activeStream]);

  useEffect(() => {
    if (token) {
      refreshAll();
    }
  }, [token, refreshAll]);

  useEffect(() => {
    if (!token || !autopilot?.enabled) return;
    const id = setInterval(() => {
      refreshAll();
    }, 30000);
    return () => clearInterval(id);
  }, [token, autopilot?.enabled, refreshAll]);

  const handleToggleAutopilot = async () => {
    if (!token) return;
    const nextEnabled = !autopilot?.enabled;
    try {
      const res = await apiRequest<any>("/api/controls/autopilot", {
        method: "POST",
        token,
        body: { enabled: nextEnabled, sync_interval_seconds: 60, pipeline_interval_seconds: 900 },
      });
      setAutopilot(res);
      setBanner(
        nextEnabled
          ? "Auto-Pilot ENABLED: syncing live Hyperliquid prices every 60s and running the 9-agent pipeline every 15m (PAPER mode)."
          : "Auto-Pilot DISABLED: manual mode active."
      );
      await refreshAll();
    } catch (err: any) {
      setErrorMsg(err.message);
    }
  };

  const handleSyncMarketData = async () => {
    if (!token) return;
    setBanner("Syncing Hyperliquid market metadata, snapshots, and 1h candles...");
    setErrorMsg(null);
    try {
      const meta = await apiRequest<any>("/api/market-data/sync", { method: "POST", token });
      await apiRequest<any>("/api/market-data/sync-candles", {
        method: "POST",
        token,
        body: { symbols: [], interval: "1h", lookback_bars: 200 },
      });
      setBanner(
        `Synced ${meta.total_instruments} instruments (${meta.snapshots_saved} snapshots). Equities: ${meta.equity_perps?.length || 0}, Gold: ${meta.gold_instruments?.join(", ") || "None"}`
      );
      await refreshAll();
    } catch (err: any) {
      setErrorMsg(err.message);
      setBanner(null);
    }
  };

  const handleRunPipeline = async () => {
    if (!token) return;
    setBanner("Starting 9-agent decision pipeline in the background...");
    setErrorMsg(null);
    try {
      const res = await apiRequest<any>("/api/pipeline/run", {
        method: "POST",
        token,
        body: { interval: "1h" },
      });
      if (res.status === "STARTED") {
        const marketCount = marketWatch.length || 34;
        setBanner(`9-agent pipeline is running in the background (scanning ${marketCount} markets with AI). Refreshing automatically in ~15–30s...`);
        setTimeout(() => { refreshAll(); }, 12000);
        setTimeout(() => { refreshAll(); }, 28000);
      } else {
        setBanner(
          `Pipeline ${res.status}: ${res.proposals_total ?? 0} proposals, ${res.executed ?? 0} executed, ${res.rejected ?? 0} rejected.`
        );
        await refreshAll();
      }
    } catch (err: any) {
      setErrorMsg(err.message);
      setBanner(null);
    }
  };

  const handleToggleKillSwitch = async () => {
    if (!token || !overview) return;
    const nextActive = !overview.controls.kill_switch_active;
    try {
      await apiRequest("/api/controls/kill-switch", {
        method: "POST",
        token,
        body: { active: nextActive, reason: nextActive ? "Owner emergency stop" : "Owner cleared kill switch" },
      });
      setBanner(nextActive ? "EMERGENCY KILL SWITCH ACTIVATED — All trading halted." : "Kill switch deactivated.");
      await refreshAll();
    } catch (err: any) {
      setErrorMsg(err.message);
    }
  };

  const handleRunBacktest = async (override?: { symbol?: string; strategy?: string; interval?: string }) => {
    if (!token) return;
    const sym = override?.symbol ?? btSymbol;
    const strat = override?.strategy ?? btStrategy;
    const iv = override?.interval ?? btInterval;
    setBtRunning(true);
    setBanner(`Running out-of-sample backtest: ${strat} on ${sym} (${iv})...`);
    setErrorMsg(null);
    try {
      const res = await apiRequest<any>("/api/backtests/run", {
        method: "POST",
        token,
        body: { symbol: sym, strategy_name: strat, interval: iv, initial_equity: 10000 },
      });
      setBtResult(res);
      setBanner(`Backtest completed (${res.run_uid}). Out-of-sample return: ${res.out_of_sample_test_metrics.return_pct}%`);
      await refreshAll();
    } catch (err: any) {
      setErrorMsg(err.message);
      setBanner(null);
    } finally {
      setBtRunning(false);
    }
  };

  const handleToggleStrategy = async (name: string, enabled: boolean) => {
    if (!token) return;
    try {
      await apiRequest(`/api/settings/strategies/${name}`, {
        method: "PUT",
        token,
        body: { enabled },
      });
      await refreshAll();
    } catch (err: any) {
      setErrorMsg(err.message);
    }
  };

  const handleGenerateReport = async (reportType: "DAILY" | "WEEKLY" | "MONTHLY") => {
    if (!token) return;
    try {
      await apiRequest(`/api/reports/generate?report_type=${reportType}`, { method: "POST", token });
      setBanner(`SCRIBE generated ${reportType} report.`);
      await refreshAll();
    } catch (err: any) {
      setErrorMsg(err.message);
    }
  };

  const handleExportTaxCsv = async () => {
    if (!token) return;
    setErrorMsg(null);
    try {
      const base = process.env.NEXT_PUBLIC_API_URL || "";
      const resp = await fetch(`${base}/api/reports/tax-csv`, {
        headers: { Authorization: `Bearer ${token}`, "X-Requested-With": "XMLHttpRequest" },
      });
      if (!resp.ok) throw new Error(`Export failed (HTTP ${resp.status})`);
      const blob = await resp.blob();
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `trading_fund_tax_${new Date().toISOString().slice(0, 10)}.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(url);
      setBanner("Downloaded closed-trades Tax CSV report.");
    } catch (err: any) {
      setErrorMsg(err.message || "Failed to export Tax CSV");
    }
  };

  const handleResetLockouts = async () => {
    if (!token) return;
    try {
      await apiRequest("/api/controls/reset-lockouts", { method: "POST", token });
      setBanner("Owner reset active risk lockouts.");
      await refreshAll();
    } catch (err: any) {
      setErrorMsg(err.message);
    }
  };

  const handleClosePosition = async (positionUid: string) => {
    if (!token) return;
    try {
      await apiRequest(`/api/positions/${positionUid}/close`, {
        method: "POST",
        token,
        body: { reason: "OWNER_MANUAL_CLOSE" },
      });
      setBanner(`Closed position ${positionUid}.`);
      await refreshAll();
    } catch (err: any) {
      setErrorMsg(err.message);
    }
  };

  const handleTestGeminiKey = async () => {
    if (!token || !geminiKeyInput.trim()) return;
    setGeminiTestResult("Testing key against live Gemini models...");
    setErrorMsg(null);
    try {
      const res = await apiRequest<any>("/api/settings/test-gemini-key", {
        method: "POST",
        token,
        body: { api_key: geminiKeyInput.trim() },
      });
      setGeminiTestResult(`Valid! Discovered ${res.models_discovered} Flash models. Top: ${(res.top_models || []).slice(0, 3).join(", ")}`);
    } catch (err: any) {
      setGeminiTestResult(null);
      setErrorMsg(err.message);
    }
  };

  const handleSaveGeminiKey = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!token || !geminiKeyInput.trim()) return;
    setErrorMsg(null);
    try {
      await apiRequest("/api/settings/gemini-key", {
        method: "POST",
        token,
        body: { api_key: geminiKeyInput.trim() },
      });
      setGeminiKeyInput("");
      setBanner("Gemini API key encrypted (AES-256-GCM) and saved at rest. Agents will use Gemini Flash with automatic local Ollama fallback.");
      await refreshAll();
    } catch (err: any) {
      setErrorMsg(err.message);
    }
  };

  const handleRemoveGeminiKey = async () => {
    if (!token) return;
    try {
      await apiRequest("/api/settings/gemini-key", { method: "DELETE", token });
      setGeminiTestResult(null);
      setBanner("Stored Gemini API key removed.");
      await refreshAll();
    } catch (err: any) {
      setErrorMsg(err.message);
    }
  };

  const handleStartMfaSetup = async () => {
    if (!token) return;
    setErrorMsg(null);
    setRecoveryCodes(null);
    try {
      const res = await apiRequest<any>("/api/auth/mfa/setup", { method: "POST", token });
      setMfaSetupData(res);
    } catch (err: any) {
      setErrorMsg(err.message);
    }
  };

  const handleConfirmMfaEnable = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!token || !mfaEnableCode.trim()) return;
    setErrorMsg(null);
    try {
      const res = await apiRequest<any>("/api/auth/mfa/enable", {
        method: "POST",
        token,
        body: { code: mfaEnableCode.trim() },
      });
      setRecoveryCodes(res.recovery_codes || []);
      setMfaSetupData(null);
      setMfaEnableCode("");
      setBanner("QR TOTP MFA enabled! Save your 8 one-time recovery codes safely.");
      await refreshAll();
    } catch (err: any) {
      setErrorMsg(err.message);
    }
  };

  const handleInviteUser = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!token || !inviteUsername.trim()) return;
    setErrorMsg(null);
    try {
      const res = await apiRequest<any>("/api/users/invite", {
        method: "POST",
        token,
        body: { username: inviteUsername.trim(), role: inviteRole },
      });
      const origin = typeof window !== "undefined" ? window.location.origin : "";
      setCreatedInviteUrl(`${origin}${res.invite_path}`);
      setInviteUsername("");
      setBanner(`One-time passkey invite created for '${res.username}' (expires in 48h).`);
      await refreshAll();
    } catch (err: any) {
      setErrorMsg(err.message);
    }
  };

  if (!token) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-[#090d14] p-4">
        <div className="w-full max-w-md rounded-xl border border-slate-800 bg-[#101722] p-8 shadow-2xl">
          <div className="flex items-center gap-3 mb-6">
            <div className="p-2.5 rounded-lg bg-sky-500/10 border border-sky-500/30 text-sky-400">
              <Lock className="w-6 h-6" />
            </div>
            <div>
              <h1 className="text-lg font-semibold text-white">AI Multi-Agent Trading Fund</h1>
              <p className="text-xs text-slate-400">Protected Owner Terminal — Paper Mode Default</p>
            </div>
          </div>
          {setupTokenFromUrl ? (
            <form onSubmit={handleActivatePasskey} autoComplete="off" className="space-y-4">
              <div className="rounded-lg bg-sky-500/10 border border-sky-500/30 p-3 text-xs text-sky-300">
                You have a one-time passkey invite link. Choose a strong passkey (8+ chars) to activate your account.
              </div>
              <div>
                <label className="block text-xs uppercase tracking-wider text-slate-400 mb-1">New Passkey</label>
                <input
                  type="password"
                  autoComplete="new-password"
                  value={newPasskeyInput}
                  onChange={(e) => setNewPasskeyInput(e.target.value)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:border-sky-500 focus:outline-none"
                />
              </div>
              {authError && (
                <div className="rounded-lg bg-red-500/10 border border-red-500/30 p-3 text-xs text-red-400">
                  {authError}
                </div>
              )}
              <button
                type="submit"
                className="w-full rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-medium py-2.5 text-sm transition"
              >
                Activate Passkey &amp; Sign In
              </button>
            </form>
          ) : mfaPendingToken ? (
            <form onSubmit={handleVerifyMfaLogin} autoComplete="off" className="space-y-4">
              <div className="rounded-lg bg-sky-500/10 border border-sky-500/30 p-3 text-xs text-sky-300">
                Enter the 6-digit code from your Authenticator app (or one of your one-time recovery codes).
              </div>
              <div>
                <label className="block text-xs uppercase tracking-wider text-slate-400 mb-1">Authenticator / Recovery Code</label>
                <input
                  type="text"
                  autoComplete="one-time-code"
                  placeholder="123456"
                  value={mfaCodeInput}
                  onChange={(e) => setMfaCodeInput(e.target.value)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white mono focus:border-sky-500 focus:outline-none"
                />
              </div>
              {authError && (
                <div className="rounded-lg bg-red-500/10 border border-red-500/30 p-3 text-xs text-red-400">
                  {authError}
                </div>
              )}
              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={() => { setMfaPendingToken(null); setAuthError(null); }}
                  className="px-4 rounded-lg bg-slate-800 hover:bg-slate-700 text-xs text-slate-300"
                >
                  Back
                </button>
                <button
                  type="submit"
                  className="flex-1 rounded-lg bg-sky-600 hover:bg-sky-500 text-white font-medium py-2.5 text-sm transition"
                >
                  Verify MFA Code
                </button>
              </div>
            </form>
          ) : (
            <form onSubmit={handleLogin} className="space-y-4">
              <div>
                <label className="block text-xs uppercase tracking-wider text-slate-400 mb-1">Username</label>
                <input
                  type="text"
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:border-sky-500 focus:outline-none"
                />
              </div>
              <div>
                <label className="block text-xs uppercase tracking-wider text-slate-400 mb-1">Password / Passkey</label>
                <input
                  type="password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:border-sky-500 focus:outline-none"
                />
              </div>
              {authError && (
                <div className="rounded-lg bg-red-500/10 border border-red-500/30 p-3 text-xs text-red-400">
                  {authError}
                </div>
              )}
              <button
                type="submit"
                className="w-full rounded-lg bg-sky-600 hover:bg-sky-500 text-white font-medium py-2.5 text-sm transition"
              >
                Authenticate Terminal
              </button>
            </form>
          )}
        </div>
      </div>
    );
  }

  const acct = overview?.account;
  const ctrl = overview?.controls;

  const openChartForSymbol = (sym: string) => {
    setChartSymbol(sym);
    setTab("charts");
  };

  const navItems: { id: TabId; label: string; icon: React.ReactNode }[] = [
    { id: "overview", label: "Overview", icon: <Activity className="w-4 h-4" /> },
    { id: "charts", label: "Charts", icon: <BarChart3 className="w-4 h-4" /> },
    { id: "agents", label: "Agents (9)", icon: <Bot className="w-4 h-4" /> },
    { id: "intelligence", label: "AI Intelligence", icon: <Brain className="w-4 h-4" /> },
    { id: "pipeline", label: "Trade Pipeline", icon: <GitBranch className="w-4 h-4" /> },
    { id: "positions", label: "Positions", icon: <Layers className="w-4 h-4" /> },
    { id: "performance", label: "Performance", icon: <TrendingUp className="w-4 h-4" /> },
    { id: "backtesting", label: "Backtesting", icon: <BarChart3 className="w-4 h-4" /> },
    { id: "audit", label: "Audit Log", icon: <FileText className="w-4 h-4" /> },
    { id: "settings", label: "Settings", icon: <SettingsIcon className="w-4 h-4" /> },
    { id: "help", label: "Help / Guide", icon: <BookOpen className="w-4 h-4" /> },
  ];

  return (
    <div className="min-h-screen flex flex-col bg-[#090d14] text-slate-200">
      {/* Top Bar */}
      <header className="border-b border-slate-800 bg-[#0d131f] px-3 sm:px-6 py-2.5 sm:py-3 flex flex-col lg:flex-row lg:items-center lg:justify-between gap-2.5">
        <div className="flex items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1.5 sm:gap-2.5">
            <div className="flex items-center gap-1.5">
              <ShieldAlert className="w-5 h-5 text-sky-400 shrink-0" />
              <span className="font-semibold tracking-tight text-sm sm:text-base text-white">AI TRADING FUND</span>
            </div>
            <span
              className={`px-2 py-0.5 rounded text-[10px] sm:text-[11px] font-bold mono border ${
                ctrl?.trading_mode === "LIVE"
                  ? "bg-red-500/20 text-red-400 border-red-500/40"
                  : ctrl?.trading_mode === "TESTNET"
                  ? "bg-amber-500/20 text-amber-300 border-amber-500/40"
                  : "bg-emerald-500/15 text-emerald-400 border-emerald-500/30"
              }`}
            >
              {ctrl?.trading_mode || "PAPER"}
            </span>
            <span
              className={`px-2 py-0.5 rounded text-[10px] sm:text-[11px] mono ${
                overview?.system_health?.healthy ? "bg-emerald-500/10 text-emerald-400" : "bg-red-500/20 text-red-400"
              }`}
            >
              {overview?.system_health?.healthy ? "HEALTHY" : "HALTED"}
            </span>
          </div>
          <div className="flex items-center gap-1.5 lg:hidden">
            <button
              onClick={refreshAll}
              disabled={loading}
              className="p-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-300"
              title="Refresh"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} />
            </button>
            <button
              onClick={handleLogout}
              className="px-2 py-1 rounded-lg bg-slate-900 hover:bg-slate-800 border border-slate-700 text-[11px] text-slate-400"
            >
              Sign Out
            </button>
          </div>
        </div>

        <div className="grid grid-cols-2 sm:flex sm:flex-wrap items-center gap-1.5 sm:gap-2">
          <button
            onClick={handleSyncMarketData}
            className="flex items-center justify-center gap-1.5 px-2.5 sm:px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 border border-slate-700 text-xs font-medium text-slate-200 transition"
          >
            <Database className="w-3.5 h-3.5 text-sky-400 shrink-0" /> <span>Sync</span>
          </button>
          <button
            onClick={handleRunPipeline}
            className="flex items-center justify-center gap-1.5 px-2.5 sm:px-3 py-1.5 rounded-lg bg-sky-600 hover:bg-sky-500 text-xs font-medium text-white transition"
          >
            <Play className="w-3.5 h-3.5 shrink-0" /> <span>Run Pipeline</span>
          </button>
          <button
            onClick={handleToggleAutopilot}
            className={`flex items-center justify-center gap-1.5 px-2.5 sm:px-3 py-1.5 rounded-lg text-xs font-bold transition border ${
              autopilot?.enabled
                ? "bg-emerald-600/20 text-emerald-300 border-emerald-500/50"
                : "bg-slate-800 hover:bg-slate-700 text-slate-300 border-slate-700"
            }`}
            title="Automatically sync live prices every 60s and run the 9-agent paper pipeline every 15m"
          >
            <Activity className={`w-3.5 h-3.5 shrink-0 ${autopilot?.enabled ? "animate-pulse text-emerald-400" : ""}`} />
            <span>{autopilot?.enabled ? "AUTO: ON" : "AUTO: OFF"}</span>
          </button>
          <button
            onClick={handleToggleKillSwitch}
            className={`flex items-center justify-center gap-1.5 px-2.5 sm:px-3 py-1.5 rounded-lg text-xs font-bold transition border ${
              ctrl?.kill_switch_active
                ? "bg-red-600 text-white border-red-400 animate-pulse"
                : "bg-red-950/60 hover:bg-red-900/80 text-red-300 border-red-800"
            }`}
          >
            <AlertOctagon className="w-3.5 h-3.5 shrink-0" />
            <span>{ctrl?.kill_switch_active ? "KILLED" : "KILL SWITCH"}</span>
          </button>
          <div className="hidden lg:flex items-center gap-2">
            <button
              onClick={refreshAll}
              disabled={loading}
              className="p-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-300"
              title="Refresh"
            >
              <RefreshCw className={`w-4 h-4 ${loading ? "animate-spin" : ""}`} />
            </button>
            <button
              onClick={handleLogout}
              className="px-2.5 py-1.5 rounded-lg bg-slate-900 hover:bg-slate-800 border border-slate-700 text-xs text-slate-400"
            >
              Sign Out
            </button>
          </div>
        </div>
      </header>

      {/* Navigation */}
      <nav className="border-b border-slate-800 bg-[#0b101a] px-2 sm:px-6 flex items-center gap-1 overflow-x-auto no-scrollbar">
        {navItems.map((item) => (
          <button
            key={item.id}
            onClick={() => setTab(item.id)}
            className={`flex items-center gap-1.5 sm:gap-2 px-3 sm:px-4 py-2.5 sm:py-3 text-xs font-medium border-b-2 transition whitespace-nowrap shrink-0 ${
              tab === item.id
                ? "border-sky-400 text-sky-400 bg-sky-500/5"
                : "border-transparent text-slate-400 hover:text-slate-200"
            }`}
          >
            {item.icon}
            {item.label}
          </button>
        ))}
      </nav>

      {/* Status Banners */}
      <div className="px-3 sm:px-6 pt-3 sm:pt-4 space-y-2">
        {banner && (
          <div className="rounded-lg bg-sky-500/10 border border-sky-500/30 px-3 sm:px-4 py-2.5 text-xs text-sky-300">
            {banner}
          </div>
        )}
        {errorMsg && (
          <div className="rounded-lg bg-red-500/10 border border-red-500/30 px-3 sm:px-4 py-2.5 text-xs text-red-400">
            Error: {errorMsg}
          </div>
        )}
      </div>

      {/* Main Content */}
      <main className="flex-1 p-3 sm:p-6 max-w-[1600px] w-full mx-auto space-y-5 sm:space-y-6">
        {/* TAB 1: OVERVIEW */}
        {tab === "overview" && (
          <div className="space-y-6">
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-[#101722] px-4 py-3">
              <div className="flex items-center gap-2">
                <span className="text-xs font-semibold uppercase tracking-wider text-slate-400">Active Ledger:</span>
                <div className="inline-flex rounded-lg border border-slate-700 bg-slate-950 p-0.5">
                  <button
                    type="button"
                    onClick={() => setActiveStream("stream_a_rules")}
                    className={`px-3 py-1 rounded-md text-xs font-semibold transition ${
                      activeStream === "stream_a_rules"
                        ? "bg-sky-600 text-white"
                        : "text-slate-400 hover:text-slate-200"
                    }`}
                  >
                    Stream A (Control)
                  </button>
                  <button
                    type="button"
                    onClick={() => setActiveStream("stream_b_ai")}
                    className={`px-3 py-1 rounded-md text-xs font-semibold transition ${
                      activeStream === "stream_b_ai"
                        ? "bg-violet-600 text-white"
                        : "text-slate-400 hover:text-slate-200"
                    }`}
                  >
                    Stream B (AI)
                  </button>
                </div>
              </div>
              <span className="text-xs text-slate-400">
                {activeStream === "stream_b_ai"
                  ? "Viewing isolated $10,000 Paper Account for Stream B (Autonomous AI Discovery)."
                  : "Viewing isolated $10,000 Paper Account for Stream A (Rule-Based Control)."}
              </span>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 sm:gap-4">
              <MetricCard label="Account Equity" value={fmtUsd(acct?.equity)} sub={`Peak: ${fmtUsd(acct?.peak_equity)}`} />
              <MetricCard label="Available Balance" value={fmtUsd(acct?.available_balance)} sub={`Margin Used: ${fmtUsd(acct?.margin_used)}`} />
              <MetricCard
                label="Realised PnL"
                value={fmtUsd(acct?.realised_pnl)}
                positive={(acct?.realised_pnl ?? 0) >= 0}
                sub={`Unrealised: ${fmtUsd(acct?.unrealised_pnl)}`}
              />
              <MetricCard
                label="Drawdown"
                value={`${(acct?.drawdown_pct ?? 0).toFixed(2)}%`}
                positive={(acct?.drawdown_pct ?? 0) < 2.0}
                sub={`Daily: ${fmtPct(acct?.daily_pnl_pct)} | Weekly: ${fmtPct(acct?.weekly_pnl_pct)}`}
              />
              <MetricCard
                label="Current Exposure"
                value={fmtUsd(acct?.total_notional_usd)}
                sub={`${(acct?.exposure_pct ?? 0).toFixed(1)}% of equity`}
              />
              <MetricCard
                label="Open Risk"
                value={`${(acct?.total_open_risk_pct ?? 0).toFixed(2)}%`}
                sub={`Open Positions: ${acct?.open_positions_count ?? 0} / 3`}
              />
              <MetricCard
                label="Paper Observation"
                value={`${overview?.live_eligibility?.observation_days_elapsed ?? 0} / ${overview?.live_eligibility?.required_observation_days ?? 14}d`}
                sub={`Trades: ${overview?.live_eligibility?.paper_trades_completed ?? 0} / ${overview?.live_eligibility?.required_paper_trades ?? 30}`}
              />
              <MetricCard
                label="Risk Lockouts"
                value={
                  ctrl?.drawdown_lockout || ctrl?.daily_loss_lockout || ctrl?.weekly_loss_lockout
                    ? "LOCKED"
                    : "CLEAR"
                }
                positive={!(ctrl?.drawdown_lockout || ctrl?.daily_loss_lockout || ctrl?.weekly_loss_lockout)}
                sub={
                  ctrl?.kill_switch_active
                    ? "Kill Switch ON"
                    : ctrl?.drawdown_lockout
                      ? "Max Drawdown Limit"
                      : ctrl?.daily_loss_lockout
                        ? "Daily Loss Limit Breached"
                        : ctrl?.weekly_loss_lockout
                          ? "Weekly Loss Limit Breached"
                          : "Trading Permitted"
                }
              />
            </div>

            {/* Live Market Watch */}
            <div className="rounded-xl border border-slate-800 bg-[#101722] overflow-x-auto">
              <div className="px-5 py-3.5 border-b border-slate-800 flex items-center justify-between">
                <div>
                  <h2 className="text-sm font-semibold text-white">Live Market Watch (What Agents Are Seeing)</h2>
                  <p className="text-[11px] text-slate-400">
                    Real-time Hyperliquid prices & 1h indicators. Click &quot;Sync Hyperliquid&quot; to refresh.
                  </p>
                </div>
                <span className="text-[11px] mono text-slate-400">{marketWatch.length} tracked</span>
              </div>
              <table className="w-full min-w-[700px] text-left text-xs">
                <thead className="border-b border-slate-800 text-slate-400 uppercase bg-slate-950/50">
                  <tr>
                    <th className="p-3">Asset</th>
                    <th className="p-3">Class</th>
                    <th className="p-3">Live Price</th>
                    <th className="p-3">24h Move</th>
                    <th className="p-3">Trend (EMA)</th>
                    <th className="p-3">RSI (14)</th>
                    <th className="p-3">Funding</th>
                    <th className="p-3">Orderbook</th>
                    <th className="p-3">Data Status</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70 mono">
                  {marketWatch.length === 0 ? (
                    <tr>
                      <td colSpan={9} className="p-5 text-center text-slate-500">
                        No market data synced yet. Click &quot;Sync Hyperliquid&quot; in the top bar.
                      </td>
                    </tr>
                  ) : (
                    marketWatch.map((m) => (
                      <tr key={m.symbol} className="hover:bg-slate-900/50">
                        <td className="p-3 font-bold text-white">
                          <button
                            type="button"
                            onClick={() => openChartForSymbol(m.symbol)}
                            className="hover:text-sky-400 underline decoration-slate-700 hover:decoration-sky-400 underline-offset-2 transition"
                            title={`Open ${displaySymbol(m.symbol)} candlestick chart`}
                          >
                            {displaySymbol(m.symbol)}
                          </button>
                        </td>
                        <td className="p-3 text-slate-400">{m.asset_class}</td>
                        <td className="p-3 text-white font-semibold">
                          {m.mid_price ? `$${Number(m.mid_price).toLocaleString(undefined, { maximumFractionDigits: 4 })}` : "—"}
                        </td>
                        <td
                          className={`p-3 font-semibold ${
                            m.change_24h_pct === null || m.change_24h_pct === undefined
                              ? "text-slate-500"
                              : m.change_24h_pct >= 0
                              ? "text-emerald-400"
                              : "text-red-400"
                          }`}
                        >
                          {m.change_24h_pct !== null && m.change_24h_pct !== undefined ? fmtPct(m.change_24h_pct) : "—"}
                        </td>
                        <td className="p-3">
                          <span
                            className={`px-2 py-0.5 rounded text-[10px] font-bold border ${
                              m.trend === "UPTREND"
                                ? "bg-emerald-500/15 text-emerald-400 border-emerald-500/30"
                                : m.trend === "DOWNTREND"
                                ? "bg-red-500/15 text-red-400 border-red-500/30"
                                : "bg-slate-800 text-slate-300 border-slate-700"
                            }`}
                          >
                            {m.trend}
                          </span>
                        </td>
                        <td
                          className={`p-3 ${
                            m.rsi_14 === null || m.rsi_14 === undefined
                              ? "text-slate-500"
                              : m.rsi_14 <= 30
                              ? "text-emerald-400 font-bold"
                              : m.rsi_14 >= 70
                              ? "text-red-400 font-bold"
                              : "text-slate-300"
                          }`}
                        >
                          {m.rsi_14 !== null && m.rsi_14 !== undefined ? m.rsi_14 : "—"}
                        </td>
                        <td className="p-3 text-slate-300">
                          {m.funding_rate !== null && m.funding_rate !== undefined
                            ? `${(m.funding_rate * 100).toFixed(4)}%`
                            : "—"}
                        </td>
                        <td className="p-3 text-slate-300">
                          {m.orderbook_imbalance !== null && m.orderbook_imbalance !== undefined
                            ? `${m.orderbook_imbalance >= 0 ? "+" : ""}${(m.orderbook_imbalance * 100).toFixed(0)}%`
                            : "—"}
                        </td>
                        <td className="p-3">
                          <span
                            className={`px-2 py-0.5 rounded text-[10px] font-bold border ${
                              m.is_stale
                                ? "bg-amber-500/15 text-amber-300 border-amber-500/30"
                                : "bg-emerald-500/15 text-emerald-400 border-emerald-500/30"
                            }`}
                          >
                            {m.is_stale ? "STALE" : "FRESH"}
                          </span>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>

            <div className="rounded-xl border border-slate-800 bg-[#101722] p-5">
              <h2 className="text-sm font-semibold text-white mb-3">Recent Risk Interventions & Events</h2>
              {overview?.recent_risk_events?.length ? (
                <div className="space-y-2">
                  {overview.recent_risk_events.map((ev: any) => (
                    <div key={ev.id} className="flex items-center justify-between text-xs border-b border-slate-800/80 pb-2">
                      <div>
                        <span className="font-bold text-red-400 mr-2">{ev.event_type}</span>
                        <span className="text-slate-300">{ev.action_taken}</span>
                      </div>
                      <span className="mono text-slate-400">
                        {ev.metric_name}: {ev.metric_value} (limit {ev.threshold_value})
                      </span>
                    </div>
                  ))}
                </div>
              ) : (
                <p className="text-xs text-slate-400">No risk limit breaches recorded. All deterministic controls nominal.</p>
              )}
            </div>
          </div>
        )}

        {/* TAB: AI INTELLIGENCE & SHADOW MODE */}
        {tab === "intelligence" && (
          <ShadowIntelligencePanel token={token} onOpenChart={openChartForSymbol} />
        )}

        {/* TAB 2: AGENT MONITORING */}
        {tab === "agents" && (
          <div className="space-y-4">
            <div className="rounded-xl border border-slate-800 bg-[#101722] p-4 text-xs text-slate-300">
              <strong className="text-white">How to read this page:</strong> Your 9 agents work like an assembly line.
              Scouts (<span className="text-sky-400">HUNTER, ORACLE, MINER</span>) watch the markets first.
              The safety &amp; execution team (<span className="text-sky-400">GUARD, JUDGE, BANKER, SNIPER</span>) stays{" "}
              <span className="mono text-slate-400">IDLE</span> until a scout finds a real opportunity.
            </div>
            <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
              {agents.map((ag) => (
                <div key={ag.agent_name} className="rounded-xl border border-slate-800 bg-[#101722] p-4 space-y-2.5">
                  <div className="flex items-center justify-between">
                    <span className="font-bold text-sm text-white">{ag.agent_name}</span>
                    <StatusPill status={ag.status} />
                  </div>
                  <div className="text-[11px] text-sky-300/90 font-medium">
                    {AGENT_ROLES[ag.agent_name] || "Specialized Trading Agent"}
                  </div>
                  <div className="rounded-lg bg-slate-950/70 border border-slate-800/80 p-2.5 text-xs text-slate-200 leading-relaxed">
                    {describeAgentPlainEnglish(ag)}
                  </div>
                  <div className="text-[11px] text-slate-500 space-y-0.5 mono pt-1">
                    <div>Engine: <span className="text-slate-300">{ag.model_used}</span></div>
                    <div>Last Checked: {ag.last_run_at ? fmtLocalTime(ag.last_run_at) : "Waiting for first setup"}</div>
                  </div>
                  {ag.error_message && (
                    <div className="text-xs text-red-400 bg-red-500/10 rounded p-2">{ag.error_message}</div>
                  )}
                </div>
              ))}
            </div>
          </div>
        )}

        {/* TAB 3: TRADE PIPELINE */}
        {tab === "pipeline" && (() => {
          const uniqueSymbols = Array.from(new Set(proposals.map((p) => p.symbol))).sort();
          const uniqueStrategies = Array.from(new Set(proposals.map((p) => p.strategy_name))).sort();
          const completedCount = proposals.filter((p) => p.state === "COMPLETED").length;
          const rejectedCount = proposals.filter((p) => p.state === "REJECTED").length;

          const filtered = proposals
            .filter((p) => {
              if (pipeStateFilter === "COMPLETED") return p.state === "COMPLETED";
              if (pipeStateFilter === "REJECTED") return p.state === "REJECTED";
              if (pipeStateFilter === "REJECTED_JUDGE") return p.state === "REJECTED" && p.rejected_by === "JUDGE";
              if (pipeStateFilter === "REJECTED_RISK") return p.state === "REJECTED" && p.rejected_by === "RISK_ENGINE";
              return true;
            })
            .filter((p) => pipeStreamFilter === "ALL" || (p.research_stream || "stream_a_rules") === pipeStreamFilter)
            .filter((p) => pipeSymbolFilter === "ALL" || p.symbol === pipeSymbolFilter)
            .filter((p) => pipeStrategyFilter === "ALL" || p.strategy_name === pipeStrategyFilter)
            .sort((a, b) => {
              if (pipeSortBy === "OLDEST") return new Date(a.created_at).getTime() - new Date(b.created_at).getTime();
              if (pipeSortBy === "APPROVED_FIRST") {
                const aScore = a.state === "COMPLETED" ? 1 : 0;
                const bScore = b.state === "COMPLETED" ? 1 : 0;
                if (bScore !== aScore) return bScore - aScore;
                return new Date(b.created_at).getTime() - new Date(a.created_at).getTime();
              }
              if (pipeSortBy === "CONFIDENCE") return (b.confidence || 0) - (a.confidence || 0);
              if (pipeSortBy === "RR") return (b.proposed_rr || 0) - (a.proposed_rr || 0);
              return new Date(b.created_at).getTime() - new Date(a.created_at).getTime();
            });

          return (
          <div className="space-y-4">
            {/* Filter & Sort Toolbar */}
            <div className="rounded-xl border border-slate-800 bg-[#101722] p-4 flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-1.5">
                {[
                  { id: "ALL", label: `All (${proposals.length})` },
                  { id: "COMPLETED", label: `Approved / Traded (${completedCount})` },
                  { id: "REJECTED", label: `Rejected (${rejectedCount})` },
                  { id: "REJECTED_JUDGE", label: "Killed by JUDGE" },
                  { id: "REJECTED_RISK", label: "Blocked by RISK" },
                ].map((opt) => (
                  <button
                    key={opt.id}
                    onClick={() => setPipeStateFilter(opt.id)}
                    className={`px-2.5 py-1 rounded-lg text-xs font-medium border transition ${
                      pipeStateFilter === opt.id
                        ? "bg-sky-500/20 text-sky-300 border-sky-500/50"
                        : "bg-slate-900 text-slate-400 border-slate-800 hover:text-slate-200"
                    }`}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
              <div className="flex flex-wrap items-center gap-2 text-xs">
                <select
                  value={pipeStreamFilter}
                  onChange={(e) => setPipeStreamFilter(e.target.value)}
                  className="rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-white"
                >
                  <option value="ALL">All Streams</option>
                  <option value="stream_a_rules">Stream A (Rules)</option>
                  <option value="stream_b_ai">Stream B (AI)</option>
                </select>
                <select
                  value={pipeSymbolFilter}
                  onChange={(e) => setPipeSymbolFilter(e.target.value)}
                  className="rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-white"
                >
                  <option value="ALL">All Markets</option>
                  {uniqueSymbols.map((s) => (
                    <option key={s} value={s}>{displaySymbol(s)}</option>
                  ))}
                </select>
                <select
                  value={pipeStrategyFilter}
                  onChange={(e) => setPipeStrategyFilter(e.target.value)}
                  className="rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-white"
                >
                  <option value="ALL">All Strategies</option>
                  {uniqueStrategies.map((st) => (
                    <option key={st} value={st}>{st}</option>
                  ))}
                </select>
                <select
                  value={pipeSortBy}
                  onChange={(e) => setPipeSortBy(e.target.value)}
                  className="rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-white"
                >
                  <option value="NEWEST">Sort: Newest First</option>
                  <option value="APPROVED_FIRST">Sort: Approved First</option>
                  <option value="OLDEST">Sort: Oldest First</option>
                  <option value="CONFIDENCE">Sort: Highest Confidence</option>
                  <option value="RR">Sort: Highest R:R</option>
                </select>
                <span className="text-slate-500 mono">Showing {filtered.length}</span>
              </div>
            </div>

            {filtered.length === 0 ? (
              <div className="rounded-xl border border-slate-800 bg-[#101722] p-8 text-center text-xs text-slate-400">
                No proposals match your current filter.
              </div>
            ) : (
              filtered.map((p) => (
                <div key={p.proposal_uid} className="rounded-xl border border-slate-800 bg-[#101722] p-3.5 sm:p-5 space-y-3 overflow-hidden">
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 min-w-0">
                      <span className="font-bold text-sm text-white">{displaySymbol(p.symbol)}</span>
                      <span className={`px-2 py-0.5 rounded text-[11px] font-bold ${p.side === "LONG" ? "bg-emerald-500/15 text-emerald-400" : "bg-red-500/15 text-red-400"}`}>
                        {p.side}
                      </span>
                      <span
                        className={`px-1.5 py-0.5 rounded text-[10px] font-bold mono border ${
                          p.research_stream === "stream_b_ai"
                            ? "bg-violet-500/15 text-violet-300 border-violet-500/40"
                            : "bg-slate-800 text-slate-300 border-slate-700"
                        }`}
                      >
                        {p.research_stream === "stream_b_ai" ? "STREAM B (AI)" : "STREAM A"}
                      </span>
                      <span className="text-xs text-sky-400">{p.strategy_name}</span>
                      <span className="text-[11px] text-slate-400">by {p.source_agent}</span>
                      <span className="mono text-[11px] text-slate-500">{p.proposal_uid}</span>
                      <span className="text-[11px] text-slate-500 mono">{fmtLocalTime(p.created_at)}</span>
                    </div>
                    <StatusPill status={p.state} />
                  </div>

                  {/* Stage progression bar */}
                  <div className="flex flex-wrap items-center gap-1.5">
                    {(() => {
                      const rejectStageByActor: Record<string, number> = {
                        CONFLICT_RESOLVER: 0, // RESEARCHED (opposing signals)
                        GUARD: 1,             // RISK_VALIDATED
                        JUDGE: 2,             // DEBATED
                        BANKER: 3,            // ALLOCATED
                        RISK_ENGINE: 4,       // FINAL_RISK_APPROVED
                        SNIPER: 5,            // EXECUTING
                      };
                      const isRejected = p.state === "REJECTED";
                      const failedIdx = isRejected ? (rejectStageByActor[p.rejected_by] ?? 0) : -1;
                      const curIdx = PIPELINE_STAGES.indexOf(p.state);

                      return PIPELINE_STAGES.map((st, idx) => {
                        const isFailedStage = isRejected && idx === failedIdx;
                        const reached = isRejected
                          ? idx < failedIdx
                          : curIdx >= idx && curIdx !== -1;
                        return (
                          <span
                            key={st}
                            className={`px-2 py-0.5 rounded text-[10px] mono border ${
                              isFailedStage
                                ? "bg-red-500/20 border-red-500/50 text-red-300 font-semibold"
                                : reached
                                  ? "bg-sky-500/20 border-sky-500/40 text-sky-300"
                                  : "bg-slate-900 border-slate-800 text-slate-600 opacity-50"
                            }`}
                          >
                            {isFailedStage ? `✕ ${st}` : reached ? `✓ ${st}` : st}
                          </span>
                        );
                      });
                    })()}
                  </div>

                  <p className="text-xs text-slate-300">{p.thesis}</p>
                  <div className="grid grid-cols-2 md:grid-cols-5 gap-2 text-xs mono bg-slate-950/60 p-3 rounded-lg">
                    <div>Entry: <span className="text-white">{p.entry_price}</span></div>
                    <div>SL: <span className="text-red-400">{p.stop_loss}</span></div>
                    <div>TP: <span className="text-emerald-400">{p.take_profit}</span></div>
                    <div>R:R: <span className="text-sky-400">{p.proposed_rr}</span></div>
                    <div>Judge: <span className="text-white">{p.judge_verdict || "—"}</span></div>
                  </div>
                  {p.rejection_reason && (
                    <div className="text-xs text-red-300 bg-red-950/40 border border-red-900/60 rounded-lg p-2.5">
                      <strong>Rejected by {p.rejected_by}:</strong> {p.rejection_reason}
                    </div>
                  )}
                </div>
              ))
            )}
          </div>
          );
        })()}

        {/* TAB 4: POSITIONS */}
        {tab === "charts" && token && (
          <CandlestickChart
            token={token}
            symbol={chartSymbol}
            onSymbolChange={setChartSymbol}
            availableSymbols={marketWatch.map((m) => ({
              symbol: String(m.symbol),
              asset_class: String(m.asset_class || "CRYPTO"),
            }))}
          />
        )}

        {tab === "positions" && (() => {
          const openStreamA = positions.filter((p) => p.status === "OPEN" && (p.research_stream || "stream_a_rules") === "stream_a_rules").length;
          const openStreamB = positions.filter((p) => p.status === "OPEN" && p.research_stream === "stream_b_ai").length;
          const filteredPositions = positions.filter(
            (p) => posStreamFilter === "ALL" || (p.research_stream || "stream_a_rules") === posStreamFilter
          );
          return (
          <div className="space-y-3">
            <div className="rounded-xl border border-slate-800 bg-[#101722] p-3 flex flex-wrap items-center justify-between gap-2 text-xs">
              <div className="flex flex-wrap items-center gap-1.5">
                {[
                  { id: "ALL", label: `All Streams (${openStreamA + openStreamB} open)` },
                  { id: "stream_a_rules", label: `Stream A — Rules (${openStreamA}/3 open)` },
                  { id: "stream_b_ai", label: `Stream B — AI (${openStreamB}/3 open)` },
                ].map((opt) => (
                  <button
                    key={opt.id}
                    onClick={() => setPosStreamFilter(opt.id)}
                    className={`px-2.5 py-1 rounded-lg text-xs font-medium border transition ${
                      posStreamFilter === opt.id
                        ? opt.id === "stream_b_ai"
                          ? "bg-violet-500/20 text-violet-300 border-violet-500/50"
                          : "bg-sky-500/20 text-sky-300 border-sky-500/50"
                        : "bg-slate-900 text-slate-400 border-slate-800 hover:text-slate-200"
                    }`}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
              <span className="text-[11px] text-slate-400">
                Each stream has its own isolated $10,000 PAPER ledger &amp; 3-slot limit.
              </span>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#101722] overflow-x-auto">
              <table className="w-full min-w-[920px] text-left text-xs">
                <thead className="border-b border-slate-800 text-slate-400 uppercase bg-slate-950/50">
                  <tr>
                    <th className="p-3">Instrument</th>
                    <th className="p-3">Stream</th>
                    <th className="p-3">Side</th>
                    <th className="p-3">Status</th>
                    <th className="p-3">Acquired</th>
                    <th className="p-3">Entry / Current</th>
                    <th className="p-3">Size / Notional</th>
                    <th className="p-3">Margin / Lev</th>
                    <th className="p-3">SL / TP</th>
                    <th className="p-3">Liq Px</th>
                    <th className="p-3">PnL</th>
                    <th className="p-3">Action</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70 mono">
                  {filteredPositions.length === 0 ? (
                    <tr>
                      <td colSpan={12} className="p-6 text-center text-slate-500">
                        No open or closed positions match this stream filter.
                      </td>
                    </tr>
                  ) : (
                    filteredPositions.map((pos) => (
                      <tr key={pos.position_uid} className="hover:bg-slate-900/50">
                        <td className="p-3 font-bold text-white">
                          <button
                            type="button"
                            onClick={() => openChartForSymbol(pos.symbol)}
                            className="hover:text-sky-400 underline decoration-slate-700 hover:decoration-sky-400 underline-offset-2 transition"
                            title={`View ${displaySymbol(pos.symbol)} chart & position levels`}
                          >
                            {displaySymbol(pos.symbol)}
                          </button>
                        </td>
                        <td className="p-3">
                          <span
                            className={`px-1.5 py-0.5 rounded text-[10px] font-bold border ${
                              pos.research_stream === "stream_b_ai"
                                ? "bg-violet-500/15 text-violet-300 border-violet-500/40"
                                : "bg-slate-800 text-slate-300 border-slate-700"
                            }`}
                          >
                            {pos.research_stream === "stream_b_ai" ? "STREAM B (AI)" : "STREAM A"}
                          </span>
                        </td>
                        <td className={`p-3 font-bold ${pos.side === "LONG" ? "text-emerald-400" : "text-red-400"}`}>{pos.side}</td>
                        <td className="p-3"><StatusPill status={pos.status} /></td>
                        <td className="p-3 text-slate-300 whitespace-nowrap">
                          <div>{fmtLocalTime(pos.opened_at)}</div>
                          {pos.closed_at && (
                            <div className="text-[10px] text-slate-500">Closed: {fmtLocalTime(pos.closed_at)}</div>
                          )}
                        </td>
                        <td className="p-3">{pos.entry_price} / {pos.current_price}</td>
                        <td className="p-3">{pos.quantity} ({fmtUsd(pos.notional_usd)})</td>
                        <td className="p-3">{fmtUsd(pos.margin_usd)} ({pos.leverage}x)</td>
                        <td className="p-3 text-slate-300">{pos.stop_loss} / {pos.take_profit}</td>
                        <td className="p-3 text-amber-400">{pos.liquidation_price ?? "—"}</td>
                        <td className={`p-3 font-bold ${(pos.status === "OPEN" ? pos.unrealised_pnl : pos.realised_pnl) >= 0 ? "text-emerald-400" : "text-red-400"}`}>
                          {fmtUsd(pos.status === "OPEN" ? pos.unrealised_pnl : pos.realised_pnl)}
                        </td>
                        <td className="p-3">
                          {pos.status === "OPEN" && (
                            <button
                              onClick={() => handleClosePosition(pos.position_uid)}
                              className="px-2 py-1 rounded bg-red-500/20 hover:bg-red-500/30 text-red-300 text-[11px]"
                            >
                              Close
                            </button>
                          )}
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </div>
          );
        })()}

        {/* TAB 5: PERFORMANCE */}
        {tab === "performance" && (
          <div className="space-y-6">
            {/* Plain-English Everyday Briefing */}
            <div className="rounded-xl border border-sky-500/30 bg-sky-500/5 p-5 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="flex items-center gap-2">
                    <h2 className="text-sm font-bold text-white">Plain-English Fund Briefing</h2>
                    <span
                      className={`px-2 py-0.5 rounded text-[10px] font-bold border ${
                        activeStream === "stream_b_ai"
                          ? "bg-violet-500/15 text-violet-300 border-violet-500/40"
                          : "bg-sky-500/15 text-sky-300 border-sky-500/40"
                      }`}
                    >
                      {activeStream === "stream_b_ai" ? "STREAM B (AI)" : "STREAM A (CONTROL)"}
                    </span>
                  </div>
                  <p className="text-xs text-slate-400">Everyday summary of how your virtual fund is doing and what the AI team has been up to.</p>
                </div>
                <div className="flex flex-wrap gap-2">
                  {(["DAILY", "WEEKLY", "MONTHLY"] as const).map((rt) => (
                    <button
                      key={rt}
                      onClick={() => handleGenerateReport(rt)}
                      className="px-2.5 py-1 rounded bg-sky-600/20 hover:bg-sky-600/30 text-xs text-sky-300 border border-sky-500/40"
                    >
                      Save {rt} Snapshot
                    </button>
                  ))}
                  <button
                    onClick={handleExportTaxCsv}
                    className="px-2.5 py-1 rounded bg-emerald-600/20 hover:bg-emerald-600/30 text-xs font-medium text-emerald-300 border border-emerald-500/40"
                  >
                    Export Tax CSV
                  </button>
                </div>
              </div>
              <div className="grid grid-cols-1 md:grid-cols-3 gap-3 text-xs">
                <div className="rounded-lg bg-slate-950/70 border border-slate-800 p-3.5 space-y-1">
                  <div className="font-semibold text-sky-400">1. How Your Balance Is Doing</div>
                  <p className="text-slate-300 leading-relaxed">
                    Your {ctrl?.trading_mode || "PAPER"} account is currently at{" "}
                    <strong className="text-white">{fmtUsd(acct?.equity)}</strong> (started at $10,000.00).
                    Realised profit/loss is <strong className="text-white">{fmtUsd(acct?.realised_pnl)}</strong>, with{" "}
                    <strong className="text-white">{(acct?.drawdown_pct ?? 0).toFixed(2)}%</strong> drawdown (safety limit is 5.00%).
                  </p>
                </div>
                <div className="rounded-lg bg-slate-950/70 border border-slate-800 p-3.5 space-y-1">
                  <div className="font-semibold text-sky-400">2. What the AI Team Has Done</div>
                  <p className="text-slate-300 leading-relaxed">
                    Reviewed <strong className="text-white">{proposals.length}</strong> trade idea(s):{" "}
                    <strong className="text-emerald-400">{proposals.filter((p) => p.state === "COMPLETED").length}</strong> approved &amp; executed,{" "}
                    <strong className="text-amber-300">{proposals.filter((p) => p.state === "REJECTED").length}</strong> safely rejected.{" "}
                    Currently holding <strong className="text-white">{acct?.open_positions_count ?? 0}</strong> open position(s) across{" "}
                    <strong className="text-white">{marketWatch.length}</strong> watched markets.
                  </p>
                </div>
                <div className="rounded-lg bg-slate-950/70 border border-slate-800 p-3.5 space-y-1">
                  <div className="font-semibold text-sky-400">3. Current System Status</div>
                  <p className="text-slate-300 leading-relaxed">
                    Auto-Pilot is <strong className={autopilot?.enabled ? "text-emerald-400" : "text-amber-300"}>{autopilot?.enabled ? "ON (scanning every 15m)" : "OFF (manual mode)"}</strong>.{" "}
                    {ctrl?.kill_switch_active
                      ? "Emergency Kill Switch is ACTIVE — all trading paused."
                      : "All safety limits are clear and monitoring normally."}
                  </p>
                </div>
              </div>
            </div>

            <div className="rounded-xl border border-slate-800 bg-[#101722] p-5">
              <div className="flex items-center justify-between mb-4">
                <h2 className="text-sm font-semibold text-white">Paper Equity Curve</h2>
              </div>
              <div className="h-64 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <AreaChart data={performance?.equity_curve || []}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
                    <XAxis dataKey="timestamp" tick={{ fontSize: 10, fill: "#94a3b8" }} hide />
                    <YAxis domain={["auto", "auto"]} tick={{ fontSize: 11, fill: "#94a3b8" }} />
                    <Tooltip contentStyle={{ backgroundColor: "#0f172a", border: "1px solid #334155", fontSize: 12 }} />
                    <Area type="monotone" dataKey="equity" stroke="#38bdf8" fill="#38bdf8" fillOpacity={0.15} />
                  </AreaChart>
                </ResponsiveContainer>
              </div>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div className="rounded-xl border border-slate-800 bg-[#101722] p-5">
                <h3 className="text-sm font-semibold text-white mb-3">Strategy Comparison</h3>
                <div className="space-y-2 text-xs mono">
                  {Object.entries(performance?.strategy_comparison || {}).length === 0 ? (
                    <p className="text-slate-500">No closed trades yet to compare strategies.</p>
                  ) : (
                    Object.entries(performance.strategy_comparison).map(([name, m]: [string, any]) => (
                      <div key={name} className="flex justify-between border-b border-slate-800 pb-2">
                        <span className="text-sky-400">{name}</span>
                        <span>Trades: {m.trades} | WR: {m.win_rate_pct}% | Net: {fmtUsd(m.net_pnl)}</span>
                      </div>
                    ))
                  )}
                </div>
              </div>

              <div className="rounded-xl border border-slate-800 bg-[#101722] p-5">
                <h3 className="text-sm font-semibold text-white mb-3">SCRIBE Audit Reports</h3>
                <div className="space-y-3 max-h-60 overflow-y-auto">
                  {reports.length === 0 ? (
                    <p className="text-xs text-slate-500">No reports generated yet.</p>
                  ) : (
                    reports.map((r) => (
                      <div key={r.id} className="rounded-lg bg-slate-950/60 border border-slate-800 p-3 text-xs">
                        <div className="flex justify-between mb-1">
                          <span className="font-bold text-sky-400">{r.report_type} REPORT</span>
                          <span className="text-slate-500">{fmtLocalTime(r.created_at)}</span>
                        </div>
                        <pre className="whitespace-pre-wrap text-[11px] text-slate-300 font-sans">{r.summary_markdown}</pre>
                      </div>
                    ))
                  )}
                </div>
              </div>
            </div>
          </div>
        )}

        {/* TAB 6: BACKTESTING */}
        {tab === "backtesting" && (
          <BacktestingPanel
            symbol={btSymbol}
            onSymbolChange={setBtSymbol}
            strategy={btStrategy}
            onStrategyChange={setBtStrategy}
            interval={btInterval}
            onIntervalChange={setBtInterval}
            onRunBacktest={handleRunBacktest}
            running={btRunning}
            result={btResult}
            savedRuns={backtests}
            availableSymbols={marketWatch.map((m) => ({
              symbol: String(m.symbol),
              asset_class: String(m.asset_class || "CRYPTO"),
            }))}
            strategiesStatus={settingsData?.strategies || []}
            onToggleStrategy={handleToggleStrategy}
          />
        )}

        {/* TAB 7: AUDIT LOG */}
        {tab === "audit" && (
          <div className="space-y-4">
            <div className="flex flex-col sm:flex-row gap-2 sm:gap-3">
              <input
                placeholder="Filter by actor (e.g. GUARD, JUDGE, SNIPER)"
                value={auditActor}
                onChange={(e) => setAuditActor(e.target.value)}
                className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-white w-full sm:w-64"
              />
              <input
                placeholder="Filter by symbol (e.g. BTC)"
                value={auditSymbol}
                onChange={(e) => setAuditSymbol(e.target.value)}
                className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-white w-full sm:w-48"
              />
              <button onClick={refreshAll} className="px-3 py-1.5 rounded-lg bg-slate-800 text-xs text-sky-400 shrink-0">
                Apply Filter
              </button>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#101722] divide-y divide-slate-800/70">
              {auditEvents.map((ev) => (
                <div key={ev.id} className="p-3.5 text-xs flex flex-wrap items-center justify-between gap-2">
                  <div className="space-y-0.5">
                    <div className="flex items-center gap-2">
                      <span className="font-bold text-sky-400 mono">{ev.actor}</span>
                      <span className="px-1.5 py-0.5 rounded bg-slate-800 text-[10px] mono">{ev.event_type}</span>
                      {ev.symbol && <span className="text-white font-semibold">{displaySymbol(ev.symbol)}</span>}
                    </div>
                    <div className="text-slate-300">{ev.summary}</div>
                  </div>
                  <span className="text-slate-500 mono text-[11px]">{fmtLocalTime(ev.created_at)}</span>
                </div>
              ))}
            </div>
          </div>
        )}

        {/* TAB 8: SETTINGS */}
        {tab === "settings" && settingsData && (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
            <div className="rounded-xl border border-slate-800 bg-[#101722] p-5 space-y-3">
              <h3 className="text-sm font-semibold text-white">Deterministic Risk Limits (Code-Enforced)</h3>
              <p className="text-xs text-slate-400">
                AI agents cannot modify or override these parameters. Configure via environment variables and restart.
              </p>
              <div className="grid grid-cols-2 gap-2 text-xs mono">
                {Object.entries(settingsData.config.risk_limits || {}).map(([k, v]: [string, any]) => (
                  <div key={k} className="flex justify-between bg-slate-950/60 p-2 rounded">
                    <span className="text-slate-400">{k}</span>
                    <span className="text-white font-bold">{String(v)}</span>
                  </div>
                ))}
              </div>
              <button
                onClick={handleResetLockouts}
                className="mt-2 px-3 py-1.5 rounded-lg bg-amber-600/20 hover:bg-amber-600/30 border border-amber-500/40 text-xs text-amber-300"
              >
                Owner Acknowledge & Reset Risk Lockouts
              </button>
            </div>

            <div className="rounded-xl border border-slate-800 bg-[#101722] p-5 space-y-4">
              <h3 className="text-sm font-semibold text-white">Quantitative Strategies</h3>
              <div className="space-y-2">
                {(settingsData.strategies || []).map((st: any) => (
                  <div key={st.strategy_name} className="flex items-center justify-between bg-slate-950/60 p-3 rounded-lg text-xs">
                    <div>
                      <div className="font-bold text-white">{st.strategy_name}</div>
                      <div className="text-slate-500">Updated by: {st.updated_by}</div>
                    </div>
                    <button
                      onClick={() => handleToggleStrategy(st.strategy_name, !st.enabled)}
                      className={`px-3 py-1 rounded font-bold ${
                        st.enabled ? "bg-emerald-500/20 text-emerald-400" : "bg-slate-800 text-slate-400"
                      }`}
                    >
                      {st.enabled ? "ENABLED" : "DISABLED"}
                    </button>
                  </div>
                ))}
              </div>

              <div className="pt-3 border-t border-slate-800 text-xs space-y-1 text-slate-400">
                <div>LLM Provider: <span className="text-white mono">{settingsData.config.llm.default_provider}</span> ({settingsData.config.llm.default_model})</div>
                <div>Local Ollama Fallback: <span className="text-emerald-400 mono">{String(settingsData.config.llm.allow_local_ai_fallback)}</span> ({settingsData.config.llm.ollama_fallback_model})</div>
                <div>Saved Gemini Key (BYOK): <span className="text-sky-400 mono">{settingsData.config.llm.has_gemini_key ? "CONFIGURED (ENCRYPTED)" : "NOT SET"}</span></div>
                <div>Live Trading Flag: <span className="text-red-400 mono">{String(settingsData.config.enable_live_trading)}</span></div>
                <div>API Wallet Configured: <span className="text-white mono">{String(settingsData.config.execution.has_api_wallet)}</span></div>
              </div>

              <form onSubmit={handleSaveGeminiKey} autoComplete="off" className="pt-4 border-t border-slate-800 space-y-2.5">
                <div className="text-xs font-semibold text-white">Optional Gemini API Key (AES-256-GCM Encrypted)</div>
                <p className="text-[11px] text-slate-400">
                  Auto-discovers ranked Gemini Flash models with 429 cooldown fallback and falls back to local Ollama if unavailable. Plaintext keys are never returned.
                </p>
                <input
                  type="password"
                  autoComplete="new-password"
                  placeholder="AIza..."
                  value={geminiKeyInput}
                  onChange={(e) => setGeminiKeyInput(e.target.value)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-white mono focus:border-sky-500 focus:outline-none"
                />
                <div className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    onClick={handleTestGeminiKey}
                    className="px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-xs text-sky-300 border border-slate-700"
                  >
                    Test Key
                  </button>
                  <button
                    type="submit"
                    className="px-3 py-1.5 rounded-lg bg-sky-600 hover:bg-sky-500 text-xs font-medium text-white"
                  >
                    Save Encrypted Key
                  </button>
                  {settingsData.config.llm.has_gemini_key && (
                    <button
                      type="button"
                      onClick={handleRemoveGeminiKey}
                      className="px-3 py-1.5 rounded-lg bg-red-950/60 hover:bg-red-900/70 text-xs text-red-300 border border-red-800"
                    >
                      Remove Key
                    </button>
                  )}
                </div>
                {geminiTestResult && (
                  <div className="text-[11px] text-emerald-400 mono">{geminiTestResult}</div>
                )}
              </form>
            </div>

            {/* QR-Code TOTP MFA Card */}
            <div className="rounded-xl border border-slate-800 bg-[#101722] p-5 space-y-3">
              <div className="flex items-center justify-between">
                <h3 className="text-sm font-semibold text-white">QR-Code TOTP MFA (Authenticator App)</h3>
                <StatusPill status={meInfo?.mfa_enabled ? "OPEN" : "IDLE"} />
              </div>
              <p className="text-xs text-slate-400">
                Once enabled, your MFA secret is encrypted at rest (AES-256-GCM) and saved in the database — you do NOT have to set it up again on restart.
              </p>
              {!meInfo?.mfa_enabled && !mfaSetupData && (
                <button
                  onClick={handleStartMfaSetup}
                  className="px-3 py-1.5 rounded-lg bg-sky-600 hover:bg-sky-500 text-xs font-medium text-white"
                >
                  Set Up QR Authenticator MFA
                </button>
              )}
              {mfaSetupData && (
                <form onSubmit={handleConfirmMfaEnable} autoComplete="off" className="space-y-3 bg-slate-950/70 p-4 rounded-lg border border-slate-800">
                  <div className="text-xs text-slate-300">1. Scan this QR code in Google Authenticator / Authy:</div>
                  <div className="bg-white p-2 rounded inline-block">
                    {/* eslint-disable-next-line @next/next/no-img-element */}
                    <img src={mfaSetupData.qr_data_url} alt="MFA QR Code" className="w-40 h-40" />
                  </div>
                  <div className="text-[11px] text-slate-400 mono break-all">Manual Secret: {mfaSetupData.secret}</div>
                  <div className="flex gap-2">
                    <input
                      type="text"
                      placeholder="6-digit code"
                      value={mfaEnableCode}
                      onChange={(e) => setMfaEnableCode(e.target.value)}
                      className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-white mono w-36"
                    />
                    <button type="submit" className="px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-xs font-medium text-white">
                      Verify &amp; Enable MFA
                    </button>
                  </div>
                </form>
              )}
              {recoveryCodes && recoveryCodes.length > 0 && (
                <div className="rounded-lg bg-amber-500/10 border border-amber-500/30 p-3 space-y-2">
                  <div className="text-xs font-bold text-amber-300">Save These 8 One-Time Recovery Codes Now (Shown Once):</div>
                  <div className="grid grid-cols-2 gap-1.5 text-xs mono text-white">
                    {recoveryCodes.map((c) => (
                      <div key={c} className="bg-slate-950/70 px-2 py-1 rounded">{c}</div>
                    ))}
                  </div>
                </div>
              )}
              {meInfo?.mfa_enabled && (
                <div className="text-xs text-emerald-400 mono">
                  MFA is ACTIVE ({meInfo.recovery_codes_remaining} recovery codes remaining).
                </div>
              )}
            </div>

            {/* Invite Passkey Users Card (Owner) */}
            {meInfo?.role === "owner" && (
              <div className="rounded-xl border border-slate-800 bg-[#101722] p-5 space-y-3">
                <h3 className="text-sm font-semibold text-white">Invite-Only Passkey Users</h3>
                <form onSubmit={handleInviteUser} autoComplete="off" className="flex flex-wrap gap-2">
                  <input
                    type="text"
                    placeholder="New username"
                    value={inviteUsername}
                    onChange={(e) => setInviteUsername(e.target.value)}
                    className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-white flex-1 min-w-[140px]"
                  />
                  <select
                    value={inviteRole}
                    onChange={(e) => setInviteRole(e.target.value as "member" | "owner")}
                    className="rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-white"
                  >
                    <option value="member">Member</option>
                    <option value="owner">Owner</option>
                  </select>
                  <button type="submit" className="px-3 py-1.5 rounded-lg bg-sky-600 hover:bg-sky-500 text-xs font-medium text-white">
                    Generate 48h Invite Link
                  </button>
                </form>
                {createdInviteUrl && (
                  <div className="rounded-lg bg-slate-950/70 border border-sky-500/30 p-2.5 text-[11px] mono text-sky-300 break-all">
                    One-time invite link: {createdInviteUrl}
                  </div>
                )}
                <div className="space-y-1.5 pt-2 border-t border-slate-800 text-xs mono">
                  {usersList.map((u) => (
                    <div key={u.id} className="flex justify-between bg-slate-950/50 px-2.5 py-1.5 rounded">
                      <span className="text-white">{u.username} <span className="text-slate-500">({u.role})</span></span>
                      <span className="text-slate-400">
                        {u.is_active ? "ACTIVE" : "PENDING"} · MFA: {u.mfa_enabled ? "ON" : "OFF"}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        )}
        {/* TAB 9: BEGINNER HELP & GLOSSARY */}
        {tab === "help" && (
          <div className="space-y-6">
            <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/5 p-5">
              <h2 className="text-base font-bold text-emerald-300 mb-1">Safe Practice Mode (PAPER)</h2>
              <p className="text-xs text-slate-300 leading-relaxed">
                This app starts in <strong>PAPER TRADING MODE</strong> with a virtual <strong>$10,000</strong> balance.
                Prices come live from Hyperliquid, but all trades are 100% simulated — you cannot lose real money while learning.
              </p>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
              <div className="rounded-xl border border-slate-800 bg-[#101722] p-5 space-y-3">
                <h3 className="text-sm font-semibold text-white">Quick Start (4 Steps)</h3>
                <ol className="list-decimal list-inside space-y-2 text-xs text-slate-300 leading-relaxed">
                  <li><strong>Click &quot;Sync Hyperliquid&quot;</strong> (top bar) to download live prices and recent hourly candles.</li>
                  <li><strong>Check &quot;Live Market Watch&quot;</strong> on the Overview tab to see live prices, trend direction, and RSI.</li>
                  <li><strong>Click &quot;Run Pipeline&quot;</strong> to let the 9 AI agents scan for setups. Seeing <em>0 proposals</em> on a quiet hour is normal — the system refuses to force random trades.</li>
                  <li><strong>Open &quot;Backtesting&quot;</strong> and click <em>Run Chronological OOS Backtest</em> to test strategies on past data and see realistic trades, fees, and win rates.</li>
                </ol>
              </div>

              <div className="rounded-xl border border-slate-800 bg-[#101722] p-5 space-y-3">
                <h3 className="text-sm font-semibold text-white">Meet Your 9 Agents</h3>
                <ul className="space-y-1.5 text-xs text-slate-300">
                  <li><strong className="text-sky-400">HUNTER / ORACLE / MINER:</strong> Market scouts scanning Crypto, Equities, and Gold.</li>
                  <li><strong className="text-sky-400">GUARD:</strong> Quantitative risk validator — checks fees, funding, slippage, and expected value.</li>
                  <li><strong className="text-sky-400">JUDGE:</strong> Runs a Bull vs. Bear courtroom debate and kills weak ideas.</li>
                  <li><strong className="text-sky-400">BANKER:</strong> Calculates exact position size so each trade risks at most 0.25% of equity.</li>
                  <li><strong className="text-sky-400">SNIPER:</strong> The only agent allowed to submit orders (strictly after all checks pass).</li>
                  <li><strong className="text-sky-400">SCRIBE:</strong> Records every event permanently and writes Daily/Weekly/Monthly reports.</li>
                  <li><strong className="text-sky-400">BOSS:</strong> Fund manager supervising the whole pipeline (never places trades directly).</li>
                </ul>
              </div>
            </div>

            <div className="rounded-xl border border-slate-800 bg-[#101722] p-5 space-y-3">
              <h3 className="text-sm font-semibold text-white">Plain-English Trading Glossary</h3>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
                {[
                  ["LONG / SHORT", "LONG bets the price will go UP; SHORT bets the price will go DOWN."],
                  ["Stop-Loss (SL)", "Automatic safety exit that closes a losing trade to cap your maximum loss."],
                  ["Take-Profit (TP)", "Automatic exit that locks in profit when price reaches your target."],
                  ["R:R (Risk-to-Reward)", "Potential reward divided by potential risk. E.g. risking $25 to make $50 is 2.0 R:R."],
                  ["RSI (14)", "Momentum score from 0 to 100. Below 30 = oversold; above 70 = overbought."],
                  ["Funding Rate", "Periodic fee exchanged between longs and shorts on perpetual futures."],
                  ["Drawdown", "How far your account has dropped from its highest peak. Locks trading at 5%."],
                  ["Out-of-Sample (OOS) Backtest", "Testing a strategy on unseen historical data to avoid fooling yourself with curve-fitting."],
                  ["Kill Switch", "Red emergency stop button in the top bar that immediately blocks all trading."],
                  ["Stale Data", "Prices older than 2 minutes. Agents automatically refuse to trade on stale data."],
                ].map(([term, desc]) => (
                  <div key={term} className="bg-slate-950/60 border border-slate-800/80 rounded-lg p-3">
                    <div className="font-bold text-sky-400 mb-0.5">{term}</div>
                    <div className="text-slate-300">{desc}</div>
                  </div>
                ))}
              </div>
            </div>
          </div>
        )}
      </main>
    </div>
  );
}

function MetricCard({
  label,
  value,
  sub,
  positive,
}: {
  label: string;
  value: string;
  sub?: string;
  positive?: boolean;
}) {
  return (
    <div className="rounded-xl border border-slate-800 bg-[#101722] p-3.5 sm:p-4">
      <div className="text-[11px] uppercase tracking-wider text-slate-400">{label}</div>
      <div
        className={`text-lg sm:text-xl font-bold mono mt-1 ${
          positive === undefined ? "text-white" : positive ? "text-emerald-400" : "text-red-400"
        }`}
      >
        {value}
      </div>
      {sub && <div className="text-[11px] text-slate-500 mt-1 mono">{sub}</div>}
    </div>
  );
}

function StatusPill({ status }: { status: string }) {
  const s = (status || "").toUpperCase();
  const cls =
    s === "SUCCESS" || s === "COMPLETED" || s === "OPEN" || s === "FILLED"
      ? "bg-emerald-500/15 text-emerald-400 border-emerald-500/30"
      : s === "REJECTED" || s === "FAILED" || s === "ERROR"
      ? "bg-red-500/15 text-red-400 border-red-500/30"
      : "bg-slate-800 text-slate-300 border-slate-700";
  return <span className={`px-2 py-0.5 rounded text-[10px] font-bold mono border ${cls}`}>{s}</span>;
}
