#!/usr/bin/env bash
# Sai V2 AMD — one-shot setup script
set -euo pipefail

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

log()  { echo -e "${GREEN}[sai]${NC} $*"; }
warn() { echo -e "${YELLOW}[sai]${NC} $*"; }
err()  { echo -e "${RED}[sai]${NC} $*" >&2; exit 1; }

# ---------------------------------------------------------------------------
# Python version check
# ---------------------------------------------------------------------------
if ! python3 --version 2>/dev/null | grep -qE '3\.(11|12|13)'; then
  warn "Python 3.11+ recommended. Found: $(python3 --version 2>/dev/null || echo 'not found')"
  warn "Continuing anyway — install Python 3.11 if you hit issues."
fi

PYTHON=${PYTHON:-python3}

# ---------------------------------------------------------------------------
# Server
# ---------------------------------------------------------------------------
log "Setting up server..."
cd server

if [ ! -d venv ]; then
  $PYTHON -m venv venv
  log "Server venv created"
fi

venv/bin/pip install --quiet --upgrade pip
venv/bin/pip install --quiet -r requirements.txt
log "Server dependencies installed"

# Install Playwright browsers
venv/bin/playwright install chromium
log "Playwright chromium installed"

if [ ! -f .env ]; then
  cp .env.example .env
  warn "server/.env created from example — fill in your AMD endpoint details"
fi

cd ..

# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------
log "Setting up client..."
cd client

if [ ! -d venv ]; then
  $PYTHON -m venv venv
  log "Client venv created"
fi

venv/bin/pip install --quiet --upgrade pip
venv/bin/pip install --quiet -r requirements.txt
log "Client dependencies installed"

if [ ! -f .env ]; then
  cp .env.example .env
  log "client/.env created"
fi

cd ..

# ---------------------------------------------------------------------------
# macOS permissions reminder
# ---------------------------------------------------------------------------
if [[ "$(uname)" == "Darwin" ]]; then
  echo ""
  warn "macOS permissions required (grant to your terminal app):"
  warn "  System Settings → Privacy & Security:"
  warn "    → Accessibility    (for PyAutoGUI clicks/keyboard)"
  warn "    → Screen Recording (for screencapture)"
  echo ""
  warn "If not prompted: run in Terminal to reset:"
  warn "  tccutil reset Accessibility"
  warn "  tccutil reset ScreenCapture"
  warn "  ... then relaunch your terminal"
fi

# ---------------------------------------------------------------------------
# Done
# ---------------------------------------------------------------------------
echo ""
log "Setup complete! To run Sai V2:"
echo ""
echo "  Terminal 1 — server:"
echo "    cd server && venv/bin/uvicorn main:app --host 0.0.0.0 --port 8080"
echo ""
echo "  Terminal 2 — client:"
echo "    cd client && venv/bin/python client.py"
echo ""
echo "  Browser:"
echo "    open ui/index.html"
echo ""
warn "Edit server/.env and set QWEN_BASE_URL to your AMD Developer Cloud endpoint."
