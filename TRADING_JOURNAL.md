# Trading Performance & Hypothesis Journal

Persistent evidence log for evaluating paper/live strategy performance over time.
**Rule:** Do not tweak strategies mid-sample on small trade counts. Log hypotheses here, let Paper Auto-Pilot collect **30+ closed trades**, then verify with data before changing code.

---

## Checkpoint #1 — 2026-12-28 (Early Observation: 4 Closed, 2 Open)

- **Mode:** `PAPER`
- **Equity:** `$10,000.00` start → `$10,045.34` peak (`+$45.34`) → `$9,958.74` current (`-$41.26`, `0.86%` max drawdown)
- **Closed Trades:** 4 total — 1 win (`+$25.49`, manual owner close), 3 stop-outs (`-$44.78`), total fees `$5.01`
- **Active Strategies:** `trend_following`, `mean_reversion`, `momentum_breakout`, `funding_market_structure` (`trend_pullback` and `volatility_squeeze` kept OFF)
- **Changes Made:** **None** (baseline preserved for clean 30-trade sample)

### Trade-by-Trade Snapshot

| # | Status | Symbol | Side | Strategy | Entry | Exit / Now | Stop Dist | Net PnL | Close Reason |
| :-: | :--- | :--- | :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| 1 | CLOSED | `ARB` | SHORT | `trend_following` | `0.105589` | `0.103330` | `1.58%` | **`+$25.49`** | `OWNER_MANUAL_CLOSE` |
| 2 | CLOSED | `SOL` | SHORT | `trend_following` | `59.8372` | `60.0220` | `0.31%` | **`-$9.26`** | `STOP_LOSS` |
| 3 | CLOSED | `ARB` | SHORT | `trend_following` | `0.103339` | `0.104427` | `1.05%` | **`-$23.80`** | `STOP_LOSS` |
| 4 | CLOSED | `BTC` | LONG | `trend_following` | `49822.73` | `49617.57` | `0.41%` | **`-$11.72`** | `STOP_LOSS` |
| 5 | OPEN | `AVAX` | SHORT | `trend_following` | `5.7255` | `5.7805` | `1.56%` | `-$18.07` *(unr.)* | Open >30h |
| 6 | OPEN | `xyz:NVDA` | SHORT | `mean_reversion` | `141.8601` | `142.0450` | `0.38%` | `-$3.24` *(unr.)* | Open (Sunday) |

### Concrete Hypotheses to Validate at 30+ Closed Trades

1. **Tight Low-ATR Weekend Stops (`< 0.6%` stop distance):**
   - `SOL` (`0.31%` stop) and `BTC` (`0.41%` stop) both got wicked out quickly by normal intraday noise (`BTC` in 42 minutes).
   - *Check at 30+ trades:* Compare win rate and expectancy of trades with `stop_distance_pct < 0.75%` vs `>= 0.75%`.
2. **Immediate Post-Close Re-Entry (No Symbol Cooldown):**
   - `ARB SHORT #2` opened **4 minutes** after `ARB SHORT #1` was closed in profit, chasing the extended bottom and giving back `-$23.80`.
   - *Check at 30+ trades:* Measure PnL of trades opened within 4 hours of closing a position on the same symbol.
3. **Lack of Breakeven / Trailing Stop on Winners:**
   - Peak equity reached `$10,045.34` (`+$45.34`), and `AVAX` reversed from profitable to `-$18.07` while waiting for a distant 4x ATR TP. Only the manually closed trade locked in profit.
   - *Check at 30+ trades:* Measure Maximum Favorable Excursion (MFE) — how many losing trades reached `+1.0R` or `+1.5R` before reversing to `STOP_LOSS`.
4. **Same-Direction Crypto Exposure Across `CRYPTO_MAJOR` + `CRYPTO_ALT`:**
   - `SOL`, `ARB`, and `AVAX` were all SHORT simultaneously; `SOL` and `ARB` both hit `STOP_LOSS` at the exact same second (`10:03 UTC`) during a broad crypto bounce.
   - *Check at 30+ trades:* Check whether clustered same-direction crypto losses drive the majority of drawdowns.
5. **Weekend Equity Perp Drift (`xyz:*`):**
   - `xyz:NVDA` opened on a Sunday when US stock markets were closed.
   - *Check at 30+ trades:* Compare `xyz:*` performance during US market hours (Mon–Fri) vs weekend entries.

---

## Checkpoint #2 — Target: 30+ Closed Trades (Pending)

- [ ] Re-run trade breakdown by strategy, asset class, stop distance, and hold duration
- [ ] Evaluate Profit Factor (`>= 1.3`), net PnL after fees, and Max Drawdown (`< 5%`)
- [ ] Decide which of the 5 hypotheses above are confirmed by the 30+ trade sample before making any strategy changes
