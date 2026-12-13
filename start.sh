#!/bin/sh
set -eu
cd "$(dirname "$0")"
if [ -x .venv/bin/python ]; then
  exec .venv/bin/python -m auditor.launch "$@"
fi
exec python3 -m auditor.launch "$@"
