#!/bin/sh
# Formics command line on Linux and macOS: ./formics.sh doctor | init | new NAME | projects | monitor | version
HERE="$(cd "$(dirname "$0")" && pwd)"
if [ ! -x "$HERE/.venv/bin/python" ]; then echo "Formics is not set up yet. Run ../start-formics.sh first."; exit 1; fi
exec "$HERE/.venv/bin/python" -I -B "$HERE/formics.py" "$@"
