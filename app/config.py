"""
Carga y validación de archivos de configuración.

Soporta dos formatos en configs/devices/:
  - Archivo individual: un dispositivo por archivo.
  - Archivo de grupo:   kind: group  con defaults + devices: [...]

Orden de carga:
  - Archivos ordenados alfabéticamente por nombre.
  - Dentro de cada archivo, los dispositivos en el orden del YAML.

Se expone:
  - load_alerts_config(path) -> AlertsConfig
  - load_devices(devices_dir) -> list[DeviceConfig]
  - SNMP_PROFILES (dict): perfiles predefinidos (cisco_9300).
"""

from __future__ import annotations

import copy
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Perfiles SNMP predefinidos
# ---------------------------------------------------------------------------

# Para Cisco 9300 (IOS-XE). Los índices `.1` en algunos OIDs son el id del
# procesador / pool y suelen ser válidos en la mayoría de 9300. Si alguno
# no existe, simplemente quedará como "error" en esa métrica.
SNMP_PROFILES: dict[str, list[dict[str, Any]]] = {
    "cisco_9300": [
        # Identidad / uptime
        {"key": "sysName",     "oid": "1.3.6.1.2.1.1.5.0",  "type": "string"},
        {"key": "sysDescr",    "oid": "1.3.6.1.2.1.1.1.0",  "type": "string"},
        {"key": "sysUpTime",   "oid": "1.3.6.1.2.1.1.3.0",  "type": "ticks"},
        # CPU: CISCO-PROCESS-MIB, primer procesador (índice .1)
        {"key": "cpu_5s",  "oid": "1.3.6.1.4.1.9.9.109.1.1.1.1.6.1",  "type": "gauge"},
        {"key": "cpu_1m",  "oid": "1.3.6.1.4.1.9.9.109.1.1.1.1.7.1",  "type": "gauge"},
        {"key": "cpu_5m",  "oid": "1.3.6.1.4.1.9.9.109.1.1.1.1.8.1",  "type": "gauge"},
        # Memoria (CISCO-ENHANCED-MEMPOOL-MIB, pool .1 / tipo procesador)
        {"key": "mem_used", "oid": "1.3.6.1.4.1.9.9.221.1.1.1.1.18.1.1", "type": "counter"},
        {"key": "mem_free", "oid": "1.3.6.1.4.1.9.9.221.1.1.1.1.20.1.1", "type": "counter"},
    ]
}


# ---------------------------------------------------------------------------
# Modelos (dataclasses ligeras)
# ---------------------------------------------------------------------------


@dataclass
class SnmpConfig:
    version: str = "v2c"
    community: str = "public"
    port: int = 161
    timeout_ms: int = 1500
    retries: int = 2
    profile: str = ""
    oids: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class PingConfig:
    enabled: bool = True
    interval_s: int = 30
    timeout_ms: int = 1000


@dataclass
class HttpConfig:
    enabled: bool = False
    url: str = ""
    expect_status: int = 200
    interval_s: int = 60
    timeout_s: int = 5


@dataclass
class SshConfig:
    enabled: bool = True
    port: int = 22
    interval_s: int = 60
    timeout_s: int = 5


@dataclass
class ChecksConfig:
    ping: PingConfig = field(default_factory=PingConfig)
    http: HttpConfig = field(default_factory=HttpConfig)
    ssh: SshConfig = field(default_factory=SshConfig)


@dataclass
class ReceiversConfig:
    syslog_enabled: bool = True
    traps_enabled: bool = True


@dataclass
class SchedulingConfig:
    poll_interval_s: int = 30


@dataclass
class DeviceAlerts:
    extra_recipients: list[str] = field(default_factory=list)
    thresholds: dict[str, dict[str, float]] = field(default_factory=dict)
    critical_interfaces: list[str] = field(default_factory=list)


@dataclass
class DeviceConfig:
    name: str
    ip: str
    site: str | None = None
    mac: str | None = None
    snmp: SnmpConfig = field(default_factory=SnmpConfig)
    checks: ChecksConfig = field(default_factory=ChecksConfig)
    receivers: ReceiversConfig = field(default_factory=ReceiversConfig)
    scheduling: SchedulingConfig = field(default_factory=SchedulingConfig)
    alerts: DeviceAlerts = field(default_factory=DeviceAlerts)

    # Metadata para ordenación y agrupación visual
    config_path: str = ""
    config_file_order: int = 0     # orden del archivo (0,1,2,...)
    config_index_in_file: int = 0  # índice dentro del archivo
    group_name: str | None = None  # None => archivo individual


@dataclass
class SmtpConfig:
    enabled: bool = False
    host: str = ""
    port: int = 587
    username: str = ""
    password: str = ""
    use_starttls: bool = True
    use_ssl: bool = False
    from_: str = ""
    to: list[str] = field(default_factory=list)
    cc: list[str] = field(default_factory=list)


