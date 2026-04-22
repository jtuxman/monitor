#!/usr/bin/env bash
# Instalación para producción en Linux + Apache2 (reverse proxy).
#
# Qué hace:
# - Ejecuta el instalador base systemd (usuario monitor, venv, unit).
# - Fuerza que la app web escuche en 127.0.0.1:8080 (solo local).
# - Genera una plantilla de VirtualHost para proxy hacia el backend.
# - Copia artefactos útiles (manuales/plantillas) al document root para consulta.
#
# Uso (como root):
#   sudo bash scripts/install_production_apache.sh --server-name monitor.ejemplo.com --docroot /var/www/html
#
set -euo pipefail

SERVER_NAME=""
DOCROOT="/var/www/html"
SERVER_ADMIN="webmaster@localhost"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --server-name)
      SERVER_NAME="${2:-}"; shift 2;;
    --docroot)
      DOCROOT="${2:-}"; shift 2;;
    --email)
      SERVER_ADMIN="${2:-}"; shift 2;;
    -*)
      echo "Opción desconocida: $1" >&2; exit 2;;
    *)
      shift 1;;
  esac
done

if [[ $EUID -ne 0 ]]; then
  echo "Ejecuta como root: sudo bash $0 ..." >&2
  exit 1
fi

if [[ -z "${SERVER_NAME}" ]]; then
  echo "Falta --server-name (FQDN del sitio en Apache)" >&2
  exit 2
fi

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
OUT_DIR="${DOCROOT%/}/monitor"

echo "[1/5] Instalación base systemd"
bash "${REPO_DIR}/scripts/install_systemd.sh"

echo "[2/5] Override systemd: web solo local (127.0.0.1:8080)"
mkdir -p /etc/systemd/system/monitor.service.d
cat > /etc/systemd/system/monitor.service.d/override.conf <<EOF
[Service]
Environment=MONITOR_WEB_HOST=127.0.0.1
Environment=MONITOR_WEB_PORT=8080
EOF
systemctl daemon-reload
systemctl restart monitor.service

echo "[3/5] Copiando artefactos al document root (${OUT_DIR})"
mkdir -p "${OUT_DIR}"
cp -f "${REPO_DIR}/README.md" "${OUT_DIR}/" || true
cp -f "${REPO_DIR}/ESPECIFICACIONES.md" "${OUT_DIR}/" || true
cp -f "${REPO_DIR}/MANUAL_INSTALACION.md" "${OUT_DIR}/" || true
cp -f "${REPO_DIR}/MANUAL_USO.md" "${OUT_DIR}/" || true
mkdir -p "${OUT_DIR}/configs"
cp -f "${REPO_DIR}/configs/apache/monitor.conf.template" "${OUT_DIR}/configs/" || true
cp -f "${REPO_DIR}/configs/nginx/monitor.location.conf.template" "${OUT_DIR}/configs/" || true

echo "[4/5] Generando VirtualHost de referencia (para copiar a /etc/apache2/...)"
cat > "${OUT_DIR}/apache-vhost.conf" <<EOF
<VirtualHost *:80>
    ServerName ${SERVER_NAME}
    ServerAdmin ${SERVER_ADMIN}

    ProxyPreserveHost On
    RequestHeader set X-Forwarded-Proto "http"

    ProxyPass        / http://127.0.0.1:8080/
    ProxyPassReverse / http://127.0.0.1:8080/

    ErrorLog \${APACHE_LOG_DIR}/monitor_error.log
    CustomLog \${APACHE_LOG_DIR}/monitor_access.log combined
</VirtualHost>
EOF

cat > "${OUT_DIR}/index.html" <<EOF
<!doctype html>
<html lang="es">
  <head>
    <meta charset="utf-8"/>
    <meta name="viewport" content="width=device-width,initial-scale=1"/>
    <title>Monitor SNMP Web - Artefactos</title>
    <style>
      body{font-family:system-ui,-apple-system,Segoe UI,Roboto,Ubuntu,Cantarell,Noto Sans,Arial,sans-serif;max-width:900px;margin:40px auto;padding:0 16px;line-height:1.4}
      code{background:#f3f4f6;padding:2px 6px;border-radius:6px}
      a{color:#0b5fff}
      .box{background:#f9fafb;border:1px solid #e5e7eb;border-radius:12px;padding:16px}
    </style>
  </head>
  <body>
    <h2>Monitor SNMP Web</h2>
    <div class="box">
      <p>Este directorio contiene artefactos copiados por <code>install_production_apache.sh</code>.</p>
      <ul>
        <li><a href="README.md">README.md</a></li>
        <li><a href="MANUAL_INSTALACION.md">MANUAL_INSTALACION.md</a></li>
        <li><a href="MANUAL_USO.md">MANUAL_USO.md</a></li>
        <li><a href="ESPECIFICACIONES.md">ESPECIFICACIONES.md</a></li>
        <li><a href="apache-vhost.conf">apache-vhost.conf</a> (VirtualHost de referencia)</li>
      </ul>
      <p>El dashboard del monitor lo sirve el backend (uvicorn) y se publica con Apache mediante reverse proxy.</p>
    </div>
  </body>
</html>
EOF

echo "[5/5] Listo"
cat <<EOF

Backend:
  systemctl status monitor.service
  journalctl -u monitor.service -f

Artefactos en document root:
  ${OUT_DIR}/

EOF

