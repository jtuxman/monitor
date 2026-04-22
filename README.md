# Monitor SNMP Web para Cisco 9300

Servicio en Python que corre en segundo plano (systemd) y monitorea
dispositivos de red (principalmente Cisco Catalyst 9300) mediante:

- SNMPv2c (CPU, memoria, temperatura, interfaces, …)
- Checks de red (ICMP ping, HTTP, SSH/TCP)
- Recepción de SNMP Traps (UDP/162)
- Recepción de Syslog (UDP/514) con motor de reglas (MAC flap,
  link up/down, seguridad, …)
- Alertas por correo con agrupación en un único email

Expone un **dashboard web** con una tarjeta por dispositivo y una vista
de detalle con historial, eventos, syslog y MAC flaps.

Ver [ESPECIFICACIONES.md](ESPECIFICACIONES.md) para el detalle completo.

---

## 1. Requisitos

- Linux con `systemd`.
- Python 3.10+.
- Conectividad SNMP/ICMP/HTTP/SSH a los dispositivos.
- Puertos **162/udp** (traps) y **514/udp** (syslog) libres en el host.

## 2. Instalación

```bash
cd /home/jmanuel/Documents/monitor
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Manuales concisos:

- `MANUAL_INSTALACION.md`
- `MANUAL_USO.md`

## 3. Configuración

1. **Alertas globales** (opcional): edita `configs/alerts.yml`
   (SMTP, destinatarios, umbrales por defecto).
2. **Dispositivos**: coloca archivos YAML en `configs/devices/`.
   - Un archivo por dispositivo, o
   - Un archivo de **grupo** con varios dispositivos similares.
   Los archivos se cargan en orden alfabético; los prefijos numéricos
   (`01-core.yml`, `02-acceso.yml`, …) permiten forzar el orden.

Hay ejemplos en `configs/devices/*.example.yml`.

Se incluye un dispositivo listo para editar:

- `configs/devices/01-c9300-172.16.0.1.yml` (Cisco 9300 en `172.16.0.1`)

## 4. Arranque manual (para probar)

```bash
python -m app.main
```

- Dashboard: http://localhost:8080/
- API: http://localhost:8080/api/devices

## 5. Arranque como servicio systemd

```bash
sudo bash scripts/install_systemd.sh
sudo systemctl start monitor.service
sudo systemctl status monitor.service
journalctl -u monitor.service -f
```

El script:

- Crea un usuario de sistema `monitor` (si no existe).
- Copia la unit `scripts/monitor.service` a `/etc/systemd/system/`.
- Otorga capabilities al intérprete Python (`CAP_NET_RAW`,
  `CAP_NET_BIND_SERVICE`) para que el proceso no necesite ejecutarse
  como root.
- Habilita el servicio al arranque.

## 5.1 Publicación con reverse proxy (Nginx / Apache2)

Si ya tienes Nginx o Apache2 instalado, hay scripts que:

- fuerzan el backend a escuchar en `127.0.0.1:8080`,
- generan un snippet de proxy de referencia,
- copian artefactos al document root (`/var/www/html/monitor/`).

Scripts:

- `scripts/install_production_nginx.sh`
- `scripts/install_production_apache.sh`

## 6. Configuración del switch Cisco 9300

Mínimo recomendado (reemplaza `<community>` e `<IP_MONITOR>`):

```
snmp-server community <community> RO
snmp-server enable traps syslog
snmp-server host <IP_MONITOR> version 2c <community> syslog

logging host <IP_MONITOR>
logging trap informational
```

## 7. Operación

- Para **agregar** un dispositivo: crea su YAML en `configs/devices/`
  y reinicia el servicio (`systemctl restart monitor.service`).
- Para **quitar**: borra el YAML y reinicia.
- La base de datos se guarda en `data/monitor.db`.

## 8. Estructura del proyecto

```
app/
  main.py              entrypoint
  poller/              scheduler y polling
  checks/              ping / http / ssh
  snmp/                cliente SNMP y perfil cisco_9300
  receivers/           trap y syslog receivers + motor de reglas
  alerts/              alert manager + SMTP
  store/               SQLite schema y queries
  web/                 FastAPI + plantillas + estáticos
configs/
  alerts.yml           SMTP, destinatarios, umbrales defecto
  devices/             un YAML por dispositivo (o grupos)
scripts/
  install_systemd.sh   instalación como servicio
  monitor.service      unit file
data/                  SQLite
```
