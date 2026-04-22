# Manual de instalación (conciso) — Monitor SNMP Web

## Requisitos

- Linux con `systemd`.
- Python 3.10+ y `python3-venv`.
- Puertos libres en el host: **UDP/162** (SNMP traps) y **UDP/514** (syslog).
- Conectividad desde el host hacia los switches (SNMP/ICMP/SSH y opcional HTTP).

## Instalación (modo prueba / consola)

```bash
cd /ruta/al/proyecto/monitor
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -U pip
python -m pip install -r requirements.txt
python -m app.main
```

- Web: `http://localhost:8080/`

## Instalación como servicio (systemd) (recomendado)

```bash
cd /ruta/al/proyecto/monitor
sudo bash scripts/install_systemd.sh
sudo systemctl start monitor.service
sudo systemctl status monitor.service
```

Logs:

```bash
sudo journalctl -u monitor.service -f
```

## Configuración mínima del proyecto (antes de arrancar)

- **Dispositivos**: crea archivos YAML en `configs/devices/` (ver `*.example.yml`).
- **Alertas SMTP (opcional)**: edita `configs/alerts.yml` y pon `smtp.enabled: true` cuando tengas credenciales reales.

## Producción con Nginx (ya instalado) (reverse proxy)

Este modo **no toca tu** `/etc/nginx/...` automáticamente: genera un snippet para que lo pegues en tu `server {}` (como el ejemplo que compartiste) y copia artefactos al document root.

```bash
cd /ruta/al/proyecto/monitor
sudo bash scripts/install_production_nginx.sh --server-name tu.dominio.mx --docroot /var/www/html
```

Te deja:

- Snippet listo: `/var/www/html/monitor/nginx-location.conf`
- Artefactos: `/var/www/html/monitor/` (manuales, plantillas, etc.)

Luego:

- Pega el contenido de `nginx-location.conf` dentro del `server { ... }` correcto (80/443).
- Recarga Nginx: `sudo systemctl reload nginx`

## Producción con Apache2 (ya instalado) (reverse proxy)

Igual que Nginx: genera un VirtualHost de referencia y copia artefactos al document root.

```bash
cd /ruta/al/proyecto/monitor
sudo bash scripts/install_production_apache.sh --server-name tu.dominio.mx --docroot /var/www/html --email admin@tu.dominio.mx
```

Te deja:

- VirtualHost: `/var/www/html/monitor/apache-vhost.conf`
- Artefactos: `/var/www/html/monitor/`

Luego:

- Asegura módulos proxy: `a2enmod proxy proxy_http headers`
- Copia `apache-vhost.conf` a `/etc/apache2/sites-available/monitor.conf`, habilita el sitio y recarga Apache.

