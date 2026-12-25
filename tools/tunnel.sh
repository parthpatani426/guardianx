#!/usr/bin/env bash
# Put the local GuardianX server on the internet with a free HTTPS address.
#
#   ./tools/tunnel.sh            # tunnels http://127.0.0.1:8000
#   ./tools/tunnel.sh 8010       # another local port
#
# Keep this terminal open while phones use the site: the address stops working
# when you press Ctrl+C, and you get a new address on the next start. A phone
# needs this HTTPS address for camera, microphone and screen capture.
set -euo pipefail
cd "$(dirname "$0")/.."
PORT="${1:-8000}"

if command -v cloudflared >/dev/null 2>&1; then
  BIN="cloudflared"
elif [ -x tools/cloudflared.exe ]; then
  BIN="tools/cloudflared.exe"
elif [ -x tools/cloudflared ]; then
  BIN="tools/cloudflared"
else
  mkdir -p tools
  case "$(uname -s)" in
    MINGW* | MSYS* | CYGWIN*)
      BIN="tools/cloudflared.exe"
      ASSET="cloudflared-windows-amd64.exe"
      ;;
    *)
      BIN="tools/cloudflared"
      ASSET="cloudflared-linux-amd64"
      ;;
  esac
  echo "Downloading cloudflared to $BIN ..."
  curl -L --fail -o "$BIN" "https://github.com/cloudflare/cloudflared/releases/latest/download/$ASSET"
  chmod +x "$BIN"
fi

if ! curl -s -o /dev/null --max-time 3 "http://127.0.0.1:$PORT/health"; then
  echo "Nothing answers on http://127.0.0.1:$PORT."
  echo "Start the server first:"
  echo "  cd backend && ../.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port $PORT"
  exit 1
fi

echo "Tunnel target: http://127.0.0.1:$PORT"
echo "The public HTTPS address appears below (https://<name>.trycloudflare.com)."
echo "Open it on the phone; the pairing link and QR code use it automatically."
echo
exec "$BIN" tunnel --url "http://127.0.0.1:$PORT" --no-autoupdate
