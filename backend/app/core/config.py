from functools import lru_cache
from typing import Literal
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "AI Multi-Agent Personal Trading Fund"
    environment: str = "development"
    log_level: str = "INFO"

    # Security & Auth
    secret_key: SecretStr = Field(
        default=SecretStr("dev-only-insecure-secret-key-change-in-production-64chars")
    )
    encryption_key: SecretStr = Field(
        default=SecretStr("dev-only-separate-encryption-key-change-in-production-64c")
    )
    owner_username: str = "admin"
    owner_password: SecretStr = Field(default=SecretStr("admin-change-me"))
    access_token_expire_minutes: int = 720
    api_rate_limit_per_minute: int = 120

    # Database
    database_url: str = "sqlite:///./trading_fund.db"

    # Execution Mode — LIVE is strictly disabled by default
    trading_mode: Literal["PAPER", "TESTNET", "LIVE"] = "PAPER"
    enable_live_trading: bool = False
    live_trading_owner_confirmation: str = ""

    # Paper Trading
    paper_initial_equity: float = 10000.0
    paper_min_observation_days: int = 14
    paper_min_trade_sample: int = 30
    paper_default_maker_fee_bps: float = 1.5
    paper_default_taker_fee_bps: float = 4.5
    paper_default_slippage_bps: float = 3.0

    # Deterministic Risk Controls (code-enforced; AI agents CANNOT alter these)
    risk_per_trade_pct: float = 0.25
    max_total_open_risk_pct: float = 1.0
    max_daily_loss_pct: float = 1.5
    max_weekly_loss_pct: float = 4.0
    max_drawdown_pct: float = 5.0
    max_concurrent_positions: int = 3
    max_leverage: float = 2.0
    max_exposure_per_instrument_pct: float = 25.0
    max_correlated_positions: int = 2
    max_slippage_pct: float = 0.25
    min_liquidation_distance_pct: float = 15.0

    # Hyperliquid Market Data
    hyperliquid_network: Literal["mainnet", "testnet"] = "mainnet"
    hyperliquid_api_url: str = "https://api.hyperliquid.xyz"
    hyperliquid_testnet_api_url: str = "https://api.hyperliquid-testnet.xyz"
    market_data_stale_seconds: int = 120
    market_data_poll_interval_seconds: int = 30
    market_snapshot_retention_days: int = 7

    # Isolated Execution Credentials (ONLY accessed by ExecutionService)
    hyperliquid_account_address: str = ""
    hyperliquid_api_wallet_address: str = ""
    hyperliquid_api_wallet_private_key: SecretStr = Field(default=SecretStr(""))

    # LLM Provider Configuration
    llm_default_provider: Literal[
        "none", "openai", "anthropic", "gemini", "ollama", "openai_compatible"
    ] = "none"
    llm_default_model: str = "gpt-4o-mini"
    llm_api_key: SecretStr = Field(default=SecretStr(""))
    gemini_api_key: SecretStr = Field(default=SecretStr(""))
    llm_base_url: str = ""
    ollama_base_url: str = "http://localhost:11434"
    allow_local_ai_fallback: bool = True
    ollama_fallback_model: str = "qwen2.5:3b"

    # Phase 1 Shadow-Mode Rollout Flags & Quota Controls (Control remains frozen by default)
    enable_phase1_shadow_mode: bool = True
    enable_v2_judge_context: bool = False
    enable_v2_boss_allocator: bool = False
    enable_stream_b_ai_discovery: bool = False
    llm_daily_total_budget: int = 500
    llm_control_reserved_calls_per_day: int = 300
    shadow_max_llm_calls_per_day: int = 150
    shadow_max_llm_calls_per_cycle: int = 10
    shadow_timeout_seconds: int = 120
    wave_max_signal_age_seconds: int = 180

    # Phase 2: Stream B (AI discovery) — PAPER-only, isolated virtual ledger. OFF by default.
    stream_b_initial_equity: float = 10000.0
    stream_b_max_llm_calls_per_cycle: int = 3
    stream_b_max_hypotheses_per_analyst: int = 2
    stream_b_min_stop_atr_mult: float = 1.0
    stream_b_max_stop_atr_mult: float = 3.0
    stream_b_min_rr: float = 1.5
    stream_b_max_rr: float = 3.0

    # Optional Per-Agent Model Overrides (format: "provider:model")
    agent_model_boss: str = ""
    agent_model_hunter: str = ""
    agent_model_oracle: str = ""
    agent_model_miner: str = ""
    agent_model_guard: str = ""
    agent_model_judge_bull: str = ""
    agent_model_judge_bear: str = ""
    agent_model_judge_adjudicator: str = ""
    agent_model_banker: str = ""
    agent_model_sniper: str = ""
    agent_model_scribe: str = ""

    def get_agent_model_spec(self, agent_name: str) -> tuple[str, str]:
        """Return (provider, model) for a specific agent."""
        attr = f"agent_model_{agent_name.lower()}"
        override = getattr(self, attr, "")
        if override and ":" in override:
            provider, model = override.split(":", 1)
            return provider.strip(), model.strip()
        return self.llm_default_provider, self.llm_default_model

    def safe_public_dict(self) -> dict:
        """Return non-sensitive settings safe for API/UI/logs."""
        return {
            "app_name": self.app_name,
            "environment": self.environment,
            "trading_mode": self.trading_mode,
            "enable_live_trading": self.enable_live_trading,
            "paper_initial_equity": self.paper_initial_equity,
            "paper_min_observation_days": self.paper_min_observation_days,
            "paper_min_trade_sample": self.paper_min_trade_sample,
            "risk_limits": {
                "risk_per_trade_pct": self.risk_per_trade_pct,
                "max_total_open_risk_pct": self.max_total_open_risk_pct,
                "max_daily_loss_pct": self.max_daily_loss_pct,
                "max_weekly_loss_pct": self.max_weekly_loss_pct,
                "max_drawdown_pct": self.max_drawdown_pct,
                "max_concurrent_positions": self.max_concurrent_positions,
                "max_leverage": self.max_leverage,
                "max_exposure_per_instrument_pct": self.max_exposure_per_instrument_pct,
                "max_correlated_positions": self.max_correlated_positions,
                "max_slippage_pct": self.max_slippage_pct,
                "min_liquidation_distance_pct": self.min_liquidation_distance_pct,
            },
            "market_data": {
                "hyperliquid_network": self.hyperliquid_network,
                "stale_seconds": self.market_data_stale_seconds,
                "poll_interval_seconds": self.market_data_poll_interval_seconds,
            },
            "llm": {
                "default_provider": self.llm_default_provider,
                "default_model": self.llm_default_model,
                "has_api_key": bool(self.llm_api_key.get_secret_value()),
                "has_gemini_key": bool(self.gemini_api_key.get_secret_value()),
                "allow_local_ai_fallback": self.allow_local_ai_fallback,
                "ollama_fallback_model": self.ollama_fallback_model,
            },
            "execution": {
                "has_account_address": bool(self.hyperliquid_account_address),
                "has_api_wallet": bool(self.hyperliquid_api_wallet_address),
                "has_signing_key": bool(
                    self.hyperliquid_api_wallet_private_key.get_secret_value()
                ),
            },
            "phase1_shadow": {
                "enable_phase1_shadow_mode": self.enable_phase1_shadow_mode,
                "enable_v2_judge_context": self.enable_v2_judge_context,
                "enable_v2_boss_allocator": self.enable_v2_boss_allocator,
                "enable_stream_b_ai_discovery": self.enable_stream_b_ai_discovery,
                "llm_daily_total_budget": self.llm_daily_total_budget,
                "llm_control_reserved_calls_per_day": self.llm_control_reserved_calls_per_day,
                "shadow_max_llm_calls_per_day": self.shadow_max_llm_calls_per_day,
                "shadow_max_llm_calls_per_cycle": self.shadow_max_llm_calls_per_cycle,
                "wave_max_signal_age_seconds": self.wave_max_signal_age_seconds,
                "stream_b_max_llm_calls_per_cycle": self.stream_b_max_llm_calls_per_cycle,
            },
        }


@lru_cache
def get_settings() -> Settings:
    return Settings()
