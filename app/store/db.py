"""
Capa de persistencia SQLite.

Uso:
    store = Store(db_path)
    store.init_schema()
    store.upsert_device(device_config)
    store.add_metric(device_id, "cpu_5m", 12.3)
    ...

Todas las operaciones son thread-safe (lock interno).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from ..config import DeviceConfig

log = logging.getLogger(__name__)

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def _now_iso() -> str:
    return datetime.utcnow().isoformat(timespec="seconds")


class Store:
    """Acceso a la base de datos SQLite."""

    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            self.db_path, check_same_thread=False, isolation_level=None
        )
        self._conn.row_factory = sqlite3.Row

    # ----- Schema --------------------------------------------------------

    def init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ----- Devices -------------------------------------------------------

    def upsert_device(self, dev: DeviceConfig) -> int:
        """Inserta o actualiza un dispositivo por 'name' y devuelve su id."""
        with self._lock, self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO devices (
                    name, ip, mac, site, config_path,
                    config_file_order, config_index_in_file,
                    group_name, status
                )
                VALUES (?,?,?,?,?,?,?,?, 'UNKNOWN')
                ON CONFLICT(name) DO UPDATE SET
                    ip=excluded.ip,
                    mac=excluded.mac,
                    site=excluded.site,
                    config_path=excluded.config_path,
                    config_file_order=excluded.config_file_order,
                    config_index_in_file=excluded.config_index_in_file,
                    group_name=excluded.group_name
                """,
                (
                    dev.name, dev.ip, dev.mac, dev.site, dev.config_path,
                    dev.config_file_order, dev.config_index_in_file,
                    dev.group_name,
                ),
            )
            row = self._conn.execute(
                "SELECT id FROM devices WHERE name=?", (dev.name,)
            ).fetchone()
            return int(row["id"])

    def set_device_status(self, device_id: int, status: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE devices SET status=?, last_seen=? WHERE id=?",
                (status, _now_iso(), device_id),
            )

    def get_device_status(self, device_id: int) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT status FROM devices WHERE id=?", (device_id,)
            ).fetchone()
            return row["status"] if row else None

    def list_devices(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, name, ip, mac, site, config_path,
                       config_file_order, config_index_in_file,
                       group_name, last_seen, status
                FROM devices
                ORDER BY config_file_order ASC, config_index_in_file ASC,
                         name ASC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def get_device(self, device_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM devices WHERE id=?", (device_id,)
            ).fetchone()
            return dict(row) if row else None

    def get_device_by_ip(self, ip: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM devices WHERE ip=? LIMIT 1", (ip,)
            ).fetchone()
            return dict(row) if row else None

    # ----- Metrics -------------------------------------------------------

    def add_metric(
        self,
        device_id: int,
        key: str,
        value: float | None = None,
        value_text: str | None = None,
        ts: str | None = None,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO metrics (device_id, key, value, value_text, ts) "
                "VALUES (?,?,?,?,?)",
                (device_id, key, value, value_text, ts or _now_iso()),
            )

    def add_metrics_bulk(
        self, device_id: int, items: Iterable[tuple[str, float | None, str | None]]
    ) -> None:
        ts = _now_iso()
        rows = [(device_id, k, v, vt, ts) for (k, v, vt) in items]
        if not rows:
            return
        with self._lock, self._conn:
            self._conn.executemany(
                "INSERT INTO metrics (device_id, key, value, value_text, ts) "
                "VALUES (?,?,?,?,?)",
                rows,
            )

    def latest_metrics(self, device_id: int) -> dict[str, dict]:
        """Devuelve el último valor por key."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT m.key, m.value, m.value_text, m.ts
                FROM metrics m
                JOIN (
                    SELECT key, MAX(ts) AS max_ts
                    FROM metrics
                    WHERE device_id=?
                    GROUP BY key
                ) last ON last.key=m.key AND last.max_ts=m.ts
                WHERE m.device_id=?
                """,
                (device_id, device_id),
            ).fetchall()
            return {
                r["key"]: {
                    "value": r["value"],
                    "value_text": r["value_text"],
                    "ts": r["ts"],
                }
                for r in rows
            }

    def metric_history(
        self, device_id: int, key: str, since_iso: str, limit: int = 2000
    ) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT ts, value, value_text
                FROM metrics
                WHERE device_id=? AND key=? AND ts>=?
                ORDER BY ts ASC
                LIMIT ?
                """,
                (device_id, key, since_iso, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    # ----- Checks --------------------------------------------------------

    def add_check(
        self,
        device_id: int,
        type_: str,
        ok: bool,
        latency_ms: float | None = None,
        detail: str | None = None,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO checks (device_id, type, ok, latency_ms, detail, ts) "
                "VALUES (?,?,?,?,?,?)",
                (device_id, type_, 1 if ok else 0, latency_ms, detail, _now_iso()),
            )

    def latest_checks(self, device_id: int) -> dict[str, dict]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT c.type, c.ok, c.latency_ms, c.detail, c.ts
                FROM checks c
                JOIN (
                    SELECT type, MAX(ts) AS max_ts
                    FROM checks
                    WHERE device_id=?
                    GROUP BY type
                ) last ON last.type=c.type AND last.max_ts=c.ts
                WHERE c.device_id=?
                """,
                (device_id, device_id),
            ).fetchall()
            return {
                r["type"]: {
                    "ok": bool(r["ok"]),
                    "latency_ms": r["latency_ms"],
                    "detail": r["detail"],
                    "ts": r["ts"],
                }
                for r in rows
            }

    # ----- Events --------------------------------------------------------

    def add_event(
        self,
        device_id: int | None,
        type_: str,
        level: str,
        message: str,
        data: dict | None = None,
    ) -> int:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO events (device_id, type, level, message, data_json, ts) "
                "VALUES (?,?,?,?,?,?)",
                (
                    device_id, type_, level, message,
                    json.dumps(data) if data else None, _now_iso(),
                ),
            )
            return int(cur.lastrowid)

    def recent_events(
        self, device_id: int | None = None, limit: int = 200
    ) -> list[dict]:
        with self._lock:
            if device_id is None:
                rows = self._conn.execute(
                    "SELECT * FROM events ORDER BY ts DESC LIMIT ?", (limit,)
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM events WHERE device_id=? "
                    "ORDER BY ts DESC LIMIT ?",
                    (device_id, limit),
                ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                if d.get("data_json"):
                    try:
                        d["data"] = json.loads(d["data_json"])
                    except Exception:
                        d["data"] = None
                out.append(d)
            return out

    def events_since(self, since_iso: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM events WHERE ts>=? ORDER BY ts ASC",
                (since_iso,),
            ).fetchall()
            return [dict(r) for r in rows]

    # ----- Syslog --------------------------------------------------------

    def add_syslog(
        self,
        device_id: int | None,
        facility: int | None,
        severity: int | None,
        message: str,
        raw: str,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO syslog (device_id, facility, severity, message, raw, ts) "
                "VALUES (?,?,?,?,?,?)",
                (device_id, facility, severity, message, raw, _now_iso()),
            )

    def recent_syslog(self, device_id: int, limit: int = 500) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM syslog WHERE device_id=? ORDER BY ts DESC LIMIT ?",
                (device_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    # ----- MAC flaps -----------------------------------------------------

    def add_macflap(
        self,
        device_id: int | None,
        mac: str,
        vlan: int | None,
        port_a: str | None,
        port_b: str | None,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO macflaps (device_id, mac, vlan, port_a, port_b, ts) "
                "VALUES (?,?,?,?,?,?)",
                (device_id, mac, vlan, port_a, port_b, _now_iso()),
            )

    def recent_macflaps(self, device_id: int, limit: int = 200) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM macflaps WHERE device_id=? ORDER BY ts DESC LIMIT ?",
                (device_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def macflap_count_since(
        self, device_id: int, since_iso: str, mac: str | None = None
    ) -> int:
        with self._lock:
            if mac is None:
                row = self._conn.execute(
                    "SELECT COUNT(*) AS n FROM macflaps "
                    "WHERE device_id=? AND ts>=?",
                    (device_id, since_iso),
                ).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT COUNT(*) AS n FROM macflaps "
                    "WHERE device_id=? AND ts>=? AND mac=?",
                    (device_id, since_iso, mac),
                ).fetchone()
            return int(row["n"]) if row else 0

    # ----- Alertas enviadas ---------------------------------------------

    def log_alert_sent(
        self,
        subject: str,
        recipients: list[str],
        event_ids: list[int],
        status: str,
        error: str | None = None,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO alerts_sent (ts, subject, recipients, "
                "event_ids_json, status, error) VALUES (?,?,?,?,?,?)",
                (
                    _now_iso(), subject, ",".join(recipients),
                    json.dumps(event_ids), status, error,
                ),
            )

    # ----- Utilidades ----------------------------------------------------

    @staticmethod
    def iso_since(minutes: int) -> str:
        return (datetime.utcnow() - timedelta(minutes=minutes)).isoformat(
            timespec="seconds"
        )
