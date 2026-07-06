#!/usr/bin/env python3
"""Smoke test: IB Gateway paper + Redis connectivity."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from stock_alerts.config import load_config
from stock_alerts.ib_client import IBClient
from stock_alerts.redis_store import RedisStore


async def test_ib(config_path: str) -> bool:
    config = load_config(config_path)
    client = IBClient(config)
    print(f"Conectando a IB Gateway {config.ib_gateway.host}:{config.ib_gateway.port}...")
    ok = await client.connect()
    if not ok:
        print("FAIL: no se pudo conectar a IB Gateway")
        return False
    print("OK: conectado a IB Gateway")

    symbol = "AAPL"
    print(f"Cargando baseline histórico para {symbol}...")
    try:
        baseline = await client.fetch_historical_baseline(symbol)
        print(
            f"OK: baseline {symbol} — "
            f"avg_daily_vol={baseline.get('avg_daily_volume', 0):,.0f}, "
            f"ATR={baseline.get('atr')}, prev_close={baseline.get('prev_close')}"
        )
    except Exception as exc:
        print(f"FAIL: histórico {symbol}: {exc}")
        await client.disconnect()
        return False

    print(f"Suscribiendo market data {symbol} (5s bars)...")
    await client.subscribe(symbol)
    await asyncio.sleep(10)
    if client.is_connected():
        print("OK: suscripción activa 10s sin desconexión")
    await client.disconnect()
    return True


def test_redis(config_path: str) -> bool:
    config = load_config(config_path)
    store = RedisStore(config.redis)
    print(f"Conectando a Redis {config.redis.host}:{config.redis.port}...")
    try:
        store.connect()
        store.set_watchlist(["AAPL", "MSFT", "NVDA"])
        wl = store.get_watchlist()
        print(f"OK: Redis — watchlist={wl}")
        return True
    except Exception as exc:
        print(f"FAIL: Redis — {exc}")
        return False


def main() -> None:
    config_path = sys.argv[1] if len(sys.argv) > 1 else "config.yaml"
    if not Path(config_path).exists():
        config_path = "config.yaml.example"
        print(f"Usando {config_path}")

    print("=== Redis ===")
    redis_ok = test_redis(config_path)

    print("\n=== IB Gateway ===")
    ib_ok = asyncio.run(test_ib(config_path))

    print("\n=== Resumen ===")
    print(f"Redis: {'OK' if redis_ok else 'FAIL'}")
    print(f"IB:    {'OK' if ib_ok else 'FAIL'}")
    sys.exit(0 if redis_ok and ib_ok else 1)


if __name__ == "__main__":
    main()
