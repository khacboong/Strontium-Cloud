#!/bin/sh
# Starts Strontium Cloud. The first time, it asks which Python to use and installs what it needs.
#   ./start.sh                   the server on this computer, with its desktop app
#   ./start.sh server            only the server, for a computer without a screen
#   ./start.sh client            only the desktop app, for a server on another computer
#   ./start.sh build             make the client app that you can give to other people
#   ./start.sh --choose-python   ask again which Python to use
cd "$(dirname "$0")" || exit 1

# The active or first Python may be too old, as on a Mac, so look for others too.
for python in python3 .venv/bin/python python3.14 python3.13 python3.12 python3.11 python3.10 \
  /opt/homebrew/bin/python3 /usr/local/bin/python3 /Library/Frameworks/Python.framework/Versions/Current/bin/python3; do
  if [ -z "$VIRTUAL_ENV" ] && [ "$python" = python3 ] && [ -x .venv/bin/python ]; then python=.venv/bin/python; fi
  if "$python" -c 'import sys; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1; then
    exec "$python" start.py "$@"
  fi
done
mkdir -p logs
echo "Install Python 3.10 or newer first: https://www.python.org/downloads/" | tee -a logs/strontium.log
exit 1
