#!/usr/bin/env bash
# Instalacja i uruchomienie Second Brain jednym poleceniem (Linux / macOS).
#
#   ./start.sh              – instaluje (jeśli trzeba) i startuje na porcie 8765
#   PORT=9000 ./start.sh    – inny port
#   ./start.sh --test       – tylko uruchomienie testów
#
# Skrypt jest idempotentny: przy kolejnych uruchomieniach pomija instalację.

set -euo pipefail

cd "$(dirname "$0")"
PROJECT_DIR="$(pwd)"
ROOT_DIR="$(cd .. && pwd)"
VENV="$ROOT_DIR/.venv"
PORT="${PORT:-8765}"
STAMP="$VENV/.second-brain-deps"

info()  { printf '\033[1;34m›\033[0m %s\n' "$1"; }
ok()    { printf '\033[1;32m✓\033[0m %s\n' "$1"; }
fail()  { printf '\033[1;31m✗\033[0m %s\n' "$1" >&2; exit 1; }

# --------------------------------------------------------------- 1. Python
PYTHON=""
for candidate in python3.12 python3.11 python3.10 python3; do
    if command -v "$candidate" > /dev/null 2>&1; then
        if "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
            PYTHON="$candidate"
            break
        fi
    fi
done
[ -n "$PYTHON" ] || fail "Potrzebny Python 3.10+. Zainstaluj go i uruchom skrypt ponownie."
ok "Python: $($PYTHON --version)"

# ------------------------------------------------------ 2. venv + zależności
if [ ! -d "$VENV" ]; then
    info "Tworzę środowisko wirtualne w $VENV"
    "$PYTHON" -m venv "$VENV" || fail "Nie udało się utworzyć venv (na Debianie/Ubuntu: sudo apt install python3-venv)"
fi

# instalujemy tylko, gdy requirements.txt jest nowszy niż znacznik
if [ ! -f "$STAMP" ] || [ "$PROJECT_DIR/requirements.txt" -nt "$STAMP" ]; then
    info "Instaluję zależności…"
    "$VENV/bin/pip" install --quiet --upgrade pip
    "$VENV/bin/pip" install --quiet -r "$PROJECT_DIR/requirements.txt" || fail "Instalacja zależności nie powiodła się"
    touch "$STAMP"
    ok "Zależności zainstalowane"
else
    ok "Zależności aktualne"
fi

# ------------------------------------------------------------------ 3. testy
if [ "${1:-}" = "--test" ]; then
    info "Uruchamiam testy…"
    exec "$VENV/bin/python" -m pytest "$PROJECT_DIR/tests" -q
fi

# --------------------------------------------------------------- 4. wolny port
if command -v lsof > /dev/null 2>&1 && lsof -i ":$PORT" -sTCP:LISTEN > /dev/null 2>&1; then
    fail "Port $PORT jest zajęty. Uruchom: PORT=8766 ./start.sh"
fi

# ------------------------------------------------------------- 5. uruchomienie
URL="http://127.0.0.1:$PORT"
info "Startuję Second Brain na $URL  (Ctrl+C kończy)"

# przeglądarkę otwieramy dopiero, gdy backend odpowie
(
    for _ in $(seq 1 40); do
        if curl -sf "$URL/api/health" > /dev/null 2>&1; then
            if command -v xdg-open > /dev/null 2>&1; then xdg-open "$URL" > /dev/null 2>&1
            elif command -v open > /dev/null 2>&1; then open "$URL" > /dev/null 2>&1
            fi
            ok "Gotowe — otwórz $URL"
            break
        fi
        sleep 0.5
    done
) &

cd "$PROJECT_DIR"
SECOND_BRAIN_PORT="$PORT" exec "$VENV/bin/python" -m backend.app
