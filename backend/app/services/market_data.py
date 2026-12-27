from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
import time
from typing import Any, Optional

import httpx
from sqlalchemy import delete, desc, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.db.session import commit_with_metrics
from app.models.domain import AuditEvent, Candle, FundingObservation, Instrument, MarketSnapshot, PositionRecord

logger = get_logger(__name__)

SUPPORTED_INTERVALS: dict[str, int] = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "1h": 3600,
    "4h": 14400,
    "1d": 86400,
    "1w": 604800,
}

CRYPTO_CORE = {"BTC", "ETH", "SOL", "HYPE", "XRP", "SUI", "AVAX", "LINK", "DOGE", "ARB"}
EQUITY_CANDIDATES = {
    "NVDA",
    "TSLA",
    "AAPL",
    "MSFT",
    "AMZN",
    "META",
    "GOOGL",
    "GOOG",
    "AMD",
    "COIN",
    "MSTR",
    "SPY",
    "QQQ",
    "PLTR",
    "NFLX",
    "TSM",
    "ORCL",
    "INTC",
    "HOOD",
    "XYZ100",
}
GOLD_CANDIDATES = {"PAXG", "XAU", "GOLD", "XAUT", "GLD", "SILVER", "CL", "COPPER", "NATGAS", "URANIUM"}
HIP3_PERP_DEXS: tuple[str, ...] = ("xyz",)


def strip_dex_prefix(symbol: str) -> str:
    """Strip HIP-3 builder DEX prefix (e.g. 'xyz:NVDA' -> 'NVDA')."""
    upper = symbol.upper().strip()
    if ":" in upper:
        return upper.split(":", 1)[1].strip()
    return upper


def classify_asset(symbol: str) -> str:
    base = strip_dex_prefix(symbol)
    if base in GOLD_CANDIDATES or "GOLD" in base or base.startswith("XAU") or base.startswith("PAXG"):
        return "GOLD"
    if base in EQUITY_CANDIDATES:
        return "EQUITY_PERP"
    if base in CRYPTO_CORE:
        return "CRYPTO"
    return "OTHER"


def _is_valid_positive(val: Any) -> bool:
    try:
        f = float(val)
        return math.isfinite(f) and f > 0.0
    except (TypeError, ValueError):
        return False


def _to_float_or_none(val: Any) -> Optional[float]:
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


