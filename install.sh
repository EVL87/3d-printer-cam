#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVER_DIR="${REPO_DIR}/server"
DATA_DIR="${SERVER_DIR}/data"
CERTS_DIR="${DATA_DIR}/certs"
CERT_FILE="${CERTS_DIR}/cert.pem"
KEY_FILE="${CERTS_DIR}/key.pem"
AUTH_FILE="${DATA_DIR}/auth.json"
SERVICE_SRC="${SERVER_DIR}/printer-cam.service.example"
SERVICE_DST="/etc/systemd/system/printer-cam.service"
PORT="${PRINTER_CAM_PORT:-8090}"

echo "=== Instalación local de 3D Printer Cam ==="

if command -v apt-get >/dev/null 2>&1; then
  echo "[1/4] Instalando dependencias del sistema (apt)..."
  sudo apt-get update -qq
  sudo apt-get install -y python3 python3-flask python3-requests ffmpeg openssl
else
  echo "[1/4] apt-get no está disponible en este sistema."
  echo "      Instala manualmente Python 3, ffmpeg, openssl y ejecuta:"
  echo "        pip install -r ${SERVER_DIR}/requirements.txt"
fi

mkdir -p "${CERTS_DIR}" "${DATA_DIR}/snapshots" "${DATA_DIR}/timelapses" "${DATA_DIR}/tmp"

LAN_IP="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
if [[ -z "${LAN_IP}" ]]; then
  LAN_IP="127.0.0.1"
fi

if [[ ! -f "${CERT_FILE}" || ! -f "${KEY_FILE}" ]]; then
  echo "[2/4] Generando certificado HTTPS autofirmado para red local (${LAN_IP})..."
  openssl req -x509 -newkey rsa:2048 -nodes \
    -keyout "${KEY_FILE}" \
    -out "${CERT_FILE}" \
    -days 825 \
    -subj "/CN=3d-printer-cam.local" \
    -addext "subjectAltName=IP:${LAN_IP},IP:127.0.0.1,DNS:localhost"
  chmod 600 "${KEY_FILE}"
  chmod 644 "${CERT_FILE}"
else
  echo "[2/4] Certificado HTTPS existente detectado, se conserva."
fi

HAS_CREDS=0
if [[ -f "${AUTH_FILE}" ]]; then
  if python3 -c "import json,sys; d=json.load(open('${AUTH_FILE}')); sys.exit(0 if d.get('username') and d.get('password_hash') else 1)" 2>/dev/null; then
    HAS_CREDS=1
  fi
fi

if [[ "${HAS_CREDS}" -eq 0 ]]; then
  echo "[3/4] Configurando usuario y contraseña del portal web..."
  python3 "${SERVER_DIR}/app.py" --set-credentials
else
  echo "[3/4] Credenciales existentes detectadas en ${AUTH_FILE}."
fi

if command -v systemctl >/dev/null 2>&1 && [[ -f "${SERVICE_SRC}" ]]; then
  echo "[4/4] Servicio systemd"
  read -r -p "¿Instalar e iniciar printer-cam como servicio systemd? [s/N]: " REPLY
  if [[ "${REPLY}" =~ ^[sSyY]$ ]]; then
    CURRENT_USER="$(id -un)"
    TMP_UNIT="$(mktemp)"
    sed -e "s|__USER__|${CURRENT_USER}|g" \
        -e "s|__SERVER_DIR__|${SERVER_DIR}|g" \
        "${SERVICE_SRC}" > "${TMP_UNIT}"
    sudo mv "${TMP_UNIT}" "${SERVICE_DST}"
    sudo chmod 644 "${SERVICE_DST}"
    sudo systemctl daemon-reload
    sudo systemctl enable --now printer-cam.service
    echo "      Servicio printer-cam habilitado e iniciado."
  else
    echo "      Omitido. Puedes ejecutar el servidor manualmente con:"
    echo "        python3 ${SERVER_DIR}/app.py"
  fi
else
  echo "[4/4] systemctl no disponible; inicia el servidor manualmente con:"
  echo "        python3 ${SERVER_DIR}/app.py"
fi

echo
echo "=== Listo ==="
echo "Accede desde tu red local en: https://${LAN_IP}:${PORT}"
echo "Nota: como el certificado es autofirmado para uso en LAN, el navegador mostrará"
echo "un aviso la primera vez; acéptalo para continuar."
