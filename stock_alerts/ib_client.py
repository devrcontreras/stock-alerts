"""Interactive Brokers Gateway client with reconnection and market data."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

import structlog
from ib_async import IB, RealTimeBarList, Stock, Ticker

from stock_alerts.config import AppConfig
from stock_alerts.indicators import Bar5Sec, Candle

logger = structlog.get_logger(__name__)


def _bar_timestamp(bar) -> int:
    dt = bar.time
    if isinstance(dt, datetime):
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    return int(time.time())


@dataclass
class IBClient:
    config: AppConfig
    on_realtime_bar: Callable[[str, Bar5Sec], None] | None = None
    on_quote_update: Callable[[str, Ticker], None] | None = None
    on_disconnected: Callable[[], None] | None = None
    on_reconnected: Callable[[], None] | None = None

    ib: IB = field(default_factory=IB, init=False)
    _subscribed: dict[str, Stock] = field(default_factory=dict, init=False)
    _tickers: dict[str, Ticker] = field(default_factory=dict, init=False)
    _rt_bars: dict[str, RealTimeBarList] = field(default_factory=dict, init=False)
    _connected: bool = field(default=False, init=False)
    _disconnected_at: float | None = field(default=None, init=False)
    _backoff: float = field(default=5.0, init=False)
    _reference_ticker: Ticker | None = field(default=None, init=False)
    _reference_open: float | None = field(default=None, init=False)

    def stock_contract(self, symbol: str) -> Stock:
        return Stock(symbol.upper(), "SMART", "USD")

    async def connect(self) -> bool:
        cfg = self.config.ib_gateway
        try:
            await self.ib.connectAsync(cfg.host, cfg.port, clientId=cfg.client_id)
            self.ib.reqMarketDataType(cfg.market_data_type)
            self._connected = True
            self._backoff = cfg.reconnect_base_seconds
            self._disconnected_at = None
            logger.info(
                "ib_connected",
                host=cfg.host,
                port=cfg.port,
                client_id=cfg.client_id,
            )
            return True
        except Exception as exc:
            logger.error("ib_connect_failed", error=str(exc))
            return False

    async def disconnect(self) -> None:
        if self.ib.isConnected():
            self.ib.disconnect()
        self._connected = False
        self._subscribed.clear()
        self._tickers.clear()
        self._rt_bars.clear()

    async def ensure_connected(self) -> bool:
        if self.ib.isConnected():
            return True
        cfg = self.config.ib_gateway
        wait = min(self._backoff, cfg.reconnect_max_seconds)
        logger.warning("ib_reconnecting", wait_seconds=wait)
        await asyncio.sleep(wait)
        ok = await self.connect()
        self._backoff = min(self._backoff * 2, cfg.reconnect_max_seconds)
        if ok and self.on_reconnected:
            self.on_reconnected()
        return ok

    def check_disconnect_duration(self) -> bool:
        """Return True if disconnected longer than max_reconnect_minutes."""
        if self.ib.isConnected():
            self._disconnected_at = None
            return False
        now = time.time()
        if self._disconnected_at is None:
            self._disconnected_at = now
            if self.on_disconnected:
                self.on_disconnected()
        elapsed_min = (now - self._disconnected_at) / 60
        max_min = self.config.ib_gateway.max_reconnect_minutes
        return elapsed_min >= max_min

    async def subscribe(self, symbol: str) -> None:
        symbol = symbol.upper()
        if symbol in self._subscribed:
            return
        max_lines = self.config.ib_gateway.max_concurrent_lines
        if len(self._subscribed) >= max_lines:
            logger.warning("ib_max_lines_reached", max_lines=max_lines, symbol=symbol)
            return

        contract = self.stock_contract(symbol)
        await self.ib.qualifyContractsAsync(contract)

        ticker = self.ib.reqMktData(contract, "", False, False)
        ticker.updateEvent += lambda t, s=symbol: self._handle_ticker(s, t)
        self._tickers[symbol] = ticker

        bars = self.ib.reqRealTimeBars(contract, 5, "TRADES", True)
        bars.updateEvent += lambda b, has_new, s=symbol: self._handle_rt_bars(s, b, has_new)
        self._rt_bars[symbol] = bars

        self._subscribed[symbol] = contract
        logger.info("ib_subscribed", symbol=symbol)

    async def unsubscribe(self, symbol: str) -> None:
        symbol = symbol.upper()
        contract = self._subscribed.pop(symbol, None)
        if contract is None:
            return
        ticker = self._tickers.pop(symbol, None)
        if ticker:
            self.ib.cancelMktData(contract)
        bars = self._rt_bars.pop(symbol, None)
        if bars:
            self.ib.cancelRealTimeBars(bars)
        logger.info("ib_unsubscribed", symbol=symbol)

    async def sync_subscriptions(self, symbols: list[str]) -> None:
        target = {s.upper() for s in symbols}
        current = set(self._subscribed.keys())
        for sym in current - target:
            await self.unsubscribe(sym)
        for sym in sorted(target - current):
            await self.subscribe(sym)
            await asyncio.sleep(0.05)

    async def subscribe_reference(self) -> None:
        ref = self.config.reference
        contract = Stock(ref.symbol, ref.exchange, ref.currency)
        await self.ib.qualifyContractsAsync(contract)
        self._reference_ticker = self.ib.reqMktData(contract, "", False, False)
        self._reference_ticker.updateEvent += self._handle_reference_ticker

    def reference_return_pct(self) -> float | None:
        t = self._reference_ticker
        if not t or not t.last:
            return None
        if self._reference_open is None:
            self._reference_open = t.last
            return 0.0
        if self._reference_open == 0:
            return None
        return ((t.last - self._reference_open) / self._reference_open) * 100

    def _handle_reference_ticker(self, ticker: Ticker) -> None:
        if self._reference_open is None and ticker.last:
            self._reference_open = ticker.last

    def _handle_ticker(self, symbol: str, ticker: Ticker) -> None:
        if self.on_quote_update:
            self.on_quote_update(symbol, ticker)

    def _handle_rt_bars(self, symbol: str, bars: RealTimeBarList, has_new: bool) -> None:
        if not has_new or not bars:
            return
        bar = bars[-1]
        b = Bar5Sec(
            timestamp=_bar_timestamp(bar),
            open=float(bar.open_),
            high=float(bar.high),
            low=float(bar.low),
            close=float(bar.close),
            volume=float(bar.volume),
        )
        if self.on_realtime_bar:
            self.on_realtime_bar(symbol, b)

    async def fetch_historical_baseline(self, symbol: str) -> dict:
        """Load historical data once for baselines (avg volume, ATR, prev close)."""
        contract = self.stock_contract(symbol)
        await self.ib.qualifyContractsAsync(contract)
        days = self.config.ib_gateway.historical_days
        tf = self.config.candles.timeframe_seconds
        bar_size = self._ib_bar_size(tf)

        bars = await self.ib.reqHistoricalDataAsync(
            contract,
            endDateTime="",
            durationStr=f"{days} D",
            barSizeSetting=bar_size,
            whatToShow="TRADES",
            useRTH=True,
            formatDate=2,
        )

        candles: list[Candle] = []
        hourly_volumes: dict[int, list[float]] = {}
        daily_volumes: list[float] = []

        for bar in bars:
            ts = _bar_timestamp(bar)
            c = Candle(
                timestamp=ts,
                open=float(bar.open),
                high=float(bar.high),
                low=float(bar.low),
                close=float(bar.close),
                volume=float(bar.volume),
            )
            candles.append(c)
            hour = datetime.fromtimestamp(ts, tz=timezone.utc).hour
            hourly_volumes.setdefault(hour, []).append(c.volume)

        from stock_alerts.indicators import atr

        atr_val = atr(candles, 14)
        avg_volume = sum(c.volume for c in candles) / len(candles) if candles else 0
        hourly_avg = {
            h: sum(vols) / len(vols) for h, vols in hourly_volumes.items() if vols
        }
        prev_close = candles[-1].close if candles else None

        daily_bars = await self.ib.reqHistoricalDataAsync(
            contract,
            endDateTime="",
            durationStr=f"{days} D",
            barSizeSetting="1 day",
            whatToShow="TRADES",
            useRTH=True,
            formatDate=2,
        )
        for bar in daily_bars:
            daily_volumes.append(float(bar.volume))
        avg_daily = sum(daily_volumes) / len(daily_volumes) if daily_volumes else avg_volume

        return {
            "avg_volume": avg_volume,
            "avg_daily_volume": avg_daily,
            "hourly_avg_volume": hourly_avg,
            "atr": atr_val,
            "prev_close": prev_close,
            "historical_candles_count": len(candles),
        }

    async def fetch_historical_candles(self, symbol: str, count: int = 100) -> list[Candle]:
        contract = self.stock_contract(symbol)
        await self.ib.qualifyContractsAsync(contract)
        tf = self.config.candles.timeframe_seconds
        bars = await self.ib.reqHistoricalDataAsync(
            contract,
            endDateTime="",
            durationStr="1 D",
            barSizeSetting=self._ib_bar_size(tf),
            whatToShow="TRADES",
            useRTH=True,
            formatDate=2,
        )
        candles = []
        for bar in bars[-count:]:
            candles.append(
                Candle(
                    timestamp=_bar_timestamp(bar),
                    open=float(bar.open),
                    high=float(bar.high),
                    low=float(bar.low),
                    close=float(bar.close),
                    volume=float(bar.volume),
                )
            )
        return candles

    @staticmethod
    def _ib_bar_size(seconds: int) -> str:
        mapping = {60: "1 min", 180: "3 mins", 300: "5 mins", 900: "15 mins"}
        return mapping.get(seconds, "1 min")

    def is_connected(self) -> bool:
        return self.ib.isConnected()
