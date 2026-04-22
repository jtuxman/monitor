"""Check HTTP GET con verificación de status code."""

from __future__ import annotations

import logging
import time

import httpx

from .models import CheckResult

log = logging.getLogger(__name__)


async def check_http(
    url: str, expect_status: int = 200, timeout_s: float = 5.0
) -> CheckResult:
    if not url:
        return CheckResult(ok=False, detail="url vacía")
    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(
            timeout=timeout_s,
            verify=False,  # switches suelen usar certs self-signed
            follow_redirects=True,
        ) as client:
            resp = await client.get(url)
        lat = (time.monotonic() - t0) * 1000.0
        ok = resp.status_code == expect_status
        return CheckResult(
            ok=ok,
            latency_ms=lat,
            detail=f"status={resp.status_code} (esperado {expect_status})",
        )
    except Exception as exc:
        lat = (time.monotonic() - t0) * 1000.0
        return CheckResult(ok=False, latency_ms=lat, detail=f"error: {exc}")
