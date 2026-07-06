"""Slack notification with Block Kit, cooldown, and rate-limit handling."""

from __future__ import annotations

import time
from typing import Any

import httpx
import structlog

from stock_alerts.config import SlackConfig
from stock_alerts.redis_store import RedisStore
from stock_alerts.signal_engine import AlertLevel, SignalResult

logger = structlog.get_logger(__name__)

DISCLAIMER = (
    "⚠️ Herramienta de detección y priorización — no es señal de entrada garantizada. "
    "Requiere análisis adicional y gestión de riesgo."
)


class SlackNotifier:
    API_URL = "https://slack.com/api/chat.postMessage"

    def __init__(
        self,
        config: SlackConfig,
        store: RedisStore,
        cooldown_minutes: int = 20,
    ):
        self.config = config
        self.store = store
        self.cooldown_seconds = cooldown_minutes * 60
        self._channel_id: str | None = None

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.config.bot_token}",
            "Content-Type": "application/json; charset=utf-8",
        }

    def resolve_channel_id(self) -> str | None:
        if self._channel_id:
            return self._channel_id
        if not self.config.bot_token:
            logger.warning("slack_token_missing")
            return None
        try:
            resp = httpx.get(
                "https://slack.com/api/conversations.list",
                headers=self._headers(),
                params={"types": "public_channel,private_channel", "limit": 1000},
                timeout=15,
            )
            data = resp.json()
            if not data.get("ok"):
                logger.error("slack_channel_list_failed", error=data.get("error"))
                return None
            target = self.config.channel.lstrip("#")
            for ch in data.get("channels", []):
                if ch.get("name") == target:
                    self._channel_id = ch["id"]
                    return self._channel_id
            logger.error("slack_channel_not_found", channel=self.config.channel)
        except httpx.HTTPError as exc:
            logger.error("slack_channel_resolve_error", error=str(exc))
        return None

    def should_notify(self, symbol: str, level: AlertLevel, score: float) -> bool:
        if level == AlertLevel.NONE:
            return False
        last = self.store.load_last_alert(symbol)
        if not last:
            return True
        elapsed = time.time() - last.get("timestamp", 0)
        if elapsed < self.cooldown_seconds:
            prev_score = last.get("score", 0)
            prev_level = last.get("level", "")
            if level == AlertLevel.ALERTA_FUERTE and prev_level != AlertLevel.ALERTA_FUERTE.value:
                return True
            if score <= prev_score + 0.1:
                logger.debug(
                    "alert_cooldown_skip",
                    symbol=symbol,
                    elapsed=int(elapsed),
                )
                return False
        return True

    def notify(self, result: SignalResult) -> bool:
        if not self.should_notify(result.symbol, result.level, result.score):
            return False
        if not self.config.bot_token:
            logger.warning("slack_notify_skipped_no_token", symbol=result.symbol)
            return False

        channel_id = self.resolve_channel_id()
        if not channel_id:
            channel_id = self.config.channel

        blocks = self._build_blocks(result)
        payload = {
            "channel": channel_id,
            "text": self._fallback_text(result),
            "blocks": blocks,
        }
        ok = self._post_with_retry(payload)
        if ok:
            self.store.save_last_alert(
                result.symbol, result.score, result.level.value
            )
            logger.info(
                "alert_sent",
                symbol=result.symbol,
                level=result.level.value,
                score=round(result.score, 3),
            )
        return ok

    def notify_system(self, message: str) -> bool:
        if not self.config.bot_token:
            logger.warning("system_notify_skipped", message=message)
            return False
        channel_id = self.resolve_channel_id() or self.config.channel
        payload = {
            "channel": channel_id,
            "text": f"[stock-alerts system] {message}",
        }
        return self._post_with_retry(payload)

    def _post_with_retry(self, payload: dict[str, Any]) -> bool:
        delay = self.config.retry_base_seconds
        for attempt in range(self.config.max_retries + 1):
            try:
                resp = httpx.post(
                    self.API_URL,
                    headers=self._headers(),
                    json=payload,
                    timeout=15,
                )
                if resp.status_code == 429:
                    retry_after = int(resp.headers.get("Retry-After", delay))
                    logger.warning("slack_rate_limited", retry_after=retry_after)
                    time.sleep(retry_after)
                    delay = min(delay * 2, 60)
                    continue
                data = resp.json()
                if data.get("ok"):
                    return True
                logger.error("slack_post_failed", error=data.get("error"))
                return False
            except httpx.HTTPError as exc:
                logger.error("slack_http_error", error=str(exc), attempt=attempt)
                if attempt < self.config.max_retries:
                    time.sleep(delay)
                    delay = min(delay * 2, 60)
        return False

    def _fallback_text(self, result: SignalResult) -> str:
        m = result.metrics
        return (
            f"{result.symbol} | {result.level.value} | score {result.score:.2f} | "
            f"${m.get('price', 0):.2f} | RVOL {m.get('rvol', 0):.1f}x"
        )

    def _build_blocks(self, result: SignalResult) -> list[dict]:
        m = result.metrics
        level_emoji = "🔔" if result.level == AlertLevel.WATCH else "🚨"
        tf = m.get("timeframe_seconds", 60)
        tf_label = {60: "1m", 180: "3m", 300: "5m", 900: "15m"}.get(tf, f"{tf}s")

        trigger_lines = []
        if result.flags.rvol_triggered:
            trigger_lines.append(f"• RVOL: *{m.get('rvol', 0):.1f}x*")
        if result.flags.atr_range_triggered:
            trigger_lines.append(f"• Rango/ATR: *{m.get('atr_range_ratio', 0):.1f}x*")
        if result.flags.gap_triggered and m.get("gap_pct") is not None:
            trigger_lines.append(f"• Gap: *{m.get('gap_pct'):+.1f}%*")
        if result.flags.momentum_triggered:
            trigger_lines.append(f"• Momentum: *{m.get('momentum_pct', 0):+.1f}%*")

        indicator_lines = [
            f"• RSI: {m.get('rsi', 'n/a')}",
            f"• EMA9/EMA20: {m.get('ema9', 'n/a')} / {m.get('ema20', 'n/a')}",
            f"• VWAP: {m.get('vwap', 'n/a')}",
            f"• Precio: *${m.get('price', 0):.2f}*",
        ]

        return [
            {
                "type": "header",
                "text": {
                    "type": "plain_text",
                    "text": f"{level_emoji} {result.symbol} — {result.level.value}",
                },
            },
            {
                "type": "section",
                "fields": [
                    {"type": "mrkdwn", "text": f"*Score:*\n{result.score:.2f}"},
                    {"type": "mrkdwn", "text": f"*Vela:*\n{tf_label}"},
                    {"type": "mrkdwn", "text": f"*RS vs mercado:*\n{m.get('relative_strength', 0):.2f}"},
                    {"type": "mrkdwn", "text": f"*Vol día:*\n{m.get('day_volume', 0):,.0f}"},
                ],
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "*Disparadores:*\n" + "\n".join(trigger_lines or ["• N/A"]),
                },
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "*Indicadores:*\n" + "\n".join(indicator_lines),
                },
            },
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": " | ".join(result.reasons[:6]) if result.reasons else "—",
                    }
                ],
            },
            {
                "type": "context",
                "elements": [{"type": "mrkdwn", "text": DISCLAIMER}],
            },
        ]
