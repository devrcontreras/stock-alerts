"""Redis persistence layer for intraday state and alert cooldowns."""

from __future__ import annotations

import json
import time
from typing import Any

import redis
import structlog

from stock_alerts.config import RedisConfig
from stock_alerts.indicators import Candle

logger = structlog.get_logger(__name__)


class RedisStore:
    KEY_CANDLES = "ticker:{symbol}:candles"
    KEY_BASELINE = "ticker:{symbol}:baseline"
    KEY_STATE = "ticker:{symbol}:state"
    KEY_LAST_ALERT = "ticker:{symbol}:last_alert"
    KEY_WATCHLIST = "system:tickers_watchlist"

    def __init__(self, config: RedisConfig):
        self.config = config
        self._client: redis.Redis | None = None
        self._backoff = 1.0

    @property
    def client(self) -> redis.Redis:
        if self._client is None:
            raise RuntimeError("Redis not connected")
        return self._client

    def connect(self) -> None:
        self._client = redis.Redis(
            host=self.config.host,
            port=self.config.port,
            db=self.config.db,
            password=self.config.password,
            decode_responses=True,
            socket_connect_timeout=5,
            retry_on_timeout=True,
        )
        self._client.ping()
        self._backoff = 1.0
        logger.info("redis_connected", host=self.config.host, port=self.config.port)

    def reconnect_with_backoff(self) -> bool:
        max_wait = 60.0
        try:
            if self._client:
                self._client.ping()
                return True
        except redis.RedisError:
            pass
        wait = min(self._backoff, max_wait)
        logger.warning("redis_reconnecting", wait_seconds=wait)
        time.sleep(wait)
        self._backoff = min(self._backoff * 2, max_wait)
        try:
            self.connect()
            return True
        except redis.RedisError as exc:
            logger.error("redis_reconnect_failed", error=str(exc))
            return False

    def _ttl(self) -> int:
        return self.config.intraday_ttl_seconds

    def save_candles(self, symbol: str, candles: list[Candle]) -> None:
        key = self.KEY_CANDLES.format(symbol=symbol)
        trimmed = candles[-self.config.candle_max_count :]
        payload = json.dumps([c.to_dict() for c in trimmed])
        pipe = self.client.pipeline()
        pipe.set(key, payload, ex=self._ttl())
        pipe.execute()

    def load_candles(self, symbol: str) -> list[Candle]:
        key = self.KEY_CANDLES.format(symbol=symbol)
        raw = self.client.get(key)
        if not raw:
            return []
        return [Candle.from_dict(d) for d in json.loads(raw)]

    def save_baseline(self, symbol: str, baseline: dict[str, Any]) -> None:
        key = self.KEY_BASELINE.format(symbol=symbol)
        self.client.set(key, json.dumps(baseline), ex=self._ttl() * 2)

    def load_baseline(self, symbol: str) -> dict[str, Any]:
        key = self.KEY_BASELINE.format(symbol=symbol)
        raw = self.client.get(key)
        return json.loads(raw) if raw else {}

    def save_state(self, symbol: str, state: dict[str, Any]) -> None:
        key = self.KEY_STATE.format(symbol=symbol)
        self.client.set(key, json.dumps(state), ex=self._ttl())

    def load_state(self, symbol: str) -> dict[str, Any]:
        key = self.KEY_STATE.format(symbol=symbol)
        raw = self.client.get(key)
        return json.loads(raw) if raw else {}

    def save_last_alert(self, symbol: str, score: float, level: str) -> None:
        key = self.KEY_LAST_ALERT.format(symbol=symbol)
        payload = {"timestamp": time.time(), "score": score, "level": level}
        self.client.set(key, json.dumps(payload), ex=self._ttl())

    def load_last_alert(self, symbol: str) -> dict[str, Any] | None:
        key = self.KEY_LAST_ALERT.format(symbol=symbol)
        raw = self.client.get(key)
        return json.loads(raw) if raw else None

    def get_watchlist(self, key: str | None = None) -> list[str]:
        redis_key = key or self.KEY_WATCHLIST
        members = self.client.smembers(redis_key)
        if members:
            return sorted(m.upper() for m in members)
        raw = self.client.get(redis_key)
        if raw:
            data = json.loads(raw)
            if isinstance(data, list):
                return sorted(s.upper() for s in data)
        return []

    def set_watchlist(self, tickers: list[str], key: str | None = None) -> None:
        redis_key = key or self.KEY_WATCHLIST
        normalized = {t.upper() for t in tickers}
        pipe = self.client.pipeline()
        pipe.delete(redis_key)
        if normalized:
            pipe.sadd(redis_key, *normalized)
        pipe.execute()

    def batch_save_ticker_data(
        self,
        symbol: str,
        candles: list[Candle] | None = None,
        state: dict[str, Any] | None = None,
    ) -> None:
        pipe = self.client.pipeline()
        ttl = self._ttl()
        if candles is not None:
            key = self.KEY_CANDLES.format(symbol=symbol)
            trimmed = candles[-self.config.candle_max_count :]
            pipe.set(key, json.dumps([c.to_dict() for c in trimmed]), ex=ttl)
        if state is not None:
            key = self.KEY_STATE.format(symbol=symbol)
            pipe.set(key, json.dumps(state), ex=ttl)
        pipe.execute()
