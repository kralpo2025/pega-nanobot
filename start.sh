#!/bin/sh
# Pega (Nanobot version) — VibeNest entrypoint.
# 1. Sync any staged model/provider changes (pending_config.json) and the
#    first API from env vars into config.json.
# 2. Watch pending_config.json and restart the gateway when a change lands.
# 3. Keep the gateway running in a restart loop.
set -eu
cd "$NANOBOT_HOME" || cd /home/nanobot/.nanobot

WS="$NANOBOT_HOME/workspace"
python3 "$WS/tools/pega_ctl.py" sync-config || true
python3 "$WS/tools/pega_ctl.py" bootstrap-env || true

# Pending-change watcher: pega_ctl stages model/wizard changes into
# pending_config.json; when it appears, apply it and restart the gateway.
(
  while true; do
    if [ -f "$WS/pending_config.json" ]; then
      python3 "$WS/tools/pega_ctl.py" apply-pending || true
      pkill -f 'nanobot gateway' || true
    fi
    sleep 5
  done
) &

# Gateway restart loop.
while true; do
  nanobot gateway --config "$NANOBOT_HOME/config.json" --workspace "$WS" --port 18790 || true
  sleep 3
done
