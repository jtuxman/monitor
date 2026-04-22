"""
Alert Manager.

- Recibe eventos desde:
    - Scheduler  (on_state_change, on_metric)
    - SyslogReceiver / TrapReceiver (on_event con ParsedEvent)
- Aplica agrupación en una ventana configurable (alerts.yml grouping).
- Evita repetir alertas de la misma condición (re_alert_after_minutes).
- Envía un único correo por ventana con todos los eventos agrupados.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from email.message import EmailMessage
from typing import Any

import aiosmtplib

from ..config import AlertsConfig, DeviceConfig
from ..receivers.rules import ParsedEvent
from ..store.db import Store

log = logging.getLogger(__name__)


@dataclass
class PendingEvent:
    ts: datetime
    device_id: int | None
    device_name: str
    device_ip: str
    type: str
    level: str           # info | warn | critical
    subject: str         # corto para asunto
    message: str
    data: dict[str, Any] = field(default_factory=dict)
    event_db_id: int | None = None


class AlertManager:
    def __init__(self, store: Store, cfg: AlertsConfig):
        self.store = store
        self.cfg = cfg
        self._queue: list[PendingEvent] = []
        self._last_alert_key: dict[str, datetime] = {}
        self._lock = asyncio.Lock()
        self._flush_task: asyncio.Task | None = None
        self._stopping = False

    # ------------------------------------------------------------------

    async def start(self) -> None:
        self._flush_task = asyncio.create_task(
            self._flusher(), name="alert-flusher"
        )

    async def stop(self) -> None:
        self._stopping = True
        if self._flush_task is not None:
            self._flush_task.cancel()
            try:
                await self._flush_task
            except Exception:
                pass
        # Vaciar lo que quede pendiente
        await self._flush(force=True)

    # ------------------------------------------------------------------
    # Entradas de eventos
    # ------------------------------------------------------------------

    async def on_state_change(
        self,
        device_id: int,
        dev: DeviceConfig,
        prev: str,
        new: str,
        extra: dict[str, Any],
    ) -> None:
        # Recuperaciones (UP) y bajadas (DOWN/WARN) se notifican por igual.
        level = (
            "critical" if new == "DOWN"
            else ("warn" if new == "WARN" else "info")
        )
        if new == "OK" and not self.cfg.notify_recovery:
            return
        subject = f"{dev.name}: {prev} → {new}"
        dedup_key = f"state:{device_id}:{new}"
        if not self._dedup_allow(dedup_key):
            return
        await self._enqueue(PendingEvent(
            ts=datetime.utcnow(),
            device_id=device_id,
            device_name=dev.name,
            device_ip=dev.ip,
            type="STATE_CHANGE",
            level=level,
            subject=subject,
            message=f"{dev.name} pasó de {prev} a {new}. {extra.get('detail','')}",
            data={"prev": prev, "new": new, **extra},
        ))

    async def on_metric(
        self,
        device_id: int,
        dev: DeviceConfig,
        numeric: dict[str, float],
    ) -> None:
        """Evalúa umbrales cada vez que llegan métricas nuevas."""
        thresholds = self._effective_thresholds(dev)
        for key, val in numeric.items():
            if key not in thresholds:
                continue
            th = thresholds[key]
            crit = th.get("critical")
            warn = th.get("warn")
            level: str | None = None
            if crit is not None and val >= crit:
                level = "critical"
            elif warn is not None and val >= warn:
                level = "warn"
            if level is None:
                continue
            dedup_key = f"metric:{device_id}:{key}:{level}"
            if not self._dedup_allow(dedup_key):
                continue
            await self._enqueue(PendingEvent(
                ts=datetime.utcnow(),
                device_id=device_id,
                device_name=dev.name,
                device_ip=dev.ip,
                type="THRESHOLD",
                level=level,
                subject=f"{dev.name}: {key}={val:g} ({level.upper()})",
                message=(
                    f"{dev.name} [{dev.ip}] métrica '{key}' = {val:g} "
                    f"superó umbral {level} ({th.get(level)})"
                ),
                data={"metric": key, "value": val, "threshold": th,
                      "level": level},
            ))

    async def on_rule_event(
        self,
        device_id: int | None,
        ev: ParsedEvent,
    ) -> None:
        rule_cfg = self.cfg.event_rules_alert.get(ev.type) or {}
        if not rule_cfg.get("alert"):
            return

        # Condición especial: umbral de repetición (p.ej. MAC_FLAP N veces en Y min)
        if ev.type == "MAC_FLAP" and device_id is not None:
            window_min = int(rule_cfg.get("repeat_window_min", 5))
            min_count = int(rule_cfg.get("min_count", 1))
            since = self.store.iso_since(window_min)
            mac = str(ev.data.get("mac", ""))
            count = self.store.macflap_count_since(device_id, since, mac=mac or None)
            if count < min_count:
                return
            ev.data = dict(ev.data)
            ev.data["count_in_window"] = count
            ev.data["window_min"] = window_min

        dev_info = self.store.get_device(device_id) if device_id else None
        name = dev_info["name"] if dev_info else "(desconocido)"
        ip = dev_info["ip"] if dev_info else "-"

        dedup_key = f"rule:{ev.type}:{device_id}"
        if ev.type == "MAC_FLAP":
            # distinguir por MAC
            dedup_key += f":{ev.data.get('mac','')}"
        if not self._dedup_allow(dedup_key):
            return

        await self._enqueue(PendingEvent(
            ts=datetime.utcnow(),
            device_id=device_id,
            device_name=name,
            device_ip=ip,
            type=ev.type,
            level=ev.level,
            subject=f"{name}: {ev.type}",
            message=ev.message,
            data=dict(ev.data),
        ))

    # ------------------------------------------------------------------

    def _effective_thresholds(self, dev: DeviceConfig) -> dict[str, dict[str, float]]:
        base = dict(self.cfg.thresholds_defaults or {})
        for k, v in (dev.alerts.thresholds or {}).items():
            base[k] = dict(v)
        return base

    def _dedup_allow(self, key: str) -> bool:
        now = datetime.utcnow()
        prev = self._last_alert_key.get(key)
        window = timedelta(minutes=max(1, self.cfg.re_alert_after_min))
        if prev is not None and (now - prev) < window:
            return False
        self._last_alert_key[key] = now
        return True

    async def _enqueue(self, ev: PendingEvent) -> None:
        async with self._lock:
            self._queue.append(ev)
            if len(self._queue) >= max(1, self.cfg.max_events_per_email):
                # evitar acumulación excesiva — forzar flush
                await self._flush(force=True, locked=True)

    # ------------------------------------------------------------------
    # Flusher
    # ------------------------------------------------------------------

    async def _flusher(self) -> None:
        interval = max(5, self.cfg.grouping_window_s)
        try:
            while not self._stopping:
                await asyncio.sleep(interval)
                await self._flush()
        except asyncio.CancelledError:
            pass

    async def _flush(self, force: bool = False, locked: bool = False) -> None:
        if not locked:
            await self._lock.acquire()
        try:
            if not self._queue:
                return
            events = list(self._queue)
            self._queue.clear()
        finally:
            if not locked:
                self._lock.release()

        try:
            await self._send_email(events)
        except Exception as exc:
            log.exception("Error enviando alerta agrupada: %s", exc)

    # ------------------------------------------------------------------

    def _build_subject(self, events: list[PendingEvent]) -> str:
        counts = {"critical": 0, "warn": 0, "info": 0}
        for e in events:
            counts[e.level] = counts.get(e.level, 0) + 1
        devs = sorted({e.device_name for e in events})
        more = ""
        if len(devs) > 3:
            more = f" (+{len(devs) - 3} más)"
            devs = devs[:3]
        summary_parts = []
        if counts["critical"]:
            summary_parts.append(f"{counts['critical']} CRIT")
        if counts["warn"]:
            summary_parts.append(f"{counts['warn']} WARN")
        if counts["info"]:
            summary_parts.append(f"{counts['info']} INFO")
        return (
            f"[monitor] {len(events)} alertas: "
            f"{', '.join(summary_parts)} — {', '.join(devs)}{more}"
        )

    def _build_bodies(self, events: list[PendingEvent]) -> tuple[str, str]:
        # Texto plano
        lines = [f"Se detectaron {len(events)} eventos:\n"]
        # Agrupar por dispositivo
        by_dev: dict[str, list[PendingEvent]] = {}
        for e in events:
            by_dev.setdefault(e.device_name, []).append(e)
        for dev_name, evs in by_dev.items():
            sample = evs[0]
            lines.append(f"\n== {dev_name}  ({sample.device_ip}) ==")
            if sample.device_id is not None:
                lines.append(
                    f"  {self.cfg.public_base_url.rstrip('/')}"
                    f"/device/{sample.device_id}"
                )
            for e in evs:
                lines.append(
                    f"  [{e.level.upper():8s}] {e.ts.strftime('%Y-%m-%d %H:%M:%SZ')} "
                    f"{e.type} — {e.message}"
                )
                if e.data:
                    lines.append(f"            data: {json.dumps(e.data, ensure_ascii=False)}")
        text = "\n".join(lines)

        # HTML
        html_parts = [
            "<html><body style='font-family:sans-serif;font-size:14px;'>",
            f"<h2>Monitor de red — {len(events)} alertas</h2>",
        ]
        for dev_name, evs in by_dev.items():
            sample = evs[0]
            link = ""
            if sample.device_id is not None:
                url = (
                    f"{self.cfg.public_base_url.rstrip('/')}"
                    f"/device/{sample.device_id}"
                )
                link = f'<div><a href="{url}">{url}</a></div>'
            html_parts.append(
                f"<h3 style='margin-top:18px'>{dev_name} "
                f"<small>({sample.device_ip})</small></h3>{link}"
            )
            html_parts.append(
                "<table border='1' cellspacing='0' cellpadding='4' "
                "style='border-collapse:collapse'>"
            )
            html_parts.append(
                "<tr><th>Nivel</th><th>Hora (UTC)</th><th>Tipo</th>"
                "<th>Mensaje</th></tr>"
            )
            for e in evs:
                color = (
                    "#e53935" if e.level == "critical"
                    else "#fb8c00" if e.level == "warn"
                    else "#1e88e5"
                )
                html_parts.append(
                    f"<tr><td style='color:{color};font-weight:bold'>"
                    f"{e.level.upper()}</td>"
                    f"<td>{e.ts.strftime('%Y-%m-%d %H:%M:%SZ')}</td>"
                    f"<td>{e.type}</td>"
                    f"<td>{_escape(e.message)}</td></tr>"
                )
            html_parts.append("</table>")
        html_parts.append("</body></html>")
        html = "\n".join(html_parts)
        return text, html

    def _collect_recipients(self, events: list[PendingEvent]) -> list[str]:
        to = list(self.cfg.smtp.to) + list(self.cfg.smtp.cc)
        # extra_recipients por dispositivo
        for ev in events:
            if ev.device_id is None:
                continue
            # recorrer configuración no persistida — tomamos del store si
            # se persistió group_name; para simplicidad, no extraemos aquí
            # extra_recipients (los toma el dispositivo a nivel YAML y se
            # pueden añadir pasándolos en 'data'). Evitamos duplicados.
            pass
        # dedup
        seen = set()
        out = []
        for r in to:
            r = r.strip()
            if r and r not in seen:
                seen.add(r)
                out.append(r)
        return out

    async def _send_email(self, events: list[PendingEvent]) -> None:
        smtp = self.cfg.smtp
        if not smtp.enabled or not smtp.host:
            log.info(
                "SMTP deshabilitado: %d alertas descartadas "
                "(activa alerts.yml smtp.enabled=true)",
                len(events),
            )
            # Registrar en BD igual (auditoría)
            self.store.log_alert_sent(
                subject=self._build_subject(events),
                recipients=[],
                event_ids=[e.event_db_id for e in events if e.event_db_id is not None],
                status="skipped",
                error="smtp disabled",
            )
            return

        recipients = self._collect_recipients(events)
        if not recipients:
            log.warning("No hay destinatarios configurados en alerts.yml")
            return

        subject = self._build_subject(events)
        text, html = self._build_bodies(events)

        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = smtp.from_ or smtp.username
        msg["To"] = ", ".join(recipients)
        msg.set_content(text)
        msg.add_alternative(html, subtype="html")

        try:
            await aiosmtplib.send(
                msg,
                hostname=smtp.host,
                port=smtp.port,
                username=smtp.username or None,
                password=smtp.password or None,
                start_tls=smtp.use_starttls and not smtp.use_ssl,
                use_tls=smtp.use_ssl,
                timeout=20,
            )
            log.info("Correo de alertas enviado a %s (%d eventos)",
                     recipients, len(events))
            self.store.log_alert_sent(
                subject=subject, recipients=recipients,
                event_ids=[],
                status="ok",
            )
        except Exception as exc:
            log.exception("SMTP error: %s", exc)
            self.store.log_alert_sent(
                subject=subject, recipients=recipients, event_ids=[],
                status="error", error=str(exc),
            )


def _escape(s: str) -> str:
    return (
        s.replace("&", "&amp;")
         .replace("<", "&lt;")
         .replace(">", "&gt;")
    )
