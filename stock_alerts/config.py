"""Configuration loader for YAML + environment variables."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

_ENV_PATTERN = re.compile(r"\$\{([^}]+)\}")


def _resolve_env(value: Any) -> Any:
    if isinstance(value, str):

        def repl(match: re.Match[str]) -> str:
            key = match.group(1)
            return os.environ.get(key, "")

        return _ENV_PATTERN.sub(repl, value)
    if isinstance(value, dict):
        return {k: _resolve_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve_env(v) for v in value]
    return value


@dataclass
class IBGatewayConfig:
    host: str = "127.0.0.1"
    port: int = 4002
    client_id: int = 1
    market_data_type: int = 1
    max_reconnect_minutes: int = 30
    reconnect_base_seconds: float = 5.0
    reconnect_max_seconds: float = 300.0
    historical_days: int = 20
    max_concurrent_lines: int = 100


@dataclass
class RedisConfig:
    host: str = "localhost"
    port: int = 6379
    db: int = 0
    password: str | None = None
    candle_max_count: int = 500
    intraday_ttl_seconds: int = 86400


@dataclass
class SlackConfig:
    bot_token: str = ""
    channel: str = "stock-alerts"
    max_retries: int = 3
    retry_base_seconds: float = 2.0


@dataclass
class CandlesConfig:
    timeframe_seconds: int = 60

    def validate(self) -> None:
        allowed = {60, 180, 300, 900}
        if self.timeframe_seconds not in allowed:
            raise ValueError(
                f"timeframe_seconds must be one of {sorted(allowed)}, "
                f"got {self.timeframe_seconds}"
            )


@dataclass
class ThresholdsConfig:
    rvol_min: float = 2.0
    atr_multiplier: float = 1.5
    gap_min_pct: float = 1.0
    gap_min_volume: int = 10000
    momentum_bars: int = 5
    momentum_min_pct: float = 1.5
    rsi_upper_risk: float = 80.0
    rsi_lower_strength: float = 50.0
    rsi_upper_strength: float = 70.0
    alert_cooldown_minutes: int = 20
    min_avg_daily_volume: int = 500_000
    max_spread_pct: float = 0.5
    score_watch: float = 0.45
    score_strong: float = 0.70
    trend_bars: int = 5


@dataclass
class ScoringWeights:
    rvol: float = 0.25
    momentum: float = 0.20
    trend_alignment: float = 0.30
    relative_strength: float = 0.15
    extension_risk: float = 0.10


@dataclass
class WatchlistConfig:
    source: str = "redis"
    key: str = "system:tickers_watchlist"
    file_path: str = "watchlist.txt"
    refresh_seconds: int = 60


@dataclass
class ReferenceConfig:
    symbol: str = "SPY"
    exchange: str = "SMART"
    currency: str = "USD"


@dataclass
class LoggingConfig:
    level: str = "INFO"
    json: bool = False


@dataclass
class AppConfig:
    ib_gateway: IBGatewayConfig = field(default_factory=IBGatewayConfig)
    redis: RedisConfig = field(default_factory=RedisConfig)
    slack: SlackConfig = field(default_factory=SlackConfig)
    candles: CandlesConfig = field(default_factory=CandlesConfig)
    thresholds: ThresholdsConfig = field(default_factory=ThresholdsConfig)
    scoring_weights: ScoringWeights = field(default_factory=ScoringWeights)
    watchlist: WatchlistConfig = field(default_factory=WatchlistConfig)
    reference: ReferenceConfig = field(default_factory=ReferenceConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)


def _merge_dataclass(cls: type, data: dict[str, Any] | None) -> Any:
    if not data:
        return cls()
    fields = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
    filtered = {k: v for k, v in data.items() if k in fields}
    return cls(**filtered)


def load_config(
    config_path: str | Path | None = None,
    env_path: str | Path | None = None,
) -> AppConfig:
    """Load configuration from .env and YAML, with env var substitution."""
    load_dotenv(env_path or ".env")

    path = Path(config_path or "config.yaml")
    raw: dict[str, Any] = {}
    if path.exists():
        with path.open() as f:
            raw = yaml.safe_load(f) or {}
    raw = _resolve_env(raw)

    env_overrides = {
        "ib_gateway": {},
        "redis": {},
        "slack": {},
        "candles": {},
        "logging": {},
    }
    if os.getenv("IB_HOST"):
        env_overrides["ib_gateway"]["host"] = os.getenv("IB_HOST")
    if os.getenv("IB_PORT"):
        env_overrides["ib_gateway"]["port"] = int(os.getenv("IB_PORT", "4002"))
    if os.getenv("REDIS_HOST"):
        env_overrides["redis"]["host"] = os.getenv("REDIS_HOST")
    if os.getenv("REDIS_PORT"):
        env_overrides["redis"]["port"] = int(os.getenv("REDIS_PORT", "6379"))
    if os.getenv("SLACK_BOT_TOKEN"):
        env_overrides["slack"]["bot_token"] = os.getenv("SLACK_BOT_TOKEN")
    if os.getenv("SLACK_CHANNEL"):
        env_overrides["slack"]["channel"] = os.getenv("SLACK_CHANNEL")
    if os.getenv("CANDLE_TIMEFRAME_SECONDS"):
        env_overrides["candles"]["timeframe_seconds"] = int(
            os.getenv("CANDLE_TIMEFRAME_SECONDS", "60")
        )
    if os.getenv("LOG_LEVEL"):
        env_overrides["logging"]["level"] = os.getenv("LOG_LEVEL")

    for section, overrides in env_overrides.items():
        if overrides:
            raw.setdefault(section, {}).update(overrides)

    config = AppConfig(
        ib_gateway=_merge_dataclass(IBGatewayConfig, raw.get("ib_gateway")),
        redis=_merge_dataclass(RedisConfig, raw.get("redis")),
        slack=_merge_dataclass(SlackConfig, raw.get("slack")),
        candles=_merge_dataclass(CandlesConfig, raw.get("candles")),
        thresholds=_merge_dataclass(ThresholdsConfig, raw.get("thresholds")),
        scoring_weights=_merge_dataclass(ScoringWeights, raw.get("scoring_weights")),
        watchlist=_merge_dataclass(WatchlistConfig, raw.get("watchlist")),
        reference=_merge_dataclass(ReferenceConfig, raw.get("reference")),
        logging=_merge_dataclass(LoggingConfig, raw.get("logging")),
    )
    config.candles.validate()
    return config
