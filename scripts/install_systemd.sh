#!/usr/bin/env bash
# Instalador del servicio systemd para monitor-snmp-web.
#
# Uso (como root):
#     sudo bash scripts/install_systemd.sh
#
# - Crea usuario 'monitor' (si no existe).
# - Crea venv en <repo>/.venv, instala requirements.txt.
# - Aplica capabilities al Python del venv (CAP_NET_RAW + CAP_NET_BIND_SERVICE)
#   como respaldo por si systemd no las aplica correctamente.
# - Copia monitor.service a /etc/systemd/system/ con las rutas sustituidas.
# - Recarga systemd y habilita el servicio.
#
# Variables opcionales:
#     SERVICE_USER (default: monitor)
#     PYTHON (default: python3)

set -euo pipefail

SERVICE_USER="${SERVICE_USER:-monitor}"
PYTHON_BIN="${PYTHON:-python3}"

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
VENV_DIR="${REPO_DIR}/.venv"
VENV_PY="${VENV_DIR}/bin/python"

if [[ $EUID -ne 0 ]]; then
  echo "Ejecuta como root: sudo bash $0" >&2
  exit 1
fi

echo "[1/6] Usuario de sistema '${SERVICE_USER}'"
if ! id -u "${SERVICE_USER}" >/dev/null 2>&1; then
  useradd --system --home-dir "${REPO_DIR}" --shell /usr/sbin/nologin "${SERVICE_USER}"
  echo "  -> creado"
else
  echo "  -> ya existe"
fi

echo "[2/6] Virtualenv en ${VENV_DIR}"
if [[ ! -x "${VENV_PY}" ]]; then
  "${PYTHON_BIN}" -m venv "${VENV_DIR}"
fi
"${VENV_PY}" -m pip install --upgrade pip
"${VENV_PY}" -m pip install -r "${REPO_DIR}/requirements.txt"

echo "[3/6] Ownership de ${REPO_DIR}"
chown -R "${SERVICE_USER}:${SERVICE_USER}" "${REPO_DIR}"
chmod 750 "${REPO_DIR}"
if [[ -f "${REPO_DIR}/configs/alerts.yml" ]]; then
  chmod 600 "${REPO_DIR}/configs/alerts.yml"
  chown "${SERVICE_USER}:${SERVICE_USER}" "${REPO_DIR}/configs/alerts.yml"
fi

echo "[4/6] Capabilities sobre ${VENV_PY}"
# Resolver symlink hasta el binario real para aplicar setcap.
REAL_PY="$(readlink -f "${VENV_PY}")"
if command -v setcap >/dev/null 2>&1; then
  setcap 'cap_net_raw,cap_net_bind_service=+eip' "${REAL_PY}" || true
  echo "  -> setcap aplicado a ${REAL_PY}"
else
  echo "  !! 'setcap' no está instalado (libcap2-bin). Las capabilities"
  echo "     se aplicarán sólo vía systemd (AmbientCapabilities)."
fi

echo "[5/6] Instalando unidad systemd"
UNIT_SRC="${REPO_DIR}/scripts/monitor.service"
UNIT_DST="/etc/systemd/system/monitor.service"
sed \
  -e "s|__INSTALL_DIR__|${REPO_DIR}|g" \
  -e "s|__PYTHON__|${VENV_PY}|g" \
  "${UNIT_SRC}" > "${UNIT_DST}"
chmod 644 "${UNIT_DST}"

echo "[6/6] Recargando systemd"
systemctl daemon-reload
systemctl enable monitor.service

cat <<EOF

Instalación completada.

Para iniciar el servicio:
  sudo systemctl start monitor.service

Ver estado y logs:
  sudo systemctl status monitor.service
  sudo journalctl -u monitor.service -f

Dashboard en:
  http://<este-host>:8080/

Recuerda:
  - Editar configs/alerts.yml (SMTP, destinatarios).
  - Crear archivos YAML en configs/devices/ (ver *.example.yml).
  - En los switches Cisco 9300, configurar SNMP, traps syslog y logging host.
EOF
