"""Pure indicator and candle aggregation logic (no I/O)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Sequence


@dataclass
class Candle:
    timestamp: int  # unix seconds, bucket start
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0

    def to_dict(self) -> dict:
        return {
            "timestamp": self.timestamp,
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "volume": self.volume,
        }

    @classmethod
    def from_dict(cls, data: dict) -> Candle:
        return cls(
            timestamp=int(data["timestamp"]),
            open=float(data["open"]),
            high=float(data["high"]),
            low=float(data["low"]),
            close=float(data["close"]),
            volume=float(data.get("volume", 0)),
        )


@dataclass
class Bar5Sec:
    timestamp: int
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass
class CandleAggregator:
    """Aggregate 5-second IB bars into configurable timeframe candles."""

    timeframe_seconds: int
    _current: Candle | None = field(default=None, init=False, repr=False)

    def bucket_start(self, ts: int) -> int:
        return (ts // self.timeframe_seconds) * self.timeframe_seconds

    def update_timeframe(self, timeframe_seconds: int) -> None:
        self.timeframe_seconds = timeframe_seconds
        self._current = None

    def ingest(self, bar: Bar5Sec) -> Candle | None:
        """Ingest a 5-sec bar; returns completed candle when bucket rolls."""
        bucket = self.bucket_start(bar.timestamp)
        completed: Candle | None = None

        if self._current is None:
            self._current = Candle(
                timestamp=bucket,
                open=bar.open,
                high=bar.high,
                low=bar.low,
                close=bar.close,
                volume=bar.volume,
            )
            return None

        if bucket > self._current.timestamp:
            completed = self._current
            self._current = Candle(
                timestamp=bucket,
                open=bar.open,
                high=bar.high,
                low=bar.low,
                close=bar.close,
                volume=bar.volume,
            )
            return completed

        c = self._current
        c.high = max(c.high, bar.high)
        c.low = min(c.low, bar.low)
        c.close = bar.close
        c.volume += bar.volume
        return None


def ema(values: Sequence[float], period: int) -> list[float | None]:
    if period <= 0 or not values:
        return [None] * len(values)
    result: list[float | None] = [None] * len(values)
    k = 2 / (period + 1)
    ema_val: float | None = None
    for i, v in enumerate(values):
        if ema_val is None:
            if i + 1 >= period:
                ema_val = sum(values[i + 1 - period : i + 1]) / period
                result[i] = ema_val
        else:
            ema_val = v * k + ema_val * (1 - k)
            result[i] = ema_val
    return result


def rsi(closes: Sequence[float], period: int = 14) -> list[float | None]:
    if len(closes) < period + 1:
        return [None] * len(closes)
    result: list[float | None] = [None] * len(closes)
    gains: list[float] = []
    losses: list[float] = []
    for i in range(1, len(closes)):
        delta = closes[i] - closes[i - 1]
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    if avg_loss == 0:
        result[period] = 100.0
    else:
        rs = avg_gain / avg_loss
        result[period] = 100 - (100 / (1 + rs))
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        idx = i + 1
        if avg_loss == 0:
            result[idx] = 100.0
        else:
            rs = avg_gain / avg_loss
            result[idx] = 100 - (100 / (1 + rs))
    return result


def macd(
    closes: Sequence[float],
    fast: int = 12,
    slow: int = 26,
    signal_period: int = 9,
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    ema_fast = ema(closes, fast)
    ema_slow = ema(closes, slow)
    macd_line: list[float | None] = [None] * len(closes)
    macd_values: list[float] = []
    macd_indices: list[int] = []
    for i in range(len(closes)):
        if ema_fast[i] is not None and ema_slow[i] is not None:
            val = ema_fast[i] - ema_slow[i]  # type: ignore[operator]
            macd_line[i] = val
            macd_values.append(val)
            macd_indices.append(i)
    signal_line: list[float | None] = [None] * len(closes)
    histogram: list[float | None] = [None] * len(closes)
    if macd_values:
        sig = ema(macd_values, signal_period)
        for j, idx in enumerate(macd_indices):
            if sig[j] is not None:
                signal_line[idx] = sig[j]
                if macd_line[idx] is not None:
                    histogram[idx] = macd_line[idx] - sig[j]  # type: ignore[operator]
    return macd_line, signal_line, histogram


def atr(candles: Sequence[Candle], period: int = 14) -> float | None:
    if len(candles) < period + 1:
        return None
    trs: list[float] = []
    for i in range(1, len(candles)):
        prev_close = candles[i - 1].close
        tr = max(
            candles[i].high - candles[i].low,
            abs(candles[i].high - prev_close),
            abs(candles[i].low - prev_close),
        )
        trs.append(tr)
    if len(trs) < period:
        return None
    return sum(trs[-period:]) / period


def vwap(candles: Sequence[Candle]) -> float | None:
    total_pv = 0.0
    total_vol = 0.0
    for c in candles:
        typical = (c.high + c.low + c.close) / 3
        total_pv += typical * c.volume
        total_vol += c.volume
    if total_vol <= 0:
        return None
    return total_pv / total_vol


def compute_rvol(
    current_volume: float,
    avg_volume: float,
    hour_of_day: int | None = None,
    hourly_avg: dict[int, float] | None = None,
) -> float:
    """Relative volume vs historical average (optionally hour-adjusted)."""
    baseline = avg_volume
    if hourly_avg and hour_of_day is not None and hour_of_day in hourly_avg:
        baseline = hourly_avg[hour_of_day]
    if baseline <= 0:
        return 0.0
    return current_volume / baseline


def momentum_pct(closes: Sequence[float], bars: int) -> float | None:
    if len(closes) < bars + 1:
        return None
    start = closes[-(bars + 1)]
    end = closes[-1]
    if start == 0:
        return None
    return ((end - start) / start) * 100


def gap_pct(current_open: float, prev_close: float) -> float | None:
    if prev_close == 0:
        return None
    return ((current_open - prev_close) / prev_close) * 100


def higher_highs_higher_lows(candles: Sequence[Candle], n: int) -> bool:
    if len(candles) < n:
        return False
    window = candles[-n:]
    highs = [c.high for c in window]
    lows = [c.low for c in window]
    return all(highs[i] > highs[i - 1] for i in range(1, n)) and all(
        lows[i] > lows[i - 1] for i in range(1, n)
    )


def bullish_volume_pattern(candles: Sequence[Candle], n: int = 5) -> float:
    """Score 0-1: rising volume on up candles vs falling on down candles."""
    if len(candles) < n + 1:
        return 0.0
    window = candles[-n:]
    up_vol = 0.0
    down_vol = 0.0
    up_count = 0
    down_count = 0
    for c in window:
        if c.close >= c.open:
            up_vol += c.volume
            up_count += 1
        else:
            down_vol += c.volume
            down_count += 1
    if up_count == 0:
        return 0.0
    avg_up = up_vol / up_count
    avg_down = down_vol / down_count if down_count else 0.0
    if avg_down == 0:
        return 1.0 if avg_up > 0 else 0.0
    ratio = avg_up / avg_down
    return min(ratio / 2.0, 1.0)


def relative_strength(ticker_return: float, benchmark_return: float) -> float:
    """Normalized RS vs benchmark; positive = outperforming."""
    diff = ticker_return - benchmark_return
    return max(min(diff / 5.0, 1.0), -1.0)


def normalize_rvol(rvol: float, cap: float = 5.0) -> float:
    if rvol <= 0:
        return 0.0
    return min(rvol / cap, 1.0)


def normalize_momentum(momentum: float, cap: float = 5.0) -> float:
    if momentum <= 0:
        return 0.0
    return min(momentum / cap, 1.0)


def trend_alignment_score(
    price: float,
    ema9: float | None,
    ema20: float | None,
    vwap_val: float | None,
    hh_hl: bool,
    macd_bullish: bool,
    macd_expanding: bool,
) -> float:
    score = 0.0
    checks = 0
    if ema9 is not None:
        checks += 1
        if price > ema9:
            score += 1
    if ema20 is not None:
        checks += 1
        if price > ema20:
            score += 1
    if vwap_val is not None:
        checks += 1
        if price > vwap_val:
            score += 1
    if hh_hl:
        score += 1
        checks += 1
    if macd_bullish:
        score += 0.5
        checks += 1
    if macd_expanding:
        score += 0.5
        checks += 1
    if checks == 0:
        return 0.0
    return min(score / max(checks, 1), 1.0)


def extension_risk_score(rsi_val: float | None, rsi_upper: float = 80.0) -> float:
    if rsi_val is None:
        return 0.0
    if rsi_val >= rsi_upper:
        return min((rsi_val - rsi_upper) / 20.0 + 0.5, 1.0)
    if rsi_val > 70:
        return (rsi_val - 70) / 20.0 * 0.3
    return 0.0


def macd_bullish_cross(
    macd_line: Sequence[float | None],
    signal_line: Sequence[float | None],
    lookback: int = 3,
) -> bool:
    for i in range(max(1, len(macd_line) - lookback), len(macd_line)):
        prev = i - 1
        if (
            macd_line[prev] is not None
            and signal_line[prev] is not None
            and macd_line[i] is not None
            and signal_line[i] is not None
        ):
            if macd_line[prev] <= signal_line[prev] and macd_line[i] > signal_line[i]:
                return True
    return False


def macd_histogram_expanding(histogram: Sequence[float | None], lookback: int = 3) -> bool:
    vals = [h for h in histogram[-lookback:] if h is not None]
    if len(vals) < 2:
        return False
    return vals[-1] > vals[-2] > 0


def spread_pct(bid: float | None, ask: float | None) -> float | None:
    if bid is None or ask is None or bid <= 0:
        return None
    mid = (bid + ask) / 2
    if mid <= 0:
        return None
    return ((ask - bid) / mid) * 100


def safe_last(values: Sequence[float | None]) -> float | None:
    for v in reversed(values):
        if v is not None and not math.isnan(v):
            return v
    return None
