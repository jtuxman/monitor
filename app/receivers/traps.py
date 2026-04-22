"""
Receptor SNMP Trap (UDP/162) con asyncio.

Decodifica traps SNMPv1 y SNMPv2c usando pysnmp/pyasn1 y los guarda como
eventos. Para traps `CISCO-SYSLOG-MIB` (que transportan el texto del
syslog) se extrae el mensaje y se pasa por el motor de reglas — de forma
que un MAC flap que llegue como trap queda tipificado igual que si
hubiera llegado por syslog.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable

from pyasn1.codec.ber import decoder  # type: ignore
from pysnmp.proto import api  # type: ignore

from ..store.db import Store
from .rules import ParsedEvent, RuleEngine

log = logging.getLogger(__name__)

OnEventCb = Callable[[int | None, ParsedEvent], Awaitable[None] | None]

# OIDs de CISCO-SYSLOG-MIB clogMessage* que portan el mensaje
OID_CLOG_FACILITY = "1.3.6.1.4.1.9.9.41.1.2.3.1.2"
OID_CLOG_SEVERITY = "1.3.6.1.4.1.9.9.41.1.2.3.1.3"
OID_CLOG_MSGNAME  = "1.3.6.1.4.1.9.9.41.1.2.3.1.4"
OID_CLOG_MSGTEXT  = "1.3.6.1.4.1.9.9.41.1.2.3.1.5"


def _decode_trap(data: bytes) -> tuple[str, list[tuple[str, str]]] | None:
    """Devuelve (community, [(oid, value), ...]) o None si no se pudo decodificar."""
    try:
        msg_ver = int(api.decodeMessageVersion(data))
        if msg_ver not in api.protoModules:
            return None
        p_mod = api.protoModules[msg_ver]
        req_msg, _ = decoder.decode(data, asn1Spec=p_mod.Message())
        community = str(p_mod.apiMessage.getCommunity(req_msg))
        pdu = p_mod.apiMessage.getPDU(req_msg)
        if p_mod.apiPDU.isSameTypeWith(pdu, p_mod.TrapPDU()):
            # SNMP v1 Trap
            vbs = p_mod.apiTrapPDU.getVarBinds(pdu)
        else:
            # SNMPv2c Trap (InformRequest también cae aquí)
            vbs = p_mod.apiPDU.getVarBinds(pdu)
        out: list[tuple[str, str]] = []
        for oid, val in vbs:
            out.append((str(oid), val.prettyPrint()))
        return community, out
    except Exception as exc:
        log.debug("No se pudo decodificar trap: %s", exc)
        return None


class _TrapProto(asyncio.DatagramProtocol):
    def __init__(self, store: Store, engine: RuleEngine, on_event: OnEventCb | None):
        self.store = store
        self.engine = engine
        self.on_event = on_event
        self.loop = asyncio.get_event_loop()

    def datagram_received(self, data: bytes, addr):  # type: ignore[override]
        ip = addr[0]
        self.loop.create_task(self._handle(ip, data))

    async def _handle(self, ip: str, data: bytes) -> None:
        dev = self.store.get_device_by_ip(ip)
        device_id = dev["id"] if dev else None

        decoded = _decode_trap(data)
        if decoded is None:
            self.store.add_event(
                device_id=device_id,
                type_="TRAP_RAW",
                level="info",
                message=f"Trap binario no decodificable ({len(data)} bytes)",
                data={"source_ip": ip},
            )
            return

        community, varbinds = decoded
        vb_dict: dict[str, str] = {oid: val for oid, val in varbinds}

        # Buscar mensaje de CISCO-SYSLOG-MIB
        syslog_msg = None
        severity_val = None
        msgname = None
        for oid, val in varbinds:
            if oid.startswith(OID_CLOG_MSGTEXT + "."):
                syslog_msg = val
            elif oid.startswith(OID_CLOG_MSGNAME + "."):
                msgname = val
            elif oid.startswith(OID_CLOG_SEVERITY + "."):
                try:
                    severity_val = int(val)
                except ValueError:
                    pass

        if syslog_msg:
            # Construir un texto estilo syslog para que el motor de reglas
            # reconozca %SW_MATM-4-MACFLAP_NOTIF, etc.
            full_text = (f"%{msgname}: {syslog_msg}" if msgname else syslog_msg)

            self.store.add_syslog(
                device_id=device_id,
                facility=None,
                severity=severity_val,
                message=full_text,
                raw=f"trap from {ip}: {full_text}",
            )

            ev = self.engine.parse(full_text)
            if ev is not None:
                if ev.type == "MAC_FLAP":
                    self.store.add_macflap(
                        device_id=device_id,
                        mac=str(ev.data.get("mac", "")),
                        vlan=ev.data.get("vlan"),
                        port_a=str(ev.data.get("port_a", "")),
                        port_b=str(ev.data.get("port_b", "")),
                    )
                self.store.add_event(
                    device_id=device_id,
                    type_=ev.type,
                    level=ev.level,
                    message=ev.message,
                    data=ev.data,
                )
                if self.on_event is not None:
                    try:
                        res = self.on_event(device_id, ev)
                        if asyncio.iscoroutine(res):
                            await res
                    except Exception as exc:
                        log.error("on_event cb error: %s", exc)
                return

        # Trap genérico (sin regla conocida): lo guardamos como TRAP
        trap_summary = ", ".join(f"{o}={v}" for o, v in varbinds[:5])
        self.store.add_event(
            device_id=device_id,
            type_="TRAP",
            level="info",
            message=f"Trap SNMP ({len(varbinds)} varbinds): {trap_summary}",
            data={
                "source_ip": ip,
                "community": community,
                "varbinds": vb_dict,
            },
        )


class TrapReceiver:
    def __init__(
        self,
        store: Store,
        engine: RuleEngine | None = None,
        host: str = "0.0.0.0",
        port: int = 162,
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
                lambda: _TrapProto(self.store, self.engine, self.on_event),
                local_addr=(self.host, self.port),
                allow_broadcast=False,
            )
            log.info("TrapReceiver escuchando en %s:%d", self.host, self.port)
        except PermissionError:
            log.error(
                "No se pudo bindear UDP/%d (traps). "
                "Necesitas CAP_NET_BIND_SERVICE o usar un puerto > 1024.",
                self.port,
            )
        except OSError as exc:
            log.error("TrapReceiver no pudo iniciar en %s:%d: %s",
                      self.host, self.port, exc)

    async def stop(self) -> None:
        if self._transport is not None:
            self._transport.close()
            self._transport = None
