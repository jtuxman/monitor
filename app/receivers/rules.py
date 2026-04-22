"""
Motor de reglas para tipificar líneas de syslog / traps.

Cada regla es un dict con:
  - type:     tipo de evento (MAC_FLAP, LINK_DOWN, SEC_LOGIN, ...)
  - regex:    regex que debe coincidir
  - level:    info | warn | critical
  - fields:   mapeo de groupdict del regex a campos estructurados

La lista de reglas se construye por defecto con la regla obligatoria de
MAC flap; pueden agregarse más programáticamente o extenderse por config.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)


@dataclass
class ParsedEvent:
    type: str
    level: str
    message: str
    data: dict[str, Any]


# Reglas por defecto, cubren los casos clave del Cisco 9300.
DEFAULT_RULES: list[dict[str, Any]] = [
    # %SW_MATM-4-MACFLAP_NOTIF: Host 9a91.f15b.2680 in vlan 201 is flapping
    # between port Twe1/0/14 and port Twe1/0/19
    {
        "type": "MAC_FLAP",
        "level": "warn",
        "regex": re.compile(
            r"%SW_MATM-\d+-MACFLAP_NOTIF:\s*Host\s+"
            r"(?P<mac>[0-9a-fA-F\.:-]+)\s+in\s+vlan\s+(?P<vlan>\d+)\s+"
            r"is\s+flapping\s+between\s+port\s+(?P<port_a>\S+)\s+"
            r"and\s+port\s+(?P<port_b>\S+)",
            re.IGNORECASE,
        ),
    },
    # %LINEPROTO-5-UPDOWN: Line protocol on Interface X, changed state to down/up
    {
        "type": "LINK_DOWN",
        "level": "warn",
        "regex": re.compile(
            r"%LINEPROTO-\d+-UPDOWN:\s*Line protocol on Interface\s+"
            r"(?P<iface>\S+?),\s*changed state to\s+down",
            re.IGNORECASE,
        ),
    },
    {
        "type": "LINK_UP",
        "level": "info",
        "regex": re.compile(
            r"%LINEPROTO-\d+-UPDOWN:\s*Line protocol on Interface\s+"
            r"(?P<iface>\S+?),\s*changed state to\s+up",
            re.IGNORECASE,
        ),
    },
    # %LINK-3-UPDOWN: Interface X, changed state to down/up
    {
        "type": "LINK_DOWN",
        "level": "warn",
        "regex": re.compile(
            r"%LINK-\d+-UPDOWN:\s*Interface\s+(?P<iface>\S+?),\s*"
            r"changed state to\s+down",
            re.IGNORECASE,
        ),
    },
    # Eventos de seguridad
    {
        "type": "SEC_LOGIN",
        "level": "warn",
        "regex": re.compile(
            r"%SEC_LOGIN-\d+-\S+:\s*(?P<detail>.*)",
            re.IGNORECASE,
        ),
    },
]


class RuleEngine:
    def __init__(self, extra_rules: list[dict[str, Any]] | None = None):
        self.rules = list(DEFAULT_RULES)
        if extra_rules:
            for r in extra_rules:
                if isinstance(r.get("regex"), str):
                    r = dict(r)
                    r["regex"] = re.compile(r["regex"], re.IGNORECASE)
                self.rules.append(r)

    def parse(self, message: str) -> ParsedEvent | None:
        for rule in self.rules:
            m = rule["regex"].search(message)
            if not m:
                continue
            data = {k: v for k, v in m.groupdict().items() if v is not None}
            # Normalización específica para MAC
            if rule["type"] == "MAC_FLAP" and "mac" in data:
                data["mac"] = _normalize_mac(data["mac"])
                if "vlan" in data:
                    try:
                        data["vlan"] = int(data["vlan"])
                    except (TypeError, ValueError):
                        pass
            return ParsedEvent(
                type=rule["type"],
                level=rule.get("level", "info"),
                message=message,
                data=data,
            )
        return None


def _normalize_mac(s: str) -> str:
    """Acepta formatos cisco (aaaa.bbbb.cccc) o separados por : / -.
    Devuelve aa:bb:cc:dd:ee:ff en minúsculas.
    """
    hexs = re.sub(r"[^0-9a-fA-F]", "", s).lower()
    if len(hexs) != 12:
        return s.lower()
    return ":".join(hexs[i:i + 2] for i in range(0, 12, 2))
