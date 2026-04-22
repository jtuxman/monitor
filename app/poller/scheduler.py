"""
Scheduler asincrónico por dispositivo.

Para cada dispositivo arranca tareas independientes:
  - SNMP polling    (cada device.scheduling.poll_interval_s)
  - Ping            (cada device.checks.ping.interval_s)
  - HTTP            (cada device.checks.http.interval_s)
  - SSH             (cada device.checks.ssh.interval_s)

Tras cada ciclo calcula el **estado global** del dispositivo:
  - DOWN   → ping o SNMP fallaron en el último intento
  - WARN   → alguna métrica clave superó umbral configurado (si hay)
  - OK     → todo sano

Genera eventos STATE_CHANGE cuando cambia el estado y los notifica al
on_state_change callback (si se define) para que AlertManager actúe.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from ..checks import check_http, check_ping, check_ssh
from ..config import AlertsConfig, DeviceConfig
from ..snmp import SnmpClient
from ..store.db import Store

log = logging.getLogger(__name__)


OnStateChangeCb = Callable[[int, DeviceConfig, str, str, dict], Awaitable[None] | None]
OnMetricCb = Callable[[int, DeviceConfig, dict[str, float]], Awaitable[None] | None]


@dataclass
class _DevRuntime:
    device_id: int
    status: str = "UNKNOWN"
    ping_ok: bool | None = None
    snmp_ok: bool | None = None
    http_ok: bool | None = None
    ssh_ok: bool | None = None
    tasks: list[asyncio.Task] = field(default_factory=list)


class Scheduler:
    def __init__(
        self,
        store: Store,
        alerts_cfg: AlertsConfig,
        on_state_change: OnStateChangeCb | None = None,
        on_metric: OnMetricCb | None = None,
    ):
        self.store = store
        self.alerts_cfg = alerts_cfg
        self.on_state_change = on_state_change
        self.on_metric = on_metric
        self._runtimes: dict[int, _DevRuntime] = {}
        self._stopping = False

    # ------------------------------------------------------------------

    def start(self, devices: list[DeviceConfig]) -> None:
        for dev in devices:
            device_id = self.store.upsert_device(dev)
            rt = _DevRuntime(device_id=device_id)
            self._runtimes[device_id] = rt

            # SNMP loop
            rt.tasks.append(asyncio.create_task(
                self._snmp_loop(dev, rt),
                name=f"snmp-{dev.name}",
            ))
            # ping
            if dev.checks.ping.enabled:
                rt.tasks.append(asyncio.create_task(
                    self._ping_loop(dev, rt),
                    name=f"ping-{dev.name}",
                ))
            # http
            if dev.checks.http.enabled and dev.checks.http.url:
                rt.tasks.append(asyncio.create_task(
                    self._http_loop(dev, rt),
                    name=f"http-{dev.name}",
                ))
            # ssh
            if dev.checks.ssh.enabled:
                rt.tasks.append(asyncio.create_task(
                    self._ssh_loop(dev, rt),
                    name=f"ssh-{dev.name}",
                ))

        log.info("Scheduler iniciado para %d dispositivos", len(devices))

    async def stop(self) -> None:
        self._stopping = True
        for rt in self._runtimes.values():
            for t in rt.tasks:
                t.cancel()
        await asyncio.sleep(0)

    # ------------------------------------------------------------------
    # Loops por check
    # ------------------------------------------------------------------

    async def _snmp_loop(self, dev: DeviceConfig, rt: _DevRuntime) -> None:
        client = SnmpClient(
            host=dev.ip,
            community=dev.snmp.community,
            port=dev.snmp.port,
            timeout_ms=dev.snmp.timeout_ms,
            retries=dev.snmp.retries,
        )
        interval = max(5, dev.scheduling.poll_interval_s)
        while not self._stopping:
            try:
                res = await client.get_many(dev.snmp.oids)
                if res.ok:
                    metric_items = []
                    for k, v in res.values.items():
                        if isinstance(v, (int, float)):
                            metric_items.append((k, float(v), None))
                        else:
                            metric_items.append((k, None, str(v)))
                    self.store.add_metrics_bulk(rt.device_id, metric_items)
                    self.store.add_check(
                        rt.device_id, "snmp", True,
                        latency_ms=res.latency_ms,
                        detail=f"{len(res.values)} vars ok",
                    )
                    rt.snmp_ok = True
                    if self.on_metric is not None:
                        numeric = {k: float(v) for k, v in res.values.items()
                                   if isinstance(v, (int, float))}
                        if numeric:
                            try:
                                r = self.on_metric(rt.device_id, dev, numeric)
                                if asyncio.iscoroutine(r):
                                    await r
                            except Exception as exc:
                                log.error("on_metric cb: %s", exc)
                else:
                    self.store.add_check(
                        rt.device_id, "snmp", False,
                        latency_ms=res.latency_ms,
                        detail=res.error or "snmp fail",
                    )
                    rt.snmp_ok = False
            except Exception as exc:
                log.exception("SNMP loop %s: %s", dev.name, exc)
                self.store.add_check(rt.device_id, "snmp", False, detail=str(exc))
                rt.snmp_ok = False

            await self._recalc_status(dev, rt)
            await _sleep(interval, self._stopping_flag)

    async def _ping_loop(self, dev: DeviceConfig, rt: _DevRuntime) -> None:
        interval = max(5, dev.checks.ping.interval_s)
        timeout_ms = dev.checks.ping.timeout_ms
        while not self._stopping:
            try:
                res = await check_ping(dev.ip, timeout_ms=timeout_ms)
                self.store.add_check(
                    rt.device_id, "ping", res.ok,
                    latency_ms=res.latency_ms, detail=res.detail,
                )
                rt.ping_ok = res.ok
            except Exception as exc:
                log.exception("Ping loop %s: %s", dev.name, exc)
                self.store.add_check(rt.device_id, "ping", False, detail=str(exc))
                rt.ping_ok = False
            await self._recalc_status(dev, rt)
            await _sleep(interval, self._stopping_flag)

    async def _http_loop(self, dev: DeviceConfig, rt: _DevRuntime) -> None:
        interval = max(5, dev.checks.http.interval_s)
        while not self._stopping:
            try:
                res = await check_http(
                    dev.checks.http.url,
                    expect_status=dev.checks.http.expect_status,
                    timeout_s=dev.checks.http.timeout_s,
                )
                self.store.add_check(
                    rt.device_id, "http", res.ok,
                    latency_ms=res.latency_ms, detail=res.detail,
                )
                rt.http_ok = res.ok
            except Exception as exc:
                log.exception("HTTP loop %s: %s", dev.name, exc)
                self.store.add_check(rt.device_id, "http", False, detail=str(exc))
                rt.http_ok = False
            await self._recalc_status(dev, rt)
            await _sleep(interval, self._stopping_flag)

    async def _ssh_loop(self, dev: DeviceConfig, rt: _DevRuntime) -> None:
        interval = max(5, dev.checks.ssh.interval_s)
        while not self._stopping:
            try:
                res = await check_ssh(
                    dev.ip,
                    port=dev.checks.ssh.port,
                    timeout_s=dev.checks.ssh.timeout_s,
                )
                self.store.add_check(
                    rt.device_id, "ssh", res.ok,
                    latency_ms=res.latency_ms, detail=res.detail,
                )
                rt.ssh_ok = res.ok
            except Exception as exc:
                log.exception("SSH loop %s: %s", dev.name, exc)
                self.store.add_check(rt.device_id, "ssh", False, detail=str(exc))
                rt.ssh_ok = False
            await self._recalc_status(dev, rt)
            await _sleep(interval, self._stopping_flag)

    # ------------------------------------------------------------------

    def _stopping_flag(self) -> bool:
        return self._stopping

    async def _recalc_status(self, dev: DeviceConfig, rt: _DevRuntime) -> None:
        # Determinar nuevo estado
        prev = rt.status
        if rt.ping_ok is False and rt.snmp_ok is False:
            new = "DOWN"
        elif rt.ping_ok is False or rt.snmp_ok is False:
            new = "WARN"
        elif rt.ping_ok is None and rt.snmp_ok is None:
            new = "UNKNOWN"
        else:
            new = "OK"

        # Chequeos adicionales de WARN por umbrales (CPU/temperatura)
        if new == "OK":
            try:
                latest = self.store.latest_metrics(rt.device_id)
                numeric = {
                    k: v["value"] for k, v in latest.items()
                    if v.get("value") is not None
                }
                worst = _worst_threshold_breach(
                    numeric,
                    self._effective_thresholds(dev),
                )
                if worst == "critical":
                    new = "DOWN"
                elif worst == "warn":
                    new = "WARN"
            except Exception:
                pass

        if new != prev:
            rt.status = new
            self.store.set_device_status(rt.device_id, new)
            detail = (
                f"ping={rt.ping_ok} snmp={rt.snmp_ok} "
                f"http={rt.http_ok} ssh={rt.ssh_ok}"
            )
            self.store.add_event(
                device_id=rt.device_id,
                type_="STATE_CHANGE",
                level="warn" if new in ("WARN", "DOWN") else "info",
                message=f"{prev} → {new} ({detail})",
                data={"prev": prev, "new": new},
            )
            if self.on_state_change is not None:
                try:
                    r = self.on_state_change(
                        rt.device_id, dev, prev, new, {"detail": detail}
                    )
                    if asyncio.iscoroutine(r):
                        await r
                except Exception as exc:
                    log.error("on_state_change cb: %s", exc)

    def _effective_thresholds(self, dev: DeviceConfig) -> dict[str, dict[str, float]]:
        """Mezcla thresholds globales + override por dispositivo."""
        base = dict(self.alerts_cfg.thresholds_defaults or {})
        for k, v in (dev.alerts.thresholds or {}).items():
            base[k] = dict(v)
        return base


def _worst_threshold_breach(
    values: dict[str, float], thresholds: dict[str, dict[str, float]]
) -> str | None:
    level = None
    for key, th in thresholds.items():
        if key not in values:
            continue
        v = values[key]
        crit = th.get("critical")
        warn = th.get("warn")
        if crit is not None and v >= crit:
            return "critical"
        if warn is not None and v >= warn:
            level = "warn"
    return level


async def _sleep(seconds: float, should_stop) -> None:
    """Sleep en pasos pequeños para atender cancelación."""
    step = 1.0
    remaining = seconds
    while remaining > 0 and not should_stop():
        await asyncio.sleep(min(step, remaining))
        remaining -= step
