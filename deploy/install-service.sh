#!/usr/bin/env bash
# Install (or update) the wled-director systemd service.
#   sudo deploy/install-service.sh            install/update and (re)start
#   sudo deploy/install-service.sh --remove   stop, disable and remove
#   --name NAME   use another unit name (default wled-director), so a second
#                 checkout can have its own service: --name wled-director-v2
#
# The service runs from this checkout, as the user who ran sudo.
set -euo pipefail

NAME=wled-director
REMOVE=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --name) NAME="$2"; shift 2 ;;
        --remove) REMOVE=1; shift ;;
        *) echo "unknown option $1" >&2; exit 2 ;;
    esac
done
UNIT_PATH=/etc/systemd/system/$NAME.service
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUN_USER="${SUDO_USER:-$(id -un)}"

if [[ $EUID -ne 0 ]]; then
    echo "Run with sudo: sudo $0 $*" >&2
    exit 1
fi

if [[ $REMOVE -eq 1 ]]; then
    systemctl disable --now "$NAME" 2>/dev/null || true
    rm -f "$UNIT_PATH"
    systemctl daemon-reload
    echo "Removed $NAME service."
    exit 0
fi

if [[ ! -x "$APP_DIR/.venv/bin/wled-director" ]]; then
    echo "Missing $APP_DIR/.venv/bin/wled-director. Set up the venv first (as $RUN_USER, not root):" >&2
    echo "  cd $APP_DIR && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
    exit 1
fi

if [[ ! -f "$APP_DIR/config/secrets.yaml" ]]; then
    echo "Missing $APP_DIR/config/secrets.yaml. Create it first:" >&2
    echo "  cp config/secrets.example.yaml config/secrets.yaml && nano config/secrets.yaml" >&2
    exit 1
fi

sed -e "s|@APP_DIR@|$APP_DIR|g" -e "s|@USER@|$RUN_USER|g" \
    "$APP_DIR/deploy/wled-director.service" > "$UNIT_PATH"
chmod 644 "$UNIT_PATH"

systemctl daemon-reload
systemctl enable "$NAME"
systemctl restart "$NAME"
sleep 2
systemctl --no-pager status "$NAME" || true
echo
echo "Installed $UNIT_PATH (user $RUN_USER, dir $APP_DIR)."
echo "Logs: journalctl -u $NAME -f"
