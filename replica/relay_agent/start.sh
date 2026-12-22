#!/bin/sh
set -eu
cd "$(dirname "$0")"
if [ -f ./tvk-relay ]; then
  chmod u+x ./tvk-relay
  exec ./tvk-relay --config config.json
fi
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
fi
if [ ! -f .venv/relay-ready-v3 ]; then
  .venv/bin/python -m pip install -r requirements.txt
  touch .venv/relay-ready-v3
fi
exec .venv/bin/python agent.py --config config.json
