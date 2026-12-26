#!/bin/sh
# Installs Strontium Cloud next to this file the first time, then starts it.
#   ./start.sh            the desktop app
#   ./start.sh server     only the server, for a computer without a screen
set -e
cd "$(dirname "$0")"
mode=app
if [ "$1" = server ]; then mode=server; shift; fi

python=.venv/bin/python
if [ ! -x "$python" ]; then
  echo "Installing Strontium Cloud. This happens once and takes a few minutes."
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || { echo "Install Python 3.10 or newer first: https://www.python.org/downloads/"; exit 1; }
  python3 -m venv .venv || { rm -rf .venv; echo "On Debian and Ubuntu, run this first: sudo apt install python3-venv"; exit 1; }
fi
# Install again after an update, and add the desktop part when it's first needed.
stamp=.venv/installed-$mode
if [ ! -f "$stamp" ] || [ pyproject.toml -nt "$stamp" ]; then
  if [ $mode = app ]; then "$python" -m pip install --quiet -e '.[desktop]'; else "$python" -m pip install --quiet -e .; fi
  touch "$stamp"
fi

if [ $mode = app ]; then exec "$python" -m strontium "$@"; else exec "$python" -m strontium.server "$@"; fi
