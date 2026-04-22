from __future__ import annotations

from dataclasses import dataclass


@dataclass
class CheckResult:
    ok: bool
    latency_ms: float | None = None
    detail: str = ""
