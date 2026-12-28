#!/bin/bash
# Double-click to start Legato. The first start installs what it needs into .venv here.
cd "$(dirname "$0")" || exit 1

stop() { echo; echo "$1"; read -r -p "Press Return to close."; exit 1; }

if [ ! -x .venv/bin/python ]; then
  for candidate in "$HOME/sheetsage/bin/python" python3.13 python3.12 python3.11 python3.10 python3; do
    if "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then python="$candidate"; break; fi
  done
  [ -n "$python" ] || stop "Legato needs Python 3.10 or newer."
  "$python" -m venv .venv || stop "Python could not set up Legato's folder."
fi
if [ legato/app/requirements.txt -nt .venv/installed ]; then
  echo "Installing what Legato needs. This happens only once."
  .venv/bin/python -m pip install --quiet --disable-pip-version-check -r legato/app/requirements.txt || stop "The installation failed. The lines above say why."
  touch .venv/installed
fi
exec .venv/bin/python -m legato.app "$@"
