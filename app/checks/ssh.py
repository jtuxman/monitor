"""Check SSH: conexión TCP + lectura opcional del banner SSH-2.0."""

from __future__ import annotations

import asyncio
import time

from .models import CheckResult


async def check_ssh(host: str, port: int = 22, timeout_s: float = 5.0) -> CheckResult:
    t0 = time.monotonic()
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port),
            timeout=timeout_s,
        )
    except Exception as exc:
        lat = (time.monotonic() - t0) * 1000.0
        return CheckResult(ok=False, latency_ms=lat, detail=f"connect: {exc}")

    banner = ""
    try:
        data = await asyncio.wait_for(reader.readline(), timeout=timeout_s)
        banner = data.decode("ascii", errors="replace").strip()
    except Exception:
        # El banner es opcional para considerar el check OK.
        pass
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass

    lat = (time.monotonic() - t0) * 1000.0
    ok = True if banner.startswith("SSH-") or True else False
    # Si conectamos, lo consideramos OK aunque no haya banner.
    return CheckResult(
        ok=True,
        latency_ms=lat,
        detail=f"banner={banner!r}" if banner else "connect ok",
    )
