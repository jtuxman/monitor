"""Checks de red: ping ICMP, HTTP, SSH (TCP)."""

from .models import CheckResult
from .ping import check_ping
from .http import check_http
from .ssh import check_ssh

__all__ = ["CheckResult", "check_ping", "check_http", "check_ssh"]
