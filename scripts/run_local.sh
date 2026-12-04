#!/usr/bin/env bash
# Ciclo local completo: migracao + mock + uma coleta.
# Uso: ./scripts/run_local.sh
# Variaveis: DB, DATASET, HOST, PORT, CONFIG, PYTHON_BIN
set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

DB="${DB:-data/extrator.db}"
DATASET="${DATASET:-v1}"
HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8765}"
CONFIG="${CONFIG:-config/settings.toml}"

if [[ -x "$ROOT_DIR/.venv/bin/python" ]]; then
    PYTHON_BIN="${PYTHON_BIN:-$ROOT_DIR/.venv/bin/python}"
else
    PYTHON_BIN="${PYTHON_BIN:-python3}"
fi

if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
    echo "erro: interpretador Python nao encontrado: $PYTHON_BIN" >&2
    exit 5
fi

# Modo fallback da VM sem python3-venv: dependencias em .venv/site-packages.
export PYTHONPATH="$ROOT_DIR/src${PYTHONPATH:+:$PYTHONPATH}"
if [[ -d "$ROOT_DIR/.venv/site-packages" ]]; then
    export PYTHONPATH="$ROOT_DIR/.venv/site-packages:$PYTHONPATH"
fi

MOCK_PID=""
cleanup() {
    if [[ -n "$MOCK_PID" ]] && kill -0 "$MOCK_PID" 2>/dev/null; then
        kill "$MOCK_PID" 2>/dev/null || true
        wait "$MOCK_PID" 2>/dev/null || true
    fi
}
trap cleanup EXIT INT TERM

echo "[1/3] aplicando esquema em $DB" >&2
"$PYTHON_BIN" -m extrator init-db --db "$DB"

echo "[2/3] subindo mock em http://$HOST:$PORT (dataset=$DATASET)" >&2
"$PYTHON_BIN" -m extrator mock \
    --host "$HOST" --port "$PORT" --dataset "$DATASET" &
MOCK_PID=$!

"$PYTHON_BIN" - "$HOST" "$PORT" <<'PY'
import sys
import time
import urllib.error
import urllib.request

host, port = sys.argv[1], sys.argv[2]
url = f"http://{host}:{port}/healthz"
for _ in range(50):
    try:
        with urllib.request.urlopen(url, timeout=1) as response:
            if response.status == 200:
                raise SystemExit(0)
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        time.sleep(0.1)
print(f"erro: mock nao respondeu em {url}", file=sys.stderr)
raise SystemExit(1)
PY

if ! kill -0 "$MOCK_PID" 2>/dev/null; then
    echo "erro: processo do mock encerrou antes da coleta" >&2
    exit 5
fi

echo "[3/3] executando coleta (source=mock-portal)" >&2
"$PYTHON_BIN" -m extrator run \
    --source mock-portal --db "$DB" --config "$CONFIG"
