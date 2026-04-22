"""
Receptor Syslog (UDP/514) con asyncio.

- Escucha datagramas en 0.0.0.0:514 (configurable).
- Asocia cada log a un dispositivo por IP origen.
- Persiste en 'syslog' y aplica el motor de reglas.
  - MAC_FLAP → inserta también en 'macflaps' y genera 'events'.
- Emite cada ParsedEvent al callback on_event (para el AlertManager).
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Awaitable, Callable

from ..store.db import Store
from .rules import ParsedEvent, RuleEngine

log = logging.getLogger(__name__)

OnEventCb = Callable[[int | None, ParsedEvent], Awaitable[None] | None]


# <pri>mes... <hostname> ... MENSAJE
# Cisco IOS suele emitir:  <190>1234567: *Apr 20 13:27:17.800: %SW_MATM-4-...
SYSLOG_HEADER_RE = re.compile(r"^<(?P<pri>\d{1,3})>")


class _SyslogProto(asyncio.DatagramProtocol):
    def __init__(self, store: Store, engine: RuleEngine, on_event: OnEventCb | None):
        self.store = store
        self.engine = engine
        self.on_event = on_event
        self.loop = asyncio.get_event_loop()

    def datagram_received(self, data: bytes, addr):  # type: ignore[override]
        try:
            text = data.decode("utf-8", errors="replace").rstrip("\r\n")
        except Exception:
            return
        ip = addr[0]
        self.loop.create_task(self._handle(ip, text))

    async def _handle(self, ip: str, raw: str) -> None:
        facility, severity, msg = _parse_header(raw)
        dev = self.store.get_device_by_ip(ip)
        device_id = dev["id"] if dev else None

        # Persistir el syslog crudo
        try:
            self.store.add_syslog(device_id, facility, severity, msg, raw)
        except Exception as exc:
            log.error("store syslog error: %s", exc)

        # Motor de reglas
        ev = self.engine.parse(msg)
        if ev is None:
            return

        if ev.type == "MAC_FLAP":
            try:
                self.store.add_macflap(
                    device_id=device_id,
                    mac=str(ev.data.get("mac", "")),
                    vlan=ev.data.get("vlan"),
                    port_a=str(ev.data.get("port_a", "")),
                    port_b=str(ev.data.get("port_b", "")),
                )
            except Exception as exc:
                log.error("store macflap error: %s", exc)

        try:
            self.store.add_event(
                device_id=device_id,
                type_=ev.type,
                level=ev.level,
                message=ev.message,
                data=ev.data,
            )
        except Exception as exc:
            log.error("store event error: %s", exc)

        if self.on_event is not None:
            try:
                res = self.on_event(device_id, ev)
                if asyncio.iscoroutine(res):
                    await res
            except Exception as exc:
                log.error("on_event cb error: %s", exc)


def _parse_header(raw: str) -> tuple[int | None, int | None, str]:
    """Devuelve (facility, severity, mensaje). Syslog mínimo <pri>."""
    m = SYSLOG_HEADER_RE.match(raw)
    if not m:
        return None, None, raw
    pri = int(m.group("pri"))
    facility = pri // 8
    severity = pri % 8
    rest = raw[m.end():]
    return facility, severity, rest.strip()


class SyslogReceiver:
    def __init__(
        self,
        store: Store,
        engine: RuleEngine | None = None,
        host: str = "0.0.0.0",
        port: int = 514,
        on_event: OnEventCb | None = None,
    ):
        self.store = store
        self.engine = engine or RuleEngine()
        self.host = host
        self.port = port
        self.on_event = on_event
        self._transport: asyncio.DatagramTransport | None = None

    async def start(self) -> None:
        loop = asyncio.get_event_loop()
        try:
            self._transport, _proto = await loop.create_datagram_endpoint(
                lambda: _SyslogProto(self.store, self.engine, self.on_event),
                local_addr=(self.host, self.port),
                allow_broadcast=False,
                reuse_port=False,
            )
            log.info("SyslogReceiver escuchando en %s:%d", self.host, self.port)
        except PermissionError:
            log.error(
                "No se pudo bindear UDP/%d (syslog). "
                "Necesitas CAP_NET_BIND_SERVICE o usar un puerto > 1024.",
                self.port,
            )
        except OSError as exc:
            log.error("SyslogReceiver no pudo iniciar en %s:%d: %s",
                      self.host, self.port, exc)

    async def stop(self) -> None:
        if self._transport is not None:
            self._transport.close()
            self._transport = None
