"""
Cliente SNMPv2c (async) basado en pysnmp.

- get_many(oids): hace GET a una lista de OIDs y devuelve dict key->valor.
- walk_interfaces(): devuelve la tabla de interfaces (ifDescr, ifOperStatus,
  ifAdminStatus, ifSpeed, ifHCInOctets, ifHCOutOctets, errors).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Iterable

try:
    # pysnmp-lextudio 6.x
    from pysnmp.hlapi.v3arch.asyncio import (
        CommunityData,
        ContextData,
        ObjectIdentity,
        ObjectType,
        SnmpEngine,
        UdpTransportTarget,
        bulk_cmd,
        get_cmd,
    )
except ImportError:  # pragma: no cover
    # Fallback para layouts más antiguos
    from pysnmp.hlapi.asyncio import (  # type: ignore
        CommunityData,
        ContextData,
        ObjectIdentity,
        ObjectType,
        SnmpEngine,
        UdpTransportTarget,
        bulkCmd as bulk_cmd,
        getCmd as get_cmd,
    )

log = logging.getLogger(__name__)


class SnmpError(Exception):
    """Error genérico de consulta SNMP."""


@dataclass
class SnmpResult:
    ok: bool
    values: dict[str, Any]          # key -> valor normalizado
    raw: dict[str, str]             # key -> valor string
    error: str | None = None
    latency_ms: float | None = None


# OIDs base para interfaces
IF_MIB_COLUMNS = {
    "ifDescr":          "1.3.6.1.2.1.2.2.1.2",
    "ifAdminStatus":    "1.3.6.1.2.1.2.2.1.7",
    "ifOperStatus":     "1.3.6.1.2.1.2.2.1.8",
    "ifSpeed":          "1.3.6.1.2.1.2.2.1.5",
    "ifInErrors":       "1.3.6.1.2.1.2.2.1.14",
    "ifOutErrors":      "1.3.6.1.2.1.2.2.1.20",
    "ifHCInOctets":     "1.3.6.1.2.1.31.1.1.1.6",
    "ifHCOutOctets":    "1.3.6.1.2.1.31.1.1.1.10",
    "ifName":           "1.3.6.1.2.1.31.1.1.1.1",
    "ifHighSpeed":      "1.3.6.1.2.1.31.1.1.1.15",
}


def _normalize_value(raw_val: Any, type_hint: str = "") -> tuple[float | None, str | None]:
    """Convierte un valor devuelto por pysnmp a (number, text)."""
    if raw_val is None:
        return None, None
    s = str(raw_val)
    type_hint = (type_hint or "").lower()
    if type_hint == "string":
        return None, s
    # intentar numérico
    try:
        if "." in s:
            return float(s), None
        return float(int(s)), None
    except ValueError:
        return None, s


class SnmpClient:
    """Un cliente por dispositivo (liviano, stateless)."""

    def __init__(
        self,
        host: str,
        community: str,
        port: int = 161,
        timeout_ms: int = 1500,
        retries: int = 2,
    ):
        self.host = host
        self.community = community
        self.port = port
        self.timeout_s = max(0.2, timeout_ms / 1000.0)
        self.retries = max(0, int(retries))

    # ------------------------------------------------------------------

    def _auth(self) -> CommunityData:
        return CommunityData(self.community, mpModel=1)  # v2c

    async def _target(self) -> UdpTransportTarget:
        # En pysnmp 6.x, UdpTransportTarget.create es async; en otras versiones
        # el constructor directo funciona. Intentamos ambos.
        try:
            return await UdpTransportTarget.create(
                (self.host, self.port),
                timeout=self.timeout_s,
                retries=self.retries,
            )
        except AttributeError:
            return UdpTransportTarget(
                (self.host, self.port),
                timeout=self.timeout_s,
                retries=self.retries,
            )

    # ------------------------------------------------------------------

    async def get_many(self, oids: list[dict[str, Any]]) -> SnmpResult:
        """oids: lista de {key, oid, type}. Hace GETs secuenciales."""
        if not oids:
            return SnmpResult(ok=True, values={}, raw={})

        loop = asyncio.get_event_loop()
        t0 = loop.time()

        engine = SnmpEngine()
        auth = self._auth()
        try:
            target = await self._target()
        except Exception as exc:
            return SnmpResult(ok=False, values={}, raw={}, error=f"transport: {exc}")

        values: dict[str, Any] = {}
        raw: dict[str, str] = {}
        any_ok = False
        last_err: str | None = None

        for spec in oids:
            key = spec.get("key") or spec.get("oid")
            oid = spec.get("oid")
            type_hint = spec.get("type", "")
            if not oid:
                continue
            try:
                err_ind, err_status, _err_idx, varbinds = await get_cmd(
                    engine, auth, target, ContextData(),
                    ObjectType(ObjectIdentity(oid)),
                )
                if err_ind:
                    last_err = str(err_ind)
                    continue
                if err_status:
                    last_err = str(err_status.prettyPrint())
                    continue
                for vb_oid, vb_val in varbinds:
                    raw_str = vb_val.prettyPrint()
                    raw[key] = raw_str
                    num, text = _normalize_value(raw_str, type_hint)
                    values[key] = num if num is not None else text
                    any_ok = True
            except Exception as exc:
                last_err = f"{key}: {exc}"
                continue

        latency_ms = (loop.time() - t0) * 1000.0
        return SnmpResult(
            ok=any_ok,
            values=values,
            raw=raw,
            error=None if any_ok else last_err,
            latency_ms=latency_ms,
        )

    # ------------------------------------------------------------------

    async def walk_interfaces(self, max_rows: int = 256) -> list[dict[str, Any]]:
        """Hace un 'walk' limitado de las columnas principales de IF-MIB."""
        engine = SnmpEngine()
        auth = self._auth()
        try:
            target = await self._target()
        except Exception:
            return []

        by_index: dict[int, dict[str, Any]] = {}

        for col_key, col_oid in IF_MIB_COLUMNS.items():
            try:
                # bulk walk
                async for (
                    err_ind, err_status, _err_idx, varbinds
                ) in _walk_bulk(engine, auth, target, col_oid, max_rows):
                    if err_ind or err_status:
                        break
                    for vb_oid, vb_val in varbinds:
                        s_oid = str(vb_oid)
                        try:
                            idx = int(s_oid.rsplit(".", 1)[-1])
                        except ValueError:
                            continue
                        # stop si ya salimos de la columna
                        if not s_oid.startswith(col_oid):
                            break
                        row = by_index.setdefault(idx, {"index": idx})
                        row[col_key] = vb_val.prettyPrint()
            except Exception as exc:
                log.debug("walk %s error: %s", col_key, exc)
                continue

        rows = [by_index[k] for k in sorted(by_index)]
        # convert ifAdminStatus/ifOperStatus a texto legible
        status_map = {"1": "up", "2": "down", "3": "testing",
                      "4": "unknown", "5": "dormant", "6": "notPresent",
                      "7": "lowerLayerDown"}
        for r in rows:
            for k in ("ifAdminStatus", "ifOperStatus"):
                if k in r:
                    r[k + "_text"] = status_map.get(str(r[k]), r[k])
        return rows


async def _walk_bulk(engine, auth, target, base_oid: str, max_rows: int):
    """Generator compat para bulk_cmd walk."""
    # Algunos builds de pysnmp exigen lexicographicMode=False
    gen = bulk_cmd(
        engine, auth, target, ContextData(),
        0, min(max_rows, 25),
        ObjectType(ObjectIdentity(base_oid)),
        lexicographicMode=False,
    )
    async for item in gen:
        yield item
