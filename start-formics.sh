#!/bin/sh
# Formics first run and launcher for Linux (and macOS). Same steps as Start Formics.cmd on Windows.
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$HERE/Formics"
echo "Formics"
if [ ! -x .venv/bin/python ]; then
  echo "First run: setting up Formics in this folder. This takes a few minutes."
  PY=""
  if [ -z "$FORMICS_PRIVATE_PYTHON" ]; then
    for c in python3.12 python3.13 python3.14 python3; do
      if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(not (3,12)<=sys.version_info[:2]<=(3,14))' 2>/dev/null; then
        PY="$(command -v "$c")"; break
      fi
    done
  fi
  if [ -z "$PY" ]; then
    # No usable Python: fetch a private Python 3.12 into this folder with uv (downloaded privately if needed).
    UV="$(command -v uv || true)"
    if [ -z "$UV" ]; then
      UV="$PWD/.uv/uv"
      if [ ! -x "$UV" ]; then
        echo "No Python found. Downloading the uv tool from astral.sh into Formics/.uv (PATH is not changed)..."
        curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR="$PWD/.uv" UV_NO_MODIFY_PATH=1 sh
      fi
    fi
    echo "Fetching a private Python 3.12 into Formics/.python..."
    export UV_PYTHON_INSTALL_DIR="$PWD/.python"
    "$UV" python install 3.12
    PY="$("$UV" python find 3.12)"
  fi
  echo "Using $PY"
  "$PY" setup_hads.py
fi
if [ -n "$FORMICS_NO_MONITOR" ]; then
  .venv/bin/python -I -B formics.py start --no-monitor
elif [ -n "$DISPLAY$WAYLAND_DISPLAY" ] || [ "$(uname)" = "Darwin" ]; then
  .venv/bin/python -I -B formics.py start
else
  .venv/bin/python -I -B formics.py start --no-monitor
fi
echo
echo "Formics is ready. Open the project folder shown above in Claude Code or Codex and say what you want to build."
