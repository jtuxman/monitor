"""
Aplicación web FastAPI.

- `/`                   dashboard con widgets por dispositivo
- `/device/{id}`        detalle con pestañas (overview, eventos, syslog, macflaps)
- `/api/devices`        lista JSON con último estado y métricas clave
- `/api/devices/{id}`   datos completos de un dispositivo
- `/api/devices/{id}/metrics?key=...&since_minutes=...`   historial
- `/api/devices/{id}/events|syslog|macflaps`              últimos registros
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ..store.db import Store

TEMPLATES_DIR = Path(__file__).with_name("templates")
STATIC_DIR = Path(__file__).with_name("static")


def create_app(store: Store) -> FastAPI:
    app = FastAPI(title="Monitor SNMP Web", version="0.1.0")
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

    # ------------------------------------------------------------------
    # HTML
    # ------------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    async def dashboard(request: Request):
        devices = store.list_devices()
        # Agrupar por archivo de config para mostrar secciones
        sections: list[dict[str, Any]] = []
        by_key: dict[tuple, dict[str, Any]] = {}
        for d in devices:
            key = (d["config_file_order"], d["config_path"], d["group_name"])
            if key not in by_key:
                section = {
                    "order": d["config_file_order"],
                    "config_path": d["config_path"],
                    "group_name": d["group_name"],
                    "title": (
                        d["group_name"]
                        or (Path(d["config_path"] or "").name or "")
                    ),
                    "devices": [],
                }
                by_key[key] = section
                sections.append(section)
            # enriquecer con último estado y métricas
            latest = store.latest_metrics(d["id"])
            d["_cpu"] = _pick(latest, ("cpu_1m", "cpu_5m", "cpu_5s"))
            d["_temp"] = _pick(latest, ("temperature_c",))
            since = Store.iso_since(5)  # últimos 5 min
            d["_mac_flaps_recent"] = store.macflap_count_since(d["id"], since)
            by_key[key]["devices"].append(d)

        sections.sort(key=lambda s: s["order"])
        return templates.TemplateResponse(
            "dashboard.html",
            {"request": request, "sections": sections,
             "total": len(devices),
             "now": datetime.utcnow().isoformat(timespec='seconds')},
        )

    @app.get("/device/{device_id}", response_class=HTMLResponse)
    async def device_detail(request: Request, device_id: int):
        dev = store.get_device(device_id)
        if not dev:
            raise HTTPException(404, "Dispositivo no encontrado")
        latest_metrics = store.latest_metrics(device_id)
        latest_checks = store.latest_checks(device_id)
        events = store.recent_events(device_id, limit=200)
        syslog = store.recent_syslog(device_id, limit=200)
        macflaps = store.recent_macflaps(device_id, limit=200)
        return templates.TemplateResponse(
            "device.html",
            {
                "request": request,
                "dev": dev,
                "latest_metrics": latest_metrics,
                "latest_checks": latest_checks,
                "events": events,
                "syslog": syslog,
                "macflaps": macflaps,
            },
        )

    # ------------------------------------------------------------------
    # API JSON
    # ------------------------------------------------------------------

    @app.get("/api/devices")
    async def api_devices():
        devs = store.list_devices()
        out = []
        for d in devs:
            latest = store.latest_metrics(d["id"])
            checks = store.latest_checks(d["id"])
            out.append({
                **d,
                "latest_metrics": latest,
                "latest_checks": checks,
                "mac_flaps_5min": store.macflap_count_since(
                    d["id"], Store.iso_since(5)
                ),
            })
        return JSONResponse(out)

    @app.get("/api/devices/{device_id}")
    async def api_device(device_id: int):
        dev = store.get_device(device_id)
        if not dev:
            raise HTTPException(404, "not found")
        return {
            "device": dev,
            "latest_metrics": store.latest_metrics(device_id),
            "latest_checks": store.latest_checks(device_id),
        }

    @app.get("/api/devices/{device_id}/metrics")
    async def api_metrics(device_id: int, key: str, since_minutes: int = 60):
        since = Store.iso_since(since_minutes)
        return store.metric_history(device_id, key, since)

    @app.get("/api/devices/{device_id}/events")
    async def api_events(device_id: int, limit: int = 200):
        return store.recent_events(device_id, limit=limit)

    @app.get("/api/devices/{device_id}/syslog")
    async def api_syslog(device_id: int, limit: int = 500):
        return store.recent_syslog(device_id, limit=limit)

    @app.get("/api/devices/{device_id}/macflaps")
    async def api_macflaps(device_id: int, limit: int = 200):
        return store.recent_macflaps(device_id, limit=limit)

    return app


def _pick(latest: dict, keys: tuple[str, ...]):
    for k in keys:
        if k in latest:
            return latest[k]
    return None