class HyperliquidMarketDataClient:
    """
    Read-only Hyperliquid market data client.
    Uses Hyperliquid REST /info endpoint with retry, backoff, and rate-limit handling,
    and integrates with the official hyperliquid-python-sdk Info class where appropriate.
    """

    def __init__(self, settings: Optional[Settings] = None):
        self.settings = settings or get_settings()
        self.base_url = (
            self.settings.hyperliquid_testnet_api_url
            if self.settings.hyperliquid_network == "testnet"
            else self.settings.hyperliquid_api_url
        ).rstrip("/")
        self._last_request_ts = 0.0
        self._min_request_interval = 0.12  # ~8 req/sec polite ceiling

    def _respect_rate_limit(self) -> None:
        now = time.monotonic()
        elapsed = now - self._last_request_ts
        if elapsed < self._min_request_interval:
            time.sleep(self._min_request_interval - elapsed)
        self._last_request_ts = time.monotonic()

    def _post_info(self, payload: dict, retries: int = 3) -> Any:
        url = f"{self.base_url}/info"
        last_exc: Optional[Exception] = None
        for attempt in range(retries):
            self._respect_rate_limit()
            try:
                with httpx.Client(timeout=15.0) as client:
                    resp = client.post(url, json=payload)
                    if resp.status_code == 429:
                        wait = (2**attempt) * 1.0
                        logger.warning("hyperliquid_rate_limited", wait_seconds=wait, payload_type=payload.get("type"))
                        time.sleep(wait)
                        continue
                    resp.raise_for_status()
                    return resp.json()
            except Exception as exc:
                last_exc = exc
                wait = (2**attempt) * 0.5
                logger.warning(
                    "hyperliquid_request_retry",
                    attempt=attempt + 1,
                    error=str(exc),
                    payload_type=payload.get("type"),
                )
                time.sleep(wait)
        raise RuntimeError(f"Hyperliquid API request failed after {retries} attempts: {last_exc}")

    def fetch_meta_and_asset_ctxs(self, dex: Optional[str] = None) -> tuple[list[dict], list[dict]]:
        payload: dict[str, Any] = {"type": "metaAndAssetCtxs"}
        if dex:
            payload["dex"] = dex
        data = self._post_info(payload)
        if not isinstance(data, list) or len(data) < 2:
            raise ValueError("Unexpected metaAndAssetCtxs response structure")
        universe = data[0].get("universe", [])
        ctxs = data[1]
        return universe, ctxs

    def fetch_all_mids(self, dex: Optional[str] = None) -> dict[str, float]:
        payload: dict[str, Any] = {"type": "allMids"}
        if dex:
            payload["dex"] = dex
        raw = self._post_info(payload)
        out: dict[str, float] = {}
        if isinstance(raw, dict):
            for sym, px in raw.items():
                if _is_valid_positive(px):
                    out[sym] = float(px)
        return out

    def fetch_l2_book(self, symbol: str) -> dict:
        data = self._post_info({"type": "l2Book", "coin": symbol})
        levels = data.get("levels", [[], []]) if isinstance(data, dict) else [[], []]
        bids = levels[0] if len(levels) > 0 else []
        asks = levels[1] if len(levels) > 1 else []
        best_bid = _to_float_or_none(bids[0]["px"]) if bids else None
        best_ask = _to_float_or_none(asks[0]["px"]) if asks else None
        if best_bid and best_ask and best_bid > best_ask:
            raise ValueError(f"Inverted order book for {symbol}: bid={best_bid} > ask={best_ask}")
        bid_vol = sum(float(b["sz"]) for b in bids[:5]) if bids else 0.0
        ask_vol = sum(float(a["sz"]) for a in asks[:5]) if asks else 0.0
        total_vol = bid_vol + ask_vol
        imbalance = ((bid_vol - ask_vol) / total_vol) if total_vol > 0 else 0.0
        spread_bps = (
            ((best_ask - best_bid) / ((best_ask + best_bid) / 2.0)) * 10000.0
            if (best_bid and best_ask and best_bid > 0)
            else None
        )
        return {
            "bid": best_bid,
            "ask": best_ask,
            "imbalance": round(imbalance, 4),
            "spread_bps": round(spread_bps, 4) if spread_bps is not None else None,
        }

    def fetch_candles(
        self,
        symbol: str,
        interval: str = "1h",
        lookback_bars: int = 200,
    ) -> list[dict]:
        if interval not in SUPPORTED_INTERVALS:
            raise ValueError(f"Unsupported interval '{interval}'. Allowed: {list(SUPPORTED_INTERVALS)}")
        secs = SUPPORTED_INTERVALS[interval]
        end_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        start_ms = end_ms - (secs * lookback_bars * 1000)
        raw = self._post_info(
            {
                "type": "candleSnapshot",
                "req": {
                    "coin": symbol,
                    "interval": interval,
                    "startTime": start_ms,
                    "endTime": end_ms,
                },
            }
        )
        validated: list[dict] = []
        seen_open_times: set[int] = set()
        if not isinstance(raw, list):
            return validated
        for item in raw:
            try:
                t_open = int(item["t"])
                t_close = int(item["T"])
                if t_open in seen_open_times:
                    continue
                o = float(item["o"])
                h = float(item["h"])
                low = float(item["l"])
                c = float(item["c"])
                v = float(item["v"])
                n = int(item.get("n", 0))
                if not all(_is_valid_positive(x) for x in (o, h, low, c)):
                    continue
                if h < low or h < max(o, c) or low > min(o, c) or v < 0:
                    continue
                seen_open_times.add(t_open)
                validated.append(
                    {
                        "open_time": datetime.fromtimestamp(t_open / 1000.0, tz=timezone.utc),
                        "close_time": datetime.fromtimestamp(t_close / 1000.0, tz=timezone.utc),
                        "open": o,
                        "high": h,
                        "low": low,
                        "close": c,
                        "volume": v,
                        "trade_count": n,
                    }
                )
            except (KeyError, TypeError, ValueError):
                continue
        validated.sort(key=lambda x: x["open_time"])
        return validated

    def fetch_funding_history(
        self,
        symbol: str,
        start_time_ms: int,
        end_time_ms: Optional[int] = None,
    ) -> list[dict]:
        """Fetch hourly historical funding observations from Hyperliquid /info fundingHistory."""
        payload: dict[str, Any] = {
            "type": "fundingHistory",
            "coin": symbol,
            "startTime": int(start_time_ms),
        }
        if end_time_ms is not None:
            payload["endTime"] = int(end_time_ms)
        raw = self._post_info(payload)
        rows: list[dict] = []
        if not isinstance(raw, list):
            return rows
        seen_ts: set[int] = set()
        for item in raw:
            try:
                ts_ms = int(item["time"])
                if ts_ms in seen_ts:
                    continue
                rate = _to_float_or_none(item.get("fundingRate"))
                if rate is None:
                    continue
                prem = _to_float_or_none(item.get("premium"))
                seen_ts.add(ts_ms)
                rows.append(
                    {
                        "time_ms": ts_ms,
                        "observed_at": datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc),
                        "funding_rate": rate,
                        "premium": prem,
                    }
                )
            except (KeyError, TypeError, ValueError):
                continue
        rows.sort(key=lambda x: x["time_ms"])
        return rows

    def fetch_account_state(self, account_address: str) -> dict:
        if not account_address:
            return {"configured": False}
        user_state = self._post_info({"type": "clearinghouseState", "user": account_address})
        open_orders = self._post_info({"type": "openOrders", "user": account_address})
        return {
            "configured": True,
            "clearinghouse_state": user_state,
            "open_orders": open_orders if isinstance(open_orders, list) else [],
        }


