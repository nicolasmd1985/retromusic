#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

VENV_DIR="$SCRIPT_DIR/.venv"
HOST="${SPOTDL_STUDIO_HOST:-127.0.0.1}"
PORT="${SPOTDL_STUDIO_PORT:-8000}"

# Ensure user local binaries (pipx / spotdl) are visible in PATH
export PATH="$HOME/.local/bin:$PATH"

if ! command -v python3 >/dev/null 2>&1; then
    echo "Error: python3 no está instalado en el sistema." >&2
    exit 1
fi

if [ ! -d "$VENV_DIR" ]; then
    echo "[SpotDL Studio] Creando entorno virtual en $VENV_DIR..."
    python3 -m venv "$VENV_DIR"
fi

echo "[SpotDL Studio] Instalando/verificando dependencias de Python..."
"$VENV_DIR/bin/python" -m pip install --upgrade pip --quiet
"$VENV_DIR/bin/pip" install -r "$SCRIPT_DIR/requirements.txt" --quiet

echo "[SpotDL Studio] Iniciando servidor en http://${HOST}:${PORT}"
exec "$VENV_DIR/bin/uvicorn" app.main:app --host "$HOST" --port "$PORT"
