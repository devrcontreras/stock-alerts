"""Tests for 5-second bar to candle aggregation."""

from stock_alerts.indicators import Bar5Sec, CandleAggregator


def test_three_minute_buckets():
    agg = CandleAggregator(180)
    base = (1_700_000_000 // 180) * 180
    completed = []
    for i in range(37):
        bar = Bar5Sec(
            timestamp=base + i * 5,
            open=50,
            high=51,
            low=49,
            close=50.5,
            volume=10,
        )
        c = agg.ingest(bar)
        if c:
            completed.append(c)
    assert len(completed) == 1
    assert completed[0].volume == 360