@dataclass
class AlertsConfig:
    smtp: SmtpConfig = field(default_factory=SmtpConfig)
    public_base_url: str = "http://localhost:8080"
    grouping_window_s: int = 60
    max_events_per_email: int = 200
    re_alert_after_min: int = 30
    notify_recovery: bool = True
    thresholds_defaults: dict[str, dict[str, float]] = field(default_factory=dict)
    event_rules_alert: dict[str, dict[str, Any]] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _deep_merge(base: dict, overlay: dict) -> dict:
    """Merge profundo: overlay sobrescribe claves de base."""
    result = copy.deepcopy(base)
    for k, v in overlay.items():
        if (
            k in result
            and isinstance(result[k], dict)
            and isinstance(v, dict)
        ):
            result[k] = _deep_merge(result[k], v)
        else:
            result[k] = copy.deepcopy(v)
    return result


def _parse_snmp(d: dict) -> SnmpConfig:
    profile = (d or {}).get("profile", "") or ""
    extra_oids = list((d or {}).get("oids", []) or [])
    base_oids = list(SNMP_PROFILES.get(profile, []))
    # Evitar duplicados por key
    seen_keys = {o.get("key") for o in base_oids}
    for o in extra_oids:
        if o.get("key") not in seen_keys:
            base_oids.append(o)
            seen_keys.add(o.get("key"))
    return SnmpConfig(
        version=(d or {}).get("version", "v2c"),
        community=(d or {}).get("community", "public"),
        port=int((d or {}).get("port", 161)),
        timeout_ms=int((d or {}).get("timeout_ms", 1500)),
        retries=int((d or {}).get("retries", 2)),
        profile=profile,
        oids=base_oids,
    )


def _parse_checks(d: dict) -> ChecksConfig:
    d = d or {}
    p = d.get("ping") or {}
    h = d.get("http") or {}
    s = d.get("ssh") or {}
    return ChecksConfig(
        ping=PingConfig(
            enabled=bool(p.get("enabled", True)),
            interval_s=int(p.get("interval_s", 30)),
            timeout_ms=int(p.get("timeout_ms", 1000)),
        ),
        http=HttpConfig(
            enabled=bool(h.get("enabled", False)),
            url=str(h.get("url", "")),
            expect_status=int(h.get("expect_status", 200)),
            interval_s=int(h.get("interval_s", 60)),
            timeout_s=int(h.get("timeout_s", 5)),
        ),
        ssh=SshConfig(
            enabled=bool(s.get("enabled", True)),
            port=int(s.get("port", 22)),
            interval_s=int(s.get("interval_s", 60)),
            timeout_s=int(s.get("timeout_s", 5)),
        ),
    )


def _parse_receivers(d: dict) -> ReceiversConfig:
    d = d or {}
    sl = d.get("syslog") or {}
    tr = d.get("traps") or {}
    return ReceiversConfig(
        syslog_enabled=bool(sl.get("enabled", True)),
        traps_enabled=bool(tr.get("enabled", True)),
    )


def _parse_scheduling(d: dict) -> SchedulingConfig:
    d = d or {}
    return SchedulingConfig(poll_interval_s=int(d.get("poll_interval_s", 30)))


def _parse_device_alerts(d: dict) -> DeviceAlerts:
    d = d or {}
    return DeviceAlerts(
        extra_recipients=list(d.get("extra_recipients", []) or []),
        thresholds=dict(d.get("thresholds", {}) or {}),
        critical_interfaces=list(d.get("critical_interfaces", []) or []),
    )


def _build_device(
    raw: dict,
    config_path: str,
    config_file_order: int,
    index_in_file: int,
    group_name: str | None,
    fallback_name: str | None = None,
) -> DeviceConfig:
    if not raw.get("ip"):
        raise ValueError("falta 'ip'")
    name = raw.get("name") or fallback_name
    if not name:
        raise ValueError("falta 'name' y no se pudo autogenerar")
    return DeviceConfig(
        name=str(name),
        ip=str(raw["ip"]),
        site=raw.get("site"),
        mac=raw.get("mac"),
        snmp=_parse_snmp(raw.get("snmp") or {}),
        checks=_parse_checks(raw.get("checks") or {}),
        receivers=_parse_receivers(raw.get("receivers") or {}),
        scheduling=_parse_scheduling(raw.get("scheduling") or {}),
        alerts=_parse_device_alerts(raw.get("alerts") or {}),
        config_path=config_path,
        config_file_order=config_file_order,
        config_index_in_file=index_in_file,
        group_name=group_name,
    )


# ---------------------------------------------------------------------------
# Loaders públicos
# ---------------------------------------------------------------------------


