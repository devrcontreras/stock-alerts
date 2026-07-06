# Stock Alerts — Day Trading Detection System

Sistema de alertas intradía en Python que se conecta a **Interactive Brokers Gateway** (`ib_async`), cachea estado en **Redis** y envía notificaciones al canal de Slack **`stock-alerts`**.

> **⚠️ Advertencia:** Esta herramienta es de **detección y priorización**, no una señal de entrada garantizada. Las decisiones de trading requieren análisis adicional y gestión de riesgo por parte del usuario.

## Arquitectura

```
IB Gateway ──► ib_client ──► data_engine ──► signal_engine ──► notifier (Slack)
                    │              │
                    │              └──► Redis (candles, baseline, state, cooldown)
                    └──► reqHistoricalData (baselines al inicio)
```

| Módulo | Responsabilidad |
|--------|-----------------|
| `ib_client` | Conexión IB, `reqMktData`, `reqRealTimeBars`, histórico, reconexión |
| `data_engine` | Agregación de velas, indicadores, persistencia Redis |
| `signal_engine` | Detección de movimiento extraordinario + scoring alcista |
| `notifier` | Slack Block Kit, cooldown, rate limits |
| `config` | YAML + `.env` |
| `main` | Orquestador y loop principal |

## Requisitos

- Python 3.10+
- IB Gateway o TWS con API habilitada (puerto default Gateway paper: **4002**)
- Redis 6+
- Bot de Slack con scope `chat:write` y acceso al canal `#stock-alerts`
- Suscripción de market data en IB para datos en tiempo real (o usar `market_data_type: 3` para delayed)

## Instalación

```bash
cd stock-alerts
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

## Configuración

1. Copiar archivos de ejemplo:

```bash
cp config.yaml.example config.yaml
cp .env.example .env
```

2. Editar `.env` con tu token de Slack:

```env
SLACK_BOT_TOKEN=xoxb-...
SLACK_CHANNEL=stock-alerts
```

3. Ajustar `config.yaml` según tu entorno (host/puerto IB, Redis, umbrales).

### Watchlist

Tres formas de definir tickers:

- **Redis** (default): key `system:tickers_watchlist` (set o lista JSON)
- **Archivo**: `watchlist.txt` (uno por línea)
- Al arrancar con `source: file`, se sincroniza la lista a Redis

Poblar Redis manualmente:

```bash
redis-cli SADD system:tickers_watchlist AAPL MSFT NVDA
```

### Temporalidad de velas

En `config.yaml`:

```yaml
candles:
  timeframe_seconds: 60   # 60, 180, 300, 900
```

O vía env: `CANDLE_TIMEFRAME_SECONDS=300`

Las velas se agregan desde barras de 5 segundos de IB; no requiere reconexión para cambiar timeframe (redeploy/restart del proceso).

### Umbrales y scoring

```yaml
thresholds:
  rvol_min: 2.0
  atr_multiplier: 1.5
  alert_cooldown_minutes: 20
  score_watch: 0.45
  score_strong: 0.70

scoring_weights:
  rvol: 0.25
  momentum: 0.20
  trend_alignment: 0.30
  relative_strength: 0.15
  extension_risk: 0.10
```

## Ejecución

1. Iniciar IB Gateway (API enabled, puerto configurado).
2. Iniciar Redis.
3. Ejecutar:

```bash
stock-alerts
# o
python -m stock_alerts.main
# con config alternativa:
python -m stock_alerts.main /path/to/config.yaml
```

Logs estructurados en consola (INFO operación normal, DEBUG diagnóstico). Para JSON: `logging.json: true` en config.

## Detección de movimientos

Reglas independientes (flags):

- **RVOL** > umbral vs volumen histórico
- **Rango/ATR** de vela actual vs ATR(14)
- **Gap** de apertura vs cierre anterior
- **Momentum** en ventana de N velas

Scoring compuesto → niveles:

- `WATCH` — score ≥ `score_watch`
- `ALERTA_FUERTE` — score ≥ `score_strong`

## Redis keys

| Key | Contenido |
|-----|-----------|
| `ticker:{symbol}:candles` | Últimas N velas (JSON) |
| `ticker:{symbol}:baseline` | ATR, vol promedio, prev close |
| `ticker:{symbol}:state` | EMA, RSI, MACD, VWAP, day high/low |
| `ticker:{symbol}:last_alert` | Cooldown anti-spam |
| `system:tickers_watchlist` | Tickers activos |

TTL intradía configurable (`redis.intraday_ttl_seconds`).

## Tests

```bash
pytest
```

Tests unitarios de indicadores y scoring sin dependencias de IB/Redis/Slack.

## IB Gateway — notas

- Límite retail ~100 líneas de market data simultáneas (`max_concurrent_lines`)
- Histórico se carga **una vez** al inicio por ticker (baselines)
- Tiempo real vía `reqRealTimeBars` (5 seg) + `reqMktData`
- Reconexión automática con backoff exponencial
- Alerta de sistema en Slack si desconexión > `max_reconnect_minutes`

## Publicar en GitHub

Si `git push` falla con *"no upstream branch"* o *"src refspec main does not match any"*, suele ser porque **aún no hay commits** o es el **primer push** de la rama.

```bash
git add .
git commit -m "Initial commit"
./scripts/git-push.sh   # configura upstream y publica en origin/main
```

O manualmente:

```bash
git push --set-upstream origin main
```

### Error: `Permission denied to <usuario>`

Significa que tu clave SSH está asociada a otra cuenta de GitHub distinta al dueño del repo remoto.

```bash
# Ver con qué cuenta autenticas SSH
ssh -T git@github.com

# Ver remoto actual
git remote -v
```

Soluciones:

1. **Colaborador:** agrega tu usuario GitHub como colaborador en `devrcontreras/stock-alerts`.
2. **Repo propio:** apunta el remoto a tu cuenta:
   ```bash
   git remote set-url origin git@github.com:TU_USUARIO/stock-alerts.git
   git push -u origin main
   ```
3. **Varias cuentas SSH:** configura `~/.ssh/config` con la clave correcta para `github.com-devrcontreras`.

## Disclaimer

Este software no ejecuta órdenes. No constituye asesoramiento financiero. El usuario es responsable de validar cada alerta antes de operar.
