"""Market data processing: candle aggregation, indicators, Redis persistence."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

import structlog

from stock_alerts.config import AppConfig
from stock_alerts.indicators import (
    Bar5Sec,
    Candle,
    CandleAggregator,
    atr,
    ema,
    macd,
    macd_bullish_cross,
    macd_histogram_expanding,
    rsi,
    safe_last,
    vwap,
)
from stock_alerts.redis_store import RedisStore

logger = structlog.get_logger(__name__)


@dataclass
class TickerSnapshot:
    symbol: str
    price: float
    bid: float | None = None
    ask: float | None = None
    day_volume: float = 0.0
    candles: list[Candle] = field(default_factory=list)
    state: dict = field(default_factory=dict)
    baseline: dict = field(default_factory=dict)


@dataclass
class DataEngine:
    config: AppConfig
    store: RedisStore
    on_candle_complete: Callable[[TickerSnapshot], None] | None = None
    _aggregators: dict[str, CandleAggregator] = field(default_factory=dict, init=False)
    _candles: dict[str, list[Candle]] = field(default_factory=dict, init=False)
    _day_volume: dict[str, float] = field(default_factory=dict, init=False)
    _quotes: dict[str, dict] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        self._timeframe = self.config.candles.timeframe_seconds

    def update_timeframe(self, seconds: int) -> None:
        self.config.candles.timeframe_seconds = seconds
        self.config.candles.validate()
        self._timeframe = seconds
        for agg in self._aggregators.values():
            agg.update_timeframe(seconds)
        logger.info("candle_timeframe_updated", seconds=seconds)

    def register_symbol(self, symbol: str) -> None:
        symbol = symbol.upper()
        if symbol not in self._aggregators:
            self._aggregators[symbol] = CandleAggregator(self._timeframe)
        stored = self.store.load_candles(symbol)
        if stored:
            self._candles[symbol] = stored
        else:
            self._candles.setdefault(symbol, [])
        self._day_volume.setdefault(symbol, 0.0)

    def unregister_symbol(self, symbol: str) -> None:
        symbol = symbol.upper()
        self._aggregators.pop(symbol, None)
        self._candles.pop(symbol, None)
        self._day_volume.pop(symbol, None)
        self._quotes.pop(symbol, None)

    def set_baseline(self, symbol: str, baseline: dict) -> None:
        symbol = symbol.upper()
        self.store.save_baseline(symbol, baseline)

    def get_baseline(self, symbol: str) -> dict:
        symbol = symbol.upper()
        if symbol not in self._candles:
            return self.store.load_baseline(symbol)
        cached = self.store.load_baseline(symbol)
        return cached

    def ingest_realtime_bar(self, symbol: str, bar: Bar5Sec) -> TickerSnapshot | None:
        symbol = symbol.upper()
        if symbol not in self._aggregators:
            self.register_symbol(symbol)

        completed = self._aggregators[symbol].ingest(bar)
        candles = self._candles[symbol]
        if completed:
            candles.append(completed)
            self._recompute_indicators(symbol)
            snapshot = self.build_snapshot(symbol)
            self.store.batch_save_ticker_data(
                symbol, candles=candles, state=snapshot.state
            )
            if self.on_candle_complete:
                self.on_candle_complete(snapshot)
            return snapshot
        return None

    def ingest_tick(self, symbol: str, price: float, volume: float | None = None) -> None:
        symbol = symbol.upper()
        self._quotes.setdefault(symbol, {})
        self._quotes[symbol]["last"] = price
        if volume is not None:
            self._day_volume[symbol] = volume

    def ingest_quote(
        self,
        symbol: str,
        bid: float | None,
        ask: float | None,
        volume: float | None = None,
    ) -> None:
        symbol = symbol.upper()
        q = self._quotes.setdefault(symbol, {})
        if bid is not None:
            q["bid"] = bid
        if ask is not None:
            q["ask"] = ask
        if volume is not None:
            self._day_volume[symbol] = volume

    def seed_historical_candles(self, symbol: str, candles: list[Candle]) -> None:
        symbol = symbol.upper()
        self.register_symbol(symbol)
        self._candles[symbol] = candles[-self.config.redis.candle_max_count :]
        self._recompute_indicators(symbol)
        self.store.save_candles(symbol, self._candles[symbol])

    def _recompute_indicators(self, symbol: str) -> None:
        candles = self._candles[symbol]
        if not candles:
            return
        closes = [c.close for c in candles]
        ema9_vals = ema(closes, 9)
        ema20_vals = ema(closes, 20)
        rsi_vals = rsi(closes, 14)
        macd_line, signal_line, histogram = macd(closes)
        atr_val = atr(candles, 14)
        vwap_val = vwap(candles)
        day_high = max(c.high for c in candles)
        day_low = min(c.low for c in candles)

        state = {
            "ema9": safe_last(ema9_vals),
            "ema20": safe_last(ema20_vals),
            "rsi": safe_last(rsi_vals),
            "macd": safe_last(macd_line),
            "macd_signal": safe_last(signal_line),
            "macd_histogram": safe_last(histogram),
            "atr": atr_val,
            "vwap": vwap_val,
            "day_high": day_high,
            "day_low": day_low,
            "last_close": closes[-1],
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "macd_bullish_cross": macd_bullish_cross(macd_line, signal_line),
            "macd_histogram_expanding": macd_histogram_expanding(histogram),
        }
        self.store.save_state(symbol, state)

    def build_snapshot(self, symbol: str) -> TickerSnapshot:
        symbol = symbol.upper()
        candles = self._candles.get(symbol, [])
        state = self.store.load_state(symbol)
        baseline = self.store.load_baseline(symbol)
        quote = self._quotes.get(symbol, {})
        price = quote.get("last") or (candles[-1].close if candles else 0.0)
        return TickerSnapshot(
            symbol=symbol,
            price=price,
            bid=quote.get("bid"),
            ask=quote.get("ask"),
            day_volume=self._day_volume.get(symbol, 0.0),
            candles=candles,
            state=state,
            baseline=baseline,
        )

    def get_all_symbols(self) -> list[str]:
        return list(self._aggregators.keys())
