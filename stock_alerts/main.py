"""Main orchestrator: IB + Redis + signal engine + Slack."""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
import time
from pathlib import Path

import structlog

from stock_alerts.config import AppConfig, load_config
from stock_alerts.data_engine import DataEngine, TickerSnapshot
from stock_alerts.ib_client import IBClient
from stock_alerts.notifier import SlackNotifier
from stock_alerts.redis_store import RedisStore
from stock_alerts.signal_engine import AlertLevel, SignalEngine


def setup_logging(config: AppConfig) -> None:
    level = getattr(logging, config.logging.level.upper(), logging.INFO)
    logging.basicConfig(level=level, format="%(message)s")
    processors = [
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
    ]
    if config.logging.json:
        processors.append(structlog.processors.JSONRenderer())
    else:
        processors.append(structlog.dev.ConsoleRenderer())
    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
    )


class StockAlertsApp:
    def __init__(self, config: AppConfig):
        self.config = config
        self.log = structlog.get_logger("stock_alerts")
        self.store = RedisStore(config.redis)
        self.data_engine = DataEngine(config, self.store)
        self.signal_engine = SignalEngine(config)
        self.notifier = SlackNotifier(
            config.slack,
            self.store,
            cooldown_minutes=config.thresholds.alert_cooldown_minutes,
        )
        self.ib_client = IBClient(
            config,
            on_realtime_bar=self._on_realtime_bar,
            on_quote_update=self._on_quote_update,
            on_disconnected=self._on_ib_disconnected,
            on_reconnected=self._on_ib_reconnected,
        )
        self._running = False
        self._watchlist: list[str] = []
        self._last_watchlist_refresh = 0.0
        self._disconnect_notified = False

        self.data_engine.on_candle_complete = self._on_candle_complete

    def _on_realtime_bar(self, symbol: str, bar) -> None:
        try:
            self.data_engine.ingest_realtime_bar(symbol, bar)
        except Exception as exc:
            self.log.error("realtime_bar_error", symbol=symbol, error=str(exc))

    def _on_quote_update(self, symbol: str, ticker) -> None:
        try:
            last = ticker.last if ticker.last and ticker.last > 0 else None
            bid = ticker.bid if ticker.bid and ticker.bid > 0 else None
            ask = ticker.ask if ticker.ask and ticker.ask > 0 else None
            vol = ticker.volume if ticker.volume else None
            if last:
                self.data_engine.ingest_tick(symbol, last, vol)
            self.data_engine.ingest_quote(symbol, bid, ask, vol)
        except Exception as exc:
            self.log.error("quote_update_error", symbol=symbol, error=str(exc))

    def _on_candle_complete(self, snapshot: TickerSnapshot) -> None:
        ref_ret = self.ib_client.reference_return_pct()
        if ref_ret is not None:
            self.signal_engine.set_benchmark_return(ref_ret)
        result = self.signal_engine.evaluate(snapshot)
        if result.level != AlertLevel.NONE:
            self.log.info(
                "signal_detected",
                symbol=result.symbol,
                level=result.level.value,
                score=round(result.score, 3),
            )
            self.notifier.notify(result)

    def _on_ib_disconnected(self) -> None:
        self.log.warning("ib_connection_lost")
        if not self._disconnect_notified:
            self.notifier.notify_system(
                "Conexión a IB Gateway perdida. Reintentando reconexión..."
            )
            self._disconnect_notified = True

    def _on_ib_reconnected(self) -> None:
        self.log.info("ib_connection_restored")
        self.notifier.notify_system("Conexión a IB Gateway restaurada.")
        self._disconnect_notified = False

    def load_watchlist(self) -> list[str]:
        wl = self.config.watchlist
        if wl.source == "file":
            path = Path(wl.file_path)
            if path.exists():
                tickers = [
                    line.strip().upper()
                    for line in path.read_text().splitlines()
                    if line.strip() and not line.startswith("#")
                ]
                return tickers
            return []
        try:
            tickers = self.store.get_watchlist(wl.key)
            if tickers:
                return tickers
        except Exception as exc:
            self.log.error("watchlist_redis_error", error=str(exc))
        path = Path(wl.file_path)
        if path.exists():
            return [
                line.strip().upper()
                for line in path.read_text().splitlines()
                if line.strip() and not line.startswith("#")
            ]
        return []

    async def bootstrap_baselines(self, symbols: list[str]) -> None:
        for symbol in symbols:
            try:
                baseline = await self.ib_client.fetch_historical_baseline(symbol)
                self.data_engine.set_baseline(symbol, baseline)
                candles = await self.ib_client.fetch_historical_candles(symbol)
                if candles:
                    self.data_engine.seed_historical_candles(symbol, candles)
                self.log.info(
                    "baseline_loaded",
                    symbol=symbol,
                    avg_daily_volume=baseline.get("avg_daily_volume"),
                    atr=baseline.get("atr"),
                )
                await asyncio.sleep(0.2)
            except Exception as exc:
                self.log.error("baseline_load_failed", symbol=symbol, error=str(exc))

    async def refresh_watchlist_if_needed(self) -> None:
        now = time.time()
        if now - self._last_watchlist_refresh < self.config.watchlist.refresh_seconds:
            return
        self._last_watchlist_refresh = now
        new_list = self.load_watchlist()
        if new_list != self._watchlist:
            self.log.info(
                "watchlist_updated",
                added=sorted(set(new_list) - set(self._watchlist)),
                removed=sorted(set(self._watchlist) - set(new_list)),
            )
            self._watchlist = new_list
            for sym in new_list:
                self.data_engine.register_symbol(sym)
            await self.ib_client.sync_subscriptions(new_list)
            new_symbols = set(new_list) - set(self.data_engine.get_all_symbols())
            if new_symbols:
                await self.bootstrap_baselines(list(new_symbols))

    async def run_loop(self) -> None:
        self._running = True
        while self._running:
            try:
                if not self.ib_client.is_connected():
                    if self.ib_client.check_disconnect_duration():
                        msg = (
                            f"IB Gateway desconectado por más de "
                            f"{self.config.ib_gateway.max_reconnect_minutes} minutos"
                        )
                        self.log.error("ib_disconnect_timeout")
                        self.notifier.notify_system(msg)
                        self.ib_client._disconnected_at = time.time()
                    await self.ib_client.ensure_connected()
                    if self.ib_client.is_connected() and self._watchlist:
                        await self.ib_client.sync_subscriptions(self._watchlist)

                await self.refresh_watchlist_if_needed()
                await asyncio.sleep(1)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self.log.error("main_loop_error", error=str(exc))
                await asyncio.sleep(5)

    async def start(self) -> None:
        self.log.info("stock_alerts_starting", version="0.1.0")

        while True:
            try:
                self.store.connect()
                break
            except Exception as exc:
                self.log.error("redis_connect_failed", error=str(exc))
                if not self.store.reconnect_with_backoff():
                    await asyncio.sleep(5)

        while not await self.ib_client.connect():
            await self.ib_client.ensure_connected()

        await self.ib_client.subscribe_reference()

        self._watchlist = self.load_watchlist()
        if not self._watchlist:
            self.log.warning("watchlist_empty", hint="Populate Redis key or watchlist.txt")
        else:
            if self.config.watchlist.source == "file":
                try:
                    self.store.set_watchlist(self._watchlist, self.config.watchlist.key)
                except Exception:
                    pass

        for sym in self._watchlist:
            self.data_engine.register_symbol(sym)

        await self.ib_client.sync_subscriptions(self._watchlist)
        await self.bootstrap_baselines(self._watchlist)

        self.log.info("stock_alerts_ready", tickers=len(self._watchlist))
        await self.run_loop()

    async def stop(self) -> None:
        self._running = False
        await self.ib_client.disconnect()
        self.log.info("stock_alerts_stopped")


def main() -> None:
    config_path = sys.argv[1] if len(sys.argv) > 1 else "config.yaml"
    if not Path(config_path).exists() and Path("config.yaml.example").exists():
        config_path = "config.yaml.example"

    config = load_config(config_path)
    setup_logging(config)
    app = StockAlertsApp(config)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    def _shutdown(*_: object) -> None:
        loop.create_task(app.stop())

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _shutdown)
        except NotImplementedError:
            pass

    try:
        loop.run_until_complete(app.start())
    except KeyboardInterrupt:
        loop.run_until_complete(app.stop())
    finally:
        loop.close()


if __name__ == "__main__":
    main()
