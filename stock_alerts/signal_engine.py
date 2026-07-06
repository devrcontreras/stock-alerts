"""Signal detection rules and bullish bias scoring."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

import structlog

from stock_alerts.config import AppConfig
from stock_alerts.data_engine import TickerSnapshot
from stock_alerts.indicators import (
    compute_rvol,
    extension_risk_score,
    gap_pct,
    higher_highs_higher_lows,
    momentum_pct,
    normalize_momentum,
    normalize_rvol,
    relative_strength,
    spread_pct,
    trend_alignment_score,
    bullish_volume_pattern,
)

logger = structlog.get_logger(__name__)


class AlertLevel(str, Enum):
    NONE = "NONE"
    WATCH = "WATCH"
    ALERTA_FUERTE = "ALERTA_FUERTE"


@dataclass
class DetectionFlags:
    rvol_triggered: bool = False
    atr_range_triggered: bool = False
    gap_triggered: bool = False
    momentum_triggered: bool = False
    rvol_value: float = 0.0
    atr_range_ratio: float = 0.0
    gap_value: float | None = None
    momentum_value: float | None = None


@dataclass
class SignalResult:
    symbol: str
    score: float
    level: AlertLevel
    flags: DetectionFlags
    metrics: dict = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)


@dataclass
class SignalEngine:
    config: AppConfig
    _benchmark_return: float = 0.0

    def set_benchmark_return(self, ret: float) -> None:
        self._benchmark_return = ret

    def evaluate(self, snapshot: TickerSnapshot) -> SignalResult:
        thresholds = self.config.thresholds
        weights = self.config.scoring_weights
        candles = snapshot.candles
        state = snapshot.state
        baseline = snapshot.baseline

        flags = self._detect_extraordinary(snapshot)
        quality_ok, quality_reason = self._quality_filters(snapshot)
        if not quality_ok:
            return SignalResult(
                symbol=snapshot.symbol,
                score=0.0,
                level=AlertLevel.NONE,
                flags=flags,
                metrics={"quality_filter": quality_reason},
                reasons=[quality_reason],
            )

        extraordinary = any(
            [
                flags.rvol_triggered,
                flags.atr_range_triggered,
                flags.gap_triggered,
                flags.momentum_triggered,
            ]
        )
        if not extraordinary:
            return SignalResult(
                symbol=snapshot.symbol,
                score=0.0,
                level=AlertLevel.NONE,
                flags=flags,
            )

        closes = [c.close for c in candles]
        mom = momentum_pct(closes, thresholds.momentum_bars) or 0.0
        rvol_norm = normalize_rvol(flags.rvol_value)
        momentum_score = normalize_momentum(abs(mom))

        hh_hl = higher_highs_higher_lows(candles, thresholds.trend_bars)
        trend_score = trend_alignment_score(
            price=snapshot.price,
            ema9=state.get("ema9"),
            ema20=state.get("ema20"),
            vwap_val=state.get("vwap"),
            hh_hl=hh_hl,
            macd_bullish=state.get("macd_bullish_cross", False),
            macd_expanding=state.get("macd_histogram_expanding", False),
        )

        ticker_return = mom
        rs_score = max(relative_strength(ticker_return, self._benchmark_return), 0.0)

        rsi_val = state.get("rsi")
        ext_risk = extension_risk_score(rsi_val, thresholds.rsi_upper_risk)

        vol_pattern = bullish_volume_pattern(candles, thresholds.trend_bars)
        trend_score = min(trend_score + vol_pattern * 0.2, 1.0)

        score = (
            weights.rvol * rvol_norm
            + weights.momentum * momentum_score
            + weights.trend_alignment * trend_score
            + weights.relative_strength * rs_score
            - weights.extension_risk * ext_risk
        )
        score = max(min(score, 1.0), 0.0)

        level = AlertLevel.NONE
        if score >= thresholds.score_strong:
            level = AlertLevel.ALERTA_FUERTE
        elif score >= thresholds.score_watch:
            level = AlertLevel.WATCH

        reasons = self._build_reasons(flags, state, snapshot, hh_hl)

        metrics = {
            "price": snapshot.price,
            "score": round(score, 3),
            "rvol": round(flags.rvol_value, 2),
            "rvol_norm": round(rvol_norm, 3),
            "momentum_pct": round(mom, 2),
            "gap_pct": flags.gap_value,
            "rsi": rsi_val,
            "ema9": state.get("ema9"),
            "ema20": state.get("ema20"),
            "vwap": state.get("vwap"),
            "atr": state.get("atr"),
            "atr_range_ratio": round(flags.atr_range_ratio, 2),
            "trend_score": round(trend_score, 3),
            "relative_strength": round(rs_score, 3),
            "extension_risk": round(ext_risk, 3),
            "day_volume": snapshot.day_volume,
            "timeframe_seconds": self.config.candles.timeframe_seconds,
        }

        return SignalResult(
            symbol=snapshot.symbol,
            score=score,
            level=level,
            flags=flags,
            metrics=metrics,
            reasons=reasons,
        )

    def _detect_extraordinary(self, snapshot: TickerSnapshot) -> DetectionFlags:
        t = self.config.thresholds
        candles = snapshot.candles
        baseline = snapshot.baseline
        state = snapshot.state
        flags = DetectionFlags()

        avg_vol = baseline.get("avg_daily_volume", 0) or baseline.get("avg_volume", 0)
        hourly_avg = baseline.get("hourly_avg_volume", {})
        hour = None
        if candles:
            from datetime import datetime, timezone

            hour = datetime.fromtimestamp(candles[-1].timestamp, tz=timezone.utc).hour

        candle_vol = candles[-1].volume if candles else 0
        day_vol = snapshot.day_volume or candle_vol
        flags.rvol_value = compute_rvol(day_vol, avg_vol, hour, hourly_avg)
        flags.rvol_triggered = flags.rvol_value >= t.rvol_min

        atr_val = state.get("atr") or baseline.get("atr")
        if candles and atr_val and atr_val > 0:
            current = candles[-1]
            bar_range = current.high - current.low
            flags.atr_range_ratio = bar_range / atr_val
            flags.atr_range_triggered = flags.atr_range_ratio >= t.atr_multiplier

        prev_close = baseline.get("prev_close")
        if candles and prev_close:
            g = gap_pct(candles[0].open, prev_close)
            flags.gap_value = g
            if g is not None and abs(g) >= t.gap_min_pct:
                if snapshot.day_volume >= t.gap_min_volume:
                    flags.gap_triggered = True

        closes = [c.close for c in candles]
        mom = momentum_pct(closes, t.momentum_bars)
        flags.momentum_value = mom
        if mom is not None and abs(mom) >= t.momentum_min_pct:
            flags.momentum_triggered = True

        return flags

    def _quality_filters(self, snapshot: TickerSnapshot) -> tuple[bool, str]:
        t = self.config.thresholds
        baseline = snapshot.baseline

        avg_vol = baseline.get("avg_daily_volume", 0)
        if avg_vol and avg_vol < t.min_avg_daily_volume:
            return False, f"avg daily volume {avg_vol:.0f} below minimum"

        sp = spread_pct(snapshot.bid, snapshot.ask)
        if sp is not None and sp > t.max_spread_pct:
            return False, f"spread {sp:.2f}% exceeds max {t.max_spread_pct}%"

        rsi_val = snapshot.state.get("rsi")
        if rsi_val is not None and rsi_val > t.rsi_upper_risk:
            return False, f"RSI {rsi_val:.1f} in extreme overbought zone"

        return True, "ok"

    def _build_reasons(
        self,
        flags: DetectionFlags,
        state: dict,
        snapshot: TickerSnapshot,
        hh_hl: bool,
    ) -> list[str]:
        reasons: list[str] = []
        if flags.rvol_triggered:
            reasons.append(f"RVOL {flags.rvol_value:.1f}x")
        if flags.atr_range_triggered:
            reasons.append(f"Range {flags.atr_range_ratio:.1f}x ATR")
        if flags.gap_triggered and flags.gap_value is not None:
            reasons.append(f"Gap {flags.gap_value:+.1f}%")
        if flags.momentum_triggered and flags.momentum_value is not None:
            reasons.append(f"Momentum {flags.momentum_value:+.1f}%")
        price = snapshot.price
        if state.get("ema9") and price > state["ema9"]:
            reasons.append("Price > EMA9")
        if state.get("vwap") and price > state["vwap"]:
            reasons.append("Price > VWAP")
        if hh_hl:
            reasons.append("Higher highs & higher lows")
        rsi_val = state.get("rsi")
        if rsi_val is not None:
            reasons.append(f"RSI {rsi_val:.1f}")
        return reasons
