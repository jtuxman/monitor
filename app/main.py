"""
Entrypoint del servicio Monitor SNMP Web.

Arranca:
  - Store SQLite
  - Scheduler (polling SNMP + checks por dispositivo)
  - SyslogReceiver (UDP/514) y TrapReceiver (UDP/162)
  - AlertManager (agrupación + SMTP)
  - Servidor web FastAPI (uvicorn)

Lee:
  - configs/alerts.yml
  - configs/devices/*.yml

Uso manual:
    python -m app.main

Como servicio systemd:
    ver scripts/install_systemd.sh
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
from contextlib import asynccontextmanager

import uvicorn

from .alerts import AlertManager
from .config import (
    ALERTS_YML,
    DB_PATH,
    DEVICES_DIR,
    load_alerts_config,
    load_devices,
)
from .poller import Scheduler
from .receivers import RuleEngine, SyslogReceiver, TrapReceiver
from .store import Store
from .web import create_app


logging.basicConfig(
    level=os.environ.get("MONITOR_LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("monitor")


WEB_HOST = os.environ.get("MONITOR_WEB_HOST", "0.0.0.0")
WEB_PORT = int(os.environ.get("MONITOR_WEB_PORT", "8080"))
TRAP_PORT = int(os.environ.get("MONITOR_TRAP_PORT", "162"))
SYSLOG_PORT = int(os.environ.get("MONITOR_SYSLOG_PORT", "514"))


async def run() -> None:
    # 1) cargar configs
    alerts_cfg = load_alerts_config(ALERTS_YML)
    devices = load_devices(DEVICES_DIR)
    log.info("Cargados %d dispositivos", len(devices))

    # 2) store
    store = Store(str(DB_PATH))
    store.init_schema()
    for d in devices:
        store.upsert_device(d)

    # 3) alert manager
    alert_mgr = AlertManager(store, alerts_cfg)
    await alert_mgr.start()

    # 4) scheduler
    scheduler = Scheduler(
        store,
        alerts_cfg,
        on_state_change=alert_mgr.on_state_change,
        on_metric=alert_mgr.on_metric,
    )
    scheduler.start(devices)

    # 5) receivers (traps + syslog)
    engine = RuleEngine()
    trap_rx = TrapReceiver(
        store, engine,
        host="0.0.0.0", port=TRAP_PORT,
        on_event=alert_mgr.on_rule_event,
    )
    syslog_rx = SyslogReceiver(
        store, engine,
        host="0.0.0.0", port=SYSLOG_PORT,
        on_event=alert_mgr.on_rule_event,
    )
    await trap_rx.start()
    await syslog_rx.start()

    # 6) web
    app = create_app(store)
    config = uvicorn.Config(
        app, host=WEB_HOST, port=WEB_PORT,
        log_level="info", access_log=False, loop="asyncio",
    )
    server = uvicorn.Server(config)

    stop_event = asyncio.Event()

    def _handle_sig(*_a):
        log.info("Señal recibida, deteniendo…")
        stop_event.set()

    loop = asyncio.get_event_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _handle_sig)
        except NotImplementedError:
            pass

    log.info("Monitor SNMP Web escuchando en http://%s:%d", WEB_HOST, WEB_PORT)
    server_task = asyncio.create_task(server.serve(), name="uvicorn")

    await stop_event.wait()

    log.info("Apagando…")
    server.should_exit = True
    await server_task
    await scheduler.stop()
    await trap_rx.stop()
    await syslog_rx.stop()
    await alert_mgr.stop()
    store.close()
    log.info("Servicio detenido limpiamente")


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
