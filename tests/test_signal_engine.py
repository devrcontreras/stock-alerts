"""Unit tests for signal detection and scoring."""

from stock_alerts.config import AppConfig, ThresholdsConfig
from stock_alerts.data_engine import TickerSnapshot
from stock_alerts.indicators import Candle
from stock_alerts.signal_engine import AlertLevel, SignalEngine


def _snapshot(
    symbol: str = "AAPL",
    price: float = 150.0,
    rvol_baseline: float = 500_000,
    day_volume: float = 2_000_000,
    momentum_closes: list[float] | None = None,
) -> TickerSnapshot:
    closes = momentum_closes or [140, 142, 144, 146, 148, 150]
    candles = []
    for i, c in enumerate(closes):
        candles.append(
            Candle(
                timestamp=1_700_000_000 + i * 60,
                open=c - 0.5,
                high=c + 1.5,
                low=c - 1.0,
                close=c,
                volume=50_000,
            )
        )
    candles[-1] = Candle(
        timestamp=candles[-1].timestamp,
        open=candles[-1].open,
        high=candles[-1].high + 3,
        low=candles[-1].low,
        close=candles[-1].close,
        volume=200_000,
    )
    return TickerSnapshot(
        symbol=symbol,
        price=price,
        bid=149.9,
        ask=150.1,
        day_volume=day_volume,
        candles=candles,
        state={
            "ema9": 147.0,
            "ema20": 145.0,
            "rsi": 62.0,
            "vwap": 146.0,
            "atr": 2.0,
            "macd_bullish_cross": True,
            "macd_histogram_expanding": True,
            "day_high": 151.0,
        },
        baseline={
            "avg_daily_volume": rvol_baseline,
            "avg_volume": 20_000,
            "prev_close": 140.0,
            "atr": 2.0,
        },
    )


class TestSignalEngine:
    def test_no_alert_without_extraordinary_move(self):
        config = AppConfig()
        config.thresholds.rvol_min = 10.0
        config.thresholds.momentum_min_pct = 50.0
        config.thresholds.atr_multiplier = 10.0
        config.thresholds.gap_min_pct = 50.0
        engine = SignalEngine(config)
        snap = _snapshot(day_volume=100_000)
        snap.candles[-1] = Candle(
            timestamp=snap.candles[-1].timestamp,
            open=snap.candles[-1].open,
            high=snap.candles[-1].close + 0.2,
            low=snap.candles[-1].close - 0.2,
            close=snap.candles[-1].close,
            volume=1000,
        )
        result = engine.evaluate(snap)
        assert result.level == AlertLevel.NONE

    def test_watch_alert_on_strong_setup(self):
        config = AppConfig()
        config.thresholds.rvol_min = 2.0
        config.thresholds.score_watch = 0.35
        config.thresholds.score_strong = 0.85
        engine = SignalEngine(config)
        engine.set_benchmark_return(0.5)
        snap = _snapshot(day_volume=3_000_000)
        result = engine.evaluate(snap)
        assert result.flags.rvol_triggered is True
        assert result.score > 0
        assert result.level in (AlertLevel.WATCH, AlertLevel.ALERTA_FUERTE)

    def test_quality_filter_rejects_illiquid(self):
        config = AppConfig()
        config.thresholds.min_avg_daily_volume = 10_000_000
        engine = SignalEngine(config)
        snap = _snapshot(rvol_baseline=100_000)
        result = engine.evaluate(snap)
        assert result.level == AlertLevel.NONE
        assert "volume" in result.reasons[0].lower()

    def test_quality_filter_rejects_wide_spread(self):
        config = AppConfig()
        config.thresholds.max_spread_pct = 0.01
        engine = SignalEngine(config)
        snap = _snapshot()
        snap.bid = 140.0
        snap.ask = 160.0
        result = engine.evaluate(snap)
        assert result.level == AlertLevel.NONE