def load_alerts_config(path: str | Path) -> AlertsConfig:
    """Carga configs/alerts.yml (si existe)."""
    p = Path(path)
    if not p.exists():
        log.warning("alerts.yml no encontrado en %s; uso valores por defecto", p)
        return AlertsConfig()
    with p.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}

    smtp_raw = raw.get("smtp") or {}
    smtp = SmtpConfig(
        enabled=bool(smtp_raw.get("enabled", False)),
        host=str(smtp_raw.get("host", "")),
        port=int(smtp_raw.get("port", 587)),
        username=str(smtp_raw.get("username", "")),
        password=str(smtp_raw.get("password", "")),
        use_starttls=bool(smtp_raw.get("use_starttls", True)),
        use_ssl=bool(smtp_raw.get("use_ssl", False)),
        from_=str(smtp_raw.get("from", "")),
        to=list(smtp_raw.get("to", []) or []),
        cc=list(smtp_raw.get("cc", []) or []),
    )

    grouping = raw.get("grouping") or {}
    re_alert = raw.get("re_alert") or {}

    return AlertsConfig(
        smtp=smtp,
        public_base_url=str(raw.get("public_base_url", "http://localhost:8080")),
        grouping_window_s=int(grouping.get("window_seconds", 60)),
        max_events_per_email=int(grouping.get("max_events_per_email", 200)),
        re_alert_after_min=int(re_alert.get("after_minutes", 30)),
        notify_recovery=bool(re_alert.get("notify_recovery", True)),
        thresholds_defaults=dict(raw.get("thresholds_defaults", {}) or {}),
        event_rules_alert=dict(raw.get("event_rules_alert", {}) or {}),
    )


def _is_group(raw: dict) -> bool:
    return str(raw.get("kind", "")).lower() == "group"


def _normalize_group_device_entry(entry: Any) -> dict:
    """Acepta una IP string, un dict con ip/name, etc."""
    if isinstance(entry, str):
        return {"ip": entry}
    if isinstance(entry, dict):
        return dict(entry)
    raise ValueError(f"entrada de dispositivo inválida en grupo: {entry!r}")


def load_devices(devices_dir: str | Path) -> list[DeviceConfig]:
    """Carga todos los .yml/.yaml de configs/devices/.

    - Ignora archivos terminados en .example.yml/.example.yaml.
    - Procesa archivos por orden alfabético ascendente del nombre.
    - Dispositivos dentro de un archivo de grupo mantienen su orden.
    """
    d = Path(devices_dir)
    if not d.exists():
        log.warning("Carpeta de devices no existe: %s", d)
        return []

    files = sorted(
        [p for p in d.iterdir()
         if p.is_file()
         and p.suffix.lower() in (".yml", ".yaml")
         and ".example" not in p.name.lower()],
        key=lambda x: x.name,
    )

    devices: list[DeviceConfig] = []
    seen_names: set[str] = set()

    for file_idx, fp in enumerate(files):
        try:
            with fp.open("r", encoding="utf-8") as f:
                raw = yaml.safe_load(f) or {}
        except Exception as exc:
            log.error("Error leyendo %s: %s", fp, exc)
            continue

        if not isinstance(raw, dict):
            log.error("Formato inválido en %s (se esperaba dict)", fp)
            continue

        try:
            if _is_group(raw):
                group_name = str(raw.get("group_name") or fp.stem)
                defaults = raw.get("defaults") or {}
                site_default = raw.get("site")
                entries = raw.get("devices") or []
                for i, entry in enumerate(entries):
                    entry_dict = _normalize_group_device_entry(entry)
                    overrides = entry_dict.pop("overrides", None) or {}
                    merged = _deep_merge(defaults, entry_dict)
                    merged = _deep_merge(merged, overrides)
                    if "site" not in merged and site_default:
                        merged["site"] = site_default
                    # Autogenerar name si no viene
                    fallback = f"{group_name}-{merged.get('ip','?')}"
                    dev = _build_device(
                        merged,
                        config_path=str(fp),
                        config_file_order=file_idx,
                        index_in_file=i,
                        group_name=group_name,
                        fallback_name=fallback,
                    )
                    if dev.name in seen_names:
                        log.error("Nombre duplicado '%s' en %s; se omite",
                                  dev.name, fp)
                        continue
                    seen_names.add(dev.name)
                    devices.append(dev)
            else:
                dev = _build_device(
                    raw,
                    config_path=str(fp),
                    config_file_order=file_idx,
                    index_in_file=0,
                    group_name=None,
                )
                if dev.name in seen_names:
                    log.error("Nombre duplicado '%s' en %s; se omite",
                              dev.name, fp)
                    continue
                seen_names.add(dev.name)
                devices.append(dev)
        except Exception as exc:
            log.error("Error validando %s: %s", fp, exc)
            continue

    # Ordenar explícitamente por (archivo, índice)
    devices.sort(key=lambda x: (x.config_file_order, x.config_index_in_file))
    log.info("Cargados %d dispositivos desde %d archivo(s)",
             len(devices), len(files))
    return devices


# Ruta por defecto
CONFIGS_DIR = Path(__file__).resolve().parent.parent / "configs"
DEVICES_DIR = CONFIGS_DIR / "devices"
ALERTS_YML = CONFIGS_DIR / "alerts.yml"
DATA_DIR = Path(__file__).resolve().parent.parent / "data"
DB_PATH = DATA_DIR / "monitor.db"
