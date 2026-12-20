#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOST="${HOST:-127.0.0.1}"

# 1. Build Rattle binary + bench/measure if missing
if [[ ! -x "$ROOT_DIR/build/rattle-winamp-o3-stripped" || ! -x "$ROOT_DIR/bench/measure" ]]; then
  echo "[run.sh] Building Rattle kernel..."
  "$ROOT_DIR/scripts/build.sh"
fi

# 2. Generate deterministic demo tracks if missing
if [[ ! -f "$ROOT_DIR/demo/tracks/01_neon_drive.wav" || ! -f "$ROOT_DIR/demo/tracks/02_sub_pulse.wav" || ! -f "$ROOT_DIR/demo/tracks/03_velvet_rhodes.wav" ]]; then
  echo "[run.sh] Generating 3 synthesized demo WAV tracks..."
  python3 "$ROOT_DIR/demo/generate_tracks.py"
fi

# 3. Pick PORT from env or find a free local port starting at 8765
if [[ -z "${PORT:-}" ]]; then
  PORT="$(python3 -c '
import socket
for p in range(8765, 8865):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", p))
            print(p)
            break
        except OSError:
            continue
else:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        print(s.getsockname()[1])
')"
fi

exec python3 "$ROOT_DIR/demo/server.py" --host "$HOST" --port "$PORT"
