#!/usr/bin/env bash
# Run in the foreground from a terminal (for development). In production use
# the systemd service instead: sudo deploy/install-service.sh
cd "$(dirname "$0")"
exec ./.venv/bin/wled-director "$@"
