"""Check de ping ICMP real usando icmplib (requiere CAP_NET_RAW)."""

from __future__ import annotations

import logging

from icmplib import async_ping

from .models import CheckResult

log = logging.getLogger(__name__)


async def check_ping(
    host: str, timeout_ms: int = 1000, count: int = 2
) -> CheckResult:
    try:
        res = await async_ping(
            address=host,
            count=count,
            interval=0.2,
            timeout=max(0.1, timeout_ms / 1000.0),
            privileged=True,   # ICMP real; requiere CAP_NET_RAW o root
        )
        if res.is_alive:
            return CheckResult(
                ok=True,
                latency_ms=float(res.avg_rtt),
                detail=f"loss={res.packet_loss:.0%} rtt_avg={res.avg_rtt:.2f}ms",
            )
        return CheckResult(ok=False, detail="no reply")
    except PermissionError:
        return CheckResult(
            ok=False,
            detail=(
                "ICMP privilegiado no permitido. "
                "Otorga CAP_NET_RAW al intérprete o ejecuta con systemd "
                "(AmbientCapabilities=CAP_NET_RAW)."
            ),
        )
    except Exception as exc:
        return CheckResult(ok=False, detail=f"error: {exc}")
