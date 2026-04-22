#!/usr/bin/env bash
# Instalación para producción con Nginx ya instalado (reverse proxy).
#
# Objetivo:
# - Dejar el backend (monitor.service) escuchando SOLO en 127.0.0.1:8080.
# - Generar un snippet de Nginx para proxy_pass hacia el backend.
# - Copiar “salidas” útiles (manuales/plantillas) al document root para consulta.
#
# Uso (como root):
#   sudo bash scripts/install_production_nginx.sh --server-name galileo.ibt.unam.mx --docroot /var/www/html
#
# Notas:
# - No modifica automáticamente tu /etc/nginx/* porque cada sitio varía (certbot, multi-server blocks, etc.).
#   En su lugar, deja un archivo listo para pegar:
#     <docroot>/monitor/nginx-location.conf
#
set -euo pipefail

SERVER_NAME=""
DOCROOT="/var/www/html"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --server-name)
      SERVER_NAME="${2:-}"; shift 2;;
    --docroot)
      DOCROOT="${2:-}"; shift 2;;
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
  echo "Falta --server-name (FQDN del sitio en Nginx)" >&2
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
cp -f "${REPO_DIR}/configs/nginx/monitor.location.conf.template" "${OUT_DIR}/configs/" || true
cp -f "${REPO_DIR}/configs/apache/monitor.conf.template" "${OUT_DIR}/configs/" || true

echo "[4/5] Generando snippet Nginx (para pegar en tu server { })"
cat > "${OUT_DIR}/nginx-location.conf" <<EOF
# Nginx snippet para publicar Monitor SNMP Web
# ServerName: ${SERVER_NAME}
#
# Pega este bloque dentro del 'server { ... }' correcto (80/443) en tu Nginx.
# Recomendación: proxy en / (raíz) para evitar problemas de rutas relativas.
#
location / {
    proxy_pass http://127.0.0.1:8080;
    proxy_http_version 1.1;
    proxy_set_header Host \$host;
    proxy_set_header X-Real-IP \$remote_addr;
    proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto \$scheme;
    proxy_redirect off;
}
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
      <p>Este directorio contiene artefactos copiados por <code>install_production_nginx.sh</code>.</p>
      <ul>
        <li><a href="README.md">README.md</a></li>
        <li><a href="MANUAL_INSTALACION.md">MANUAL_INSTALACION.md</a></li>
        <li><a href="MANUAL_USO.md">MANUAL_USO.md</a></li>
        <li><a href="ESPECIFICACIONES.md">ESPECIFICACIONES.md</a></li>
        <li><a href="nginx-location.conf">nginx-location.conf</a> (snippet para tu <code>server { }</code>)</li>
      </ul>
      <p>El dashboard del monitor lo sirve el backend (uvicorn) y se publica con Nginx mediante reverse proxy.</p>
    </div>
  </body>
</html>
EOF

echo "[5/5] Listo"
cat <<EOF

Backend:
  systemctl status monitor.service
  journalctl -u monitor.service -f

Snippet Nginx:
  ${OUT_DIR}/nginx-location.conf

Artefactos en document root:
  ${OUT_DIR}/

EOF

