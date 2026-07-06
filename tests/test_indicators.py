"""Unit tests for indicator calculations."""

from stock_alerts.indicators import (
    Bar5Sec,
    Candle,
    CandleAggregator,
    atr,
    ema,
    extension_risk_score,
    gap_pct,
    higher_highs_higher_lows,
    macd_bullish_cross,
    momentum_pct,
    normalize_rvol,
    rsi,
    trend_alignment_score,
    vwap,
)


def _candles(closes: list[float], volume: float = 1000.0) -> list[Candle]:
    result = []
    for i, close in enumerate(closes):
        result.append(
            Candle(
                timestamp=1_700_000_000 + i * 60,
                open=close - 0.5,
                high=close + 1.0,
                low=close - 1.0,
                close=close,
                volume=volume,
            )
        )
    return result


class TestCandleAggregator:
    def test_aggregates_5sec_to_1min(self):
        agg = CandleAggregator(60)
        completed = []
        base_ts = (1_700_000_000 // 60) * 60
        for i in range(13):
            bar = Bar5Sec(
                timestamp=base_ts + i * 5,
                open=100 + i * 0.1,
                high=101 + i * 0.1,
                low=99 + i * 0.1,
                close=100.5 + i * 0.1,
                volume=100,
            )
            c = agg.ingest(bar)
            if c:
                completed.append(c)
        assert len(completed) == 1
        assert completed[0].volume == 1200

    def test_timeframe_change_resets_bucket(self):
        agg = CandleAggregator(60)
        agg.update_timeframe(180)
        assert agg.timeframe_seconds == 180


class TestEMA:
    def test_ema_produces_values_after_period(self):
        closes = list(range(1, 31))
        values = ema(closes, 9)
        assert values[8] is not None
        assert values[-1] is not None


class TestRSI:
    def test_rsi_uptrend_above_50(self):
        closes = [100 + i * 0.5 for i in range(30)]
        values = rsi(closes, 14)
        last = [v for v in values if v is not None][-1]
        assert last > 50


class TestATR:
    def test_atr_positive(self):
        candles = _candles([100, 101, 102, 103, 104, 105, 106, 107, 108, 109, 110, 111, 112, 113, 114, 115])
        val = atr(candles, 14)
        assert val is not None
        assert val > 0


class TestVWAP:
    def test_vwap_weighted_by_volume(self):
        candles = [
            Candle(1, 10, 12, 9, 11, volume=100),
            Candle(2, 11, 13, 10, 12, volume=200),
        ]
        val = vwap(candles)
        assert val is not None
        assert 11 < val < 12


class TestMomentumAndGap:
    def test_momentum_pct(self):
        closes = [100, 101, 102, 103, 105]
        mom = momentum_pct(closes, 3)
        assert mom is not None
        assert mom > 0

    def test_gap_pct(self):
        g = gap_pct(105, 100)
        assert g == 5.0


class TestTrendHelpers:
    def test_higher_highs_higher_lows(self):
        candles = [
            Candle(1, 10, 11, 9, 10.5, 100),
            Candle(2, 10.5, 12, 10, 11.5, 100),
            Candle(3, 11.5, 13, 11, 12.5, 100),
        ]
        assert higher_highs_higher_lows(candles, 3) is True

    def test_normalize_rvol(self):
        assert normalize_rvol(2.5) == 0.5
        assert normalize_rvol(10, cap=5) == 1.0


class TestScoringHelpers:
    def test_trend_alignment_full(self):
        score = trend_alignment_score(
            price=110,
            ema9=105,
            ema20=100,
            vwap_val=102,
            hh_hl=True,
            macd_bullish=True,
            macd_expanding=True,
        )
        assert score > 0.7

    def test_extension_risk_high_rsi(self):
        assert extension_risk_score(85, 80) > 0.5
        assert extension_risk_score(60, 80) == 0.0

    def test_macd_bullish_cross_detected(self):
        macd_line = [None, -0.1, -0.05, 0.02, 0.05]
        signal_line = [None, 0.0, 0.0, 0.0, 0.01]
        assert macd_bullish_cross(macd_line, signal_line, lookback=3) is True