class MarketDataService:
    """Persists discovered instruments, snapshots, and OHLCV candles with validation and staleness checks."""

    def __init__(self, db: Session, settings: Optional[Settings] = None, client: Optional[HyperliquidMarketDataClient] = None):
        self.db = db
        self.settings = settings or get_settings()
        self.client = client or HyperliquidMarketDataClient(self.settings)

    def sync_instruments_and_snapshots(self, symbols_for_l2: Optional[list[str]] = None) -> dict:
        """Discover instruments from Hyperliquid primary + HIP-3 DEX metadata and persist latest market snapshots."""
        primary_universe, primary_ctxs = self.client.fetch_meta_and_asset_ctxs()
        dex_batches: list[tuple[str, list[dict], list[dict]]] = [("primary", primary_universe, primary_ctxs)]
        for dex_name in HIP3_PERP_DEXS:
            try:
                hip3_universe, hip3_ctxs = self.client.fetch_meta_and_asset_ctxs(dex=dex_name)
                dex_batches.append((dex_name, hip3_universe, hip3_ctxs))
            except Exception as exc:
                logger.warning("hip3_dex_sync_failed", dex=dex_name, error=str(exc))

        now = datetime.now(timezone.utc)
        discovered_counts = {"CRYPTO": 0, "EQUITY_PERP": 0, "GOLD": 0, "OTHER": 0}
        equity_symbols: list[str] = []
        gold_symbols: list[str] = []
        snapshots_saved = 0
        total_instruments = 0

        l2_targets = set(symbols_for_l2 or ["BTC", "ETH", "SOL", "PAXG", "xyz:NVDA", "xyz:TSLA", "xyz:GOLD"])
        open_position_symbols = set(
            self.db.execute(select(PositionRecord.symbol).where(PositionRecord.status == "OPEN")).scalars().all()
        )
        tracked_classes = ("CRYPTO", "EQUITY_PERP", "GOLD")

        # Phase 1: Fetch all Hyperliquid L2 books into Python memory BEFORE opening any DB writes
        # (prevents holding a SQLite write transaction open across slow network I/O).
        prepared_items: list[dict[str, Any]] = []
        for dex_name, universe, ctxs in dex_batches:
            total_instruments += len(universe)
            for idx, meta in enumerate(universe):
                symbol = str(meta.get("name", "")).strip()
                if not symbol:
                    continue
                asset_class = classify_asset(symbol)
                discovered_counts[asset_class] = discovered_counts.get(asset_class, 0) + 1
                if asset_class == "EQUITY_PERP":
                    equity_symbols.append(symbol)
                elif asset_class == "GOLD":
                    gold_symbols.append(symbol)

                should_snapshot = (
                    asset_class in tracked_classes
                    or symbol in l2_targets
                    or symbol in open_position_symbols
                )
                snap_payload: Optional[dict[str, Any]] = None
                if idx < len(ctxs) and should_snapshot:
                    ctx = ctxs[idx]
                    mid = _to_float_or_none(ctx.get("midPx")) or _to_float_or_none(ctx.get("markPx"))
                    if mid and mid > 0:
                        bid = ask = imbalance = spread_bps = None
                        if symbol in l2_targets or asset_class in tracked_classes:
                            try:
                                l2 = self.client.fetch_l2_book(symbol)
                                bid = l2["bid"]
                                ask = l2["ask"]
                                imbalance = l2["imbalance"]
                                spread_bps = l2["spread_bps"]
                            except Exception as exc:
                                logger.warning("l2_fetch_failed", symbol=symbol, error=str(exc))
                        snap_payload = {
                            "mid_price": mid,
                            "bid_price": bid,
                            "ask_price": ask,
                            "mark_price": _to_float_or_none(ctx.get("markPx")),
                            "oracle_price": _to_float_or_none(ctx.get("oraclePx")),
                            "funding_rate": _to_float_or_none(ctx.get("funding")),
                            "open_interest": _to_float_or_none(ctx.get("openInterest")),
                            "volume_24h": _to_float_or_none(ctx.get("dayNtlVlm")),
                            "orderbook_imbalance": imbalance,
                            "spread_bps": spread_bps,
                            "source": "hyperliquid" if dex_name == "primary" else f"hyperliquid:{dex_name}",
                        }

                prepared_items.append(
                    {
                        "dex_name": dex_name,
                        "idx": idx,
                        "meta": meta,
                        "symbol": symbol,
                        "asset_class": asset_class,
                        "sz_decimals": int(meta.get("szDecimals", 4)),
                        "max_lev": float(meta.get("maxLeverage", 1.0)),
                        "snap_payload": snap_payload,
                    }
                )

        # Phase 2: Short DB write burst using pre-fetched in-memory payloads
        existing_instruments = {
            inst.symbol: inst
            for inst in self.db.execute(select(Instrument)).scalars().all()
        }
        for item in prepared_items:
            symbol = item["symbol"]
            inst = existing_instruments.get(symbol)
            if inst is None:
                inst = Instrument(
                    symbol=symbol,
                    asset_class=item["asset_class"],
                    sz_decimals=item["sz_decimals"],
                    max_leverage=item["max_lev"],
                    min_order_size=10.0 ** (-item["sz_decimals"]),
                    is_active=True,
                    universe_index=item["idx"],
                    metadata_json={**item["meta"], "dex": item["dex_name"]},
                    last_seen_at=now,
                )
                self.db.add(inst)
                existing_instruments[symbol] = inst
            else:
                inst.asset_class = item["asset_class"]
                inst.sz_decimals = item["sz_decimals"]
                inst.max_leverage = item["max_lev"]
                inst.is_active = True
                inst.universe_index = item["idx"]
                inst.metadata_json = {**item["meta"], "dex": item["dex_name"]}
                inst.last_seen_at = now

            sp = item["snap_payload"]
            if sp is not None:
                self.db.add(
                    MarketSnapshot(
                        symbol=symbol,
                        mid_price=sp["mid_price"],
                        bid_price=sp["bid_price"],
                        ask_price=sp["ask_price"],
                        mark_price=sp["mark_price"],
                        oracle_price=sp["oracle_price"],
                        funding_rate=sp["funding_rate"],
                        open_interest=sp["open_interest"],
                        volume_24h=sp["volume_24h"],
                        orderbook_imbalance=sp["orderbook_imbalance"],
                        spread_bps=sp["spread_bps"],
                        is_stale=False,
                        source=sp["source"],
                        observed_at=now,
                    )
                )
                snapshots_saved += 1

        self.db.add(
            AuditEvent(
                event_type="MARKET_DATA_SYNC",
                actor="MARKET_DATA_ENGINE",
                severity="INFO",
                summary=f"Synced {total_instruments} Hyperliquid instruments and {snapshots_saved} snapshots.",
                payload_json={
                    "discovered_counts": discovered_counts,
                    "equity_perps": equity_symbols,
                    "gold_instruments": gold_symbols,
                },
            )
        )
        commit_with_metrics(self.db)
        return {
            "total_instruments": total_instruments,
            "snapshots_saved": snapshots_saved,
            "discovered_counts": discovered_counts,
            "equity_perps": equity_symbols,
            "gold_instruments": gold_symbols,
            "synced_at": now.isoformat(),
        }

    def sync_candles(
        self,
        symbol: str,
        interval: str = "1h",
        lookback_bars: int = 200,
        source: str = "hyperliquid:live_sync",
    ) -> dict:
        """Fetch and persist missing candles only (never overwrites existing rows)."""
        bars = self.client.fetch_candles(symbol=symbol, interval=interval, lookback_bars=lookback_bars)
        inserted = 0
        skipped_existing = 0
        for bar in bars:
            exists = self.db.execute(
                select(Candle.id).where(
                    Candle.symbol == symbol,
                    Candle.interval == interval,
                    Candle.open_time == bar["open_time"],
                )
            ).scalar_one_or_none()
            if exists is not None:
                skipped_existing += 1
                continue
            self.db.add(
                Candle(
                    symbol=symbol,
                    interval=interval,
                    open_time=bar["open_time"],
                    close_time=bar["close_time"],
                    open=bar["open"],
                    high=bar["high"],
                    low=bar["low"],
                    close=bar["close"],
                    volume=bar["volume"],
                    trade_count=bar["trade_count"],
                    source=source,
                )
            )
            inserted += 1
        if inserted > 0:
            try:
                commit_with_metrics(self.db)
            except IntegrityError:
                self.db.rollback()
                # Defensive retry row-by-row for concurrent insert-missing-only semantics
                inserted = 0
                skipped_existing = 0
                for bar in bars:
                    exists = self.db.execute(
                        select(Candle.id).where(
                            Candle.symbol == symbol,
                            Candle.interval == interval,
                            Candle.open_time == bar["open_time"],
                        )
                    ).scalar_one_or_none()
                    if exists is not None:
                        skipped_existing += 1
                        continue
                    try:
                        self.db.add(
                            Candle(
                                symbol=symbol,
                                interval=interval,
                                open_time=bar["open_time"],
                                close_time=bar["close_time"],
                                open=bar["open"],
                                high=bar["high"],
                                low=bar["low"],
                                close=bar["close"],
                                volume=bar["volume"],
                                trade_count=bar["trade_count"],
                                source=source,
                            )
                        )
                        commit_with_metrics(self.db)
                        inserted += 1
                    except IntegrityError:
                        self.db.rollback()
                        skipped_existing += 1
        gaps = self.detect_candle_gaps(symbol, interval)
        return {
            "symbol": symbol,
            "interval": interval,
            "fetched": len(bars),
            "inserted": inserted,
            "skipped_existing": skipped_existing,
            "missing_gaps": len(gaps),
        }

    def sync_funding_history(
        self,
        symbol: str,
        days: int = 30,
        source: str = "hyperliquid:funding_backfill",
        page_sleep_seconds: float = 0.20,
    ) -> dict:
        """
        Paginated, insert-missing-only backfill of hourly funding observations.
        Never overwrites existing rows.
        """
        end_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        cursor_ms = end_ms - (days * 86400 * 1000)
        all_rows: list[dict] = []
        pages = 0
        while cursor_ms < end_ms and pages < 10:
            batch = self.client.fetch_funding_history(symbol=symbol, start_time_ms=cursor_ms, end_time_ms=end_ms)
            pages += 1
            if not batch:
                break
            all_rows.extend(batch)
            last_ms = int(batch[-1]["time_ms"])
            if len(batch) < 500 or last_ms <= cursor_ms:
                break
            cursor_ms = last_ms + 1
            if page_sleep_seconds > 0:
                time.sleep(page_sleep_seconds)

        # Deduplicate fetched rows by observed_at
        dedup: dict[datetime, dict] = {}
        for row in all_rows:
            dedup.setdefault(row["observed_at"], row)

        inserted = 0
        skipped_existing = 0
        for obs_at, row in sorted(dedup.items(), key=lambda kv: kv[0]):
            exists = self.db.execute(
                select(FundingObservation.id).where(
                    FundingObservation.symbol == symbol,
                    FundingObservation.observed_at == obs_at,
                )
            ).scalar_one_or_none()
            if exists is not None:
                skipped_existing += 1
                continue
            self.db.add(
                FundingObservation(
                    symbol=symbol,
                    funding_rate=row["funding_rate"],
                    premium=row["premium"],
                    source=source,
                    observed_at=obs_at,
                )
            )
            inserted += 1

        if inserted > 0:
            commit_with_metrics(self.db)
        return {
            "symbol": symbol,
            "fetched": len(dedup),
            "inserted": inserted,
            "skipped_existing": skipped_existing,
            "pages": pages,
        }

    def detect_candle_gaps(self, symbol: str, interval: str) -> list[dict]:
        """Detect missing candle intervals in locally stored OHLCV data."""
        expected_secs = SUPPORTED_INTERVALS.get(interval, 3600)
        rows = (
            self.db.execute(
                select(Candle)
                .where(Candle.symbol == symbol, Candle.interval == interval)
                .order_by(Candle.open_time.asc())
            )
            .scalars()
            .all()
        )
        gaps: list[dict] = []
        for prev, curr in zip(rows, rows[1:], strict=False):
            delta = (curr.open_time - prev.open_time).total_seconds()
            if delta > expected_secs * 1.5:
                gaps.append(
                    {
                        "from": prev.open_time.isoformat(),
                        "to": curr.open_time.isoformat(),
                        "missing_bars_est": int(delta // expected_secs) - 1,
                    }
                )
        return gaps

    def get_latest_snapshot(self, symbol: str) -> Optional[dict]:
        snap = (
            self.db.execute(
                select(MarketSnapshot)
                .where(MarketSnapshot.symbol == symbol)
                .order_by(desc(MarketSnapshot.observed_at))
                .limit(1)
            )
            .scalars()
            .first()
        )
        if snap is None:
            return None
        now = datetime.now(timezone.utc)
        observed = snap.observed_at
        if observed.tzinfo is None:
            observed = observed.replace(tzinfo=timezone.utc)
        age_seconds = (now - observed).total_seconds()
        is_stale = age_seconds > self.settings.market_data_stale_seconds
        return {
            "symbol": snap.symbol,
            "mid_price": snap.mid_price,
            "bid_price": snap.bid_price,
            "ask_price": snap.ask_price,
            "mark_price": snap.mark_price,
            "oracle_price": snap.oracle_price,
            "funding_rate": snap.funding_rate,
            "open_interest": snap.open_interest,
            "volume_24h": snap.volume_24h,
            "orderbook_imbalance": snap.orderbook_imbalance,
            "spread_bps": snap.spread_bps,
            "observed_at": observed.isoformat(),
            "age_seconds": round(age_seconds, 2),
            "is_stale": is_stale,
        }

    def refresh_symbol_snapshot(self, symbol: str) -> Optional[dict]:
        """
        Fetch a fresh live snapshot for a single symbol (e.g. immediately before final risk approval
        after a slow JUDGE LLM debate). Falls back gracefully to the latest persisted snapshot if
        the network/API is unreachable (such as offline unit tests).
        """
        prev = self.get_latest_snapshot(symbol)
        dex = symbol.split(":", 1)[0] if ":" in symbol else None
        try:
            mids = self.client.fetch_all_mids(dex=dex)
            mid = mids.get(symbol)
            if mid is None or mid <= 0:
                return prev
            bid = ask = imbalance = spread_bps = None
            try:
                l2 = self.client.fetch_l2_book(symbol)
                bid = l2["bid"]
                ask = l2["ask"]
                imbalance = l2["imbalance"]
                spread_bps = l2["spread_bps"]
            except Exception as exc:
                logger.warning("refresh_symbol_l2_failed", symbol=symbol, error=str(exc))

            now = datetime.now(timezone.utc)
            snap = MarketSnapshot(
                symbol=symbol,
                mid_price=mid,
                bid_price=bid if bid is not None else (prev.get("bid_price") if prev else None),
                ask_price=ask if ask is not None else (prev.get("ask_price") if prev else None),
                mark_price=mid,
                oracle_price=prev.get("oracle_price") if prev else None,
                funding_rate=prev.get("funding_rate") if prev else None,
                open_interest=prev.get("open_interest") if prev else None,
                volume_24h=prev.get("volume_24h") if prev else None,
                orderbook_imbalance=imbalance if imbalance is not None else (prev.get("orderbook_imbalance") if prev else None),
                spread_bps=spread_bps if spread_bps is not None else (prev.get("spread_bps") if prev else None),
                is_stale=False,
                source="hyperliquid:refresh" if not dex else f"hyperliquid:{dex}:refresh",
                observed_at=now,
            )
            self.db.add(snap)
            self.db.commit()
            return self.get_latest_snapshot(symbol)
        except Exception as exc:
            logger.warning("refresh_symbol_snapshot_failed", symbol=symbol, error=str(exc))
            return prev

    def prune_old_snapshots(
        self,
        retention_days: Optional[int] = None,
        batch_size: int = 5000,
    ) -> int:
        """
        Safely prune MarketSnapshot rows older than `retention_days` (default 7 days) in bounded
        batches. Never deletes candles, proposals, orders, positions, or audit events.
        """
        days = retention_days if retention_days is not None else self.settings.market_snapshot_retention_days
        if days <= 0:
            return 0
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        total_deleted = 0
        while True:
            ids = list(
                self.db.execute(
                    select(MarketSnapshot.id)
                    .where(MarketSnapshot.observed_at < cutoff)
                    .limit(batch_size)
                )
                .scalars()
                .all()
            )
            if not ids:
                break
            self.db.execute(delete(MarketSnapshot).where(MarketSnapshot.id.in_(ids)))
            self.db.commit()
            total_deleted += len(ids)
            if len(ids) < batch_size:
                break
        if total_deleted > 0:
            logger.info("pruned_old_market_snapshots", deleted=total_deleted, retention_days=days)
        return total_deleted

    def get_candles(self, symbol: str, interval: str = "1h", limit: int = 200) -> list[dict]:
        rows = list(
            self.db.execute(
                select(Candle)
                .where(Candle.symbol == symbol, Candle.interval == interval)
                .order_by(desc(Candle.open_time))
                .limit(limit)
            )
            .scalars()
            .all()
        )
        rows.reverse()
        return [
            {
                "open_time": r.open_time.isoformat(),
                "close_time": r.close_time.isoformat(),
                "open": r.open,
                "high": r.high,
                "low": r.low,
                "close": r.close,
                "volume": r.volume,
                "trade_count": r.trade_count,
            }
            for r in rows
        ]

    def get_instruments_by_class(self, asset_class: Optional[str] = None) -> list[Instrument]:
        stmt = select(Instrument).where(Instrument.is_active == True)  # noqa: E712
        if asset_class:
            stmt = stmt.where(Instrument.asset_class == asset_class)
        return list(self.db.execute(stmt.order_by(Instrument.symbol.asc())).scalars().all())
