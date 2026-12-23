#!/usr/bin/env bash
# Update the dvps admin panel after pulling new code.
#
# Run from anywhere:  sudo ./admin-ui/update.sh [--skip-image] [--skip-service]
#
# It will:
#   1. copy the app code to /opt/dvps-admin (never the venv or build artifacts)
#   2. create or refresh the venv on the server and reinstall dependencies
#   3. restore SELinux contexts (files must keep /opt labels, not home labels)
#   4. rebuild the instance images from dvps/             (--skip-image skips)
#   5. restart the systemd service if it is installed     (--skip-service skips)
#
# It never touches /etc/dvps-admin.env, /var/lib/dvps-admin (the database),
# friend instances, or their volumes.
set -euo pipefail

SKIP_IMAGE=0
SKIP_SERVICE=0
for arg in "$@"; do
    case "$arg" in
        --skip-image) SKIP_IMAGE=1 ;;
        --skip-service) SKIP_SERVICE=1 ;;
        -h|--help)
            echo "Usage: sudo $0 [--skip-image] [--skip-service]"
            exit 0
            ;;
        *) echo "Unknown option: $arg" >&2; exit 2 ;;
    esac
done

if [[ $EUID -ne 0 ]]; then
    echo "Run as root (sudo $0)" >&2
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(dirname "$SCRIPT_DIR")"
INSTALL_DIR=/opt/dvps-admin

echo ">> Installing app code to $INSTALL_DIR"
mkdir -p "$INSTALL_DIR"
# Explicit file list: deliberately excludes .venv, __pycache__, *.egg-info,
# admin.db. The venv must be built ON the server (see below), never copied.
cp -r "$SCRIPT_DIR/app" "$SCRIPT_DIR/tests" "$INSTALL_DIR/"
cp "$SCRIPT_DIR/pyproject.toml" \
   "$SCRIPT_DIR/dvps-admin.service" \
   "$SCRIPT_DIR/dvps-admin.env.example" \
   "$SCRIPT_DIR/remove.sh" \
   "$SCRIPT_DIR/update.sh" \
   "$INSTALL_DIR/"
if [[ -d "$REPO_ROOT/router" ]]; then
    mkdir -p "$INSTALL_DIR/router"
    cp "$REPO_ROOT/router/dvps-router.service" \
       "$REPO_ROOT/router/install.sh" \
       "$INSTALL_DIR/router/"
fi
find "$INSTALL_DIR/app" "$INSTALL_DIR/tests" -name __pycache__ -type d -prune \
    -exec rm -rf {} + 2>/dev/null || true

echo ">> Refreshing Python environment"
if [[ ! -x "$INSTALL_DIR/.venv/bin/python" ]]; then
    python3 -m venv "$INSTALL_DIR/.venv"
fi
"$INSTALL_DIR/.venv/bin/pip" install --quiet --upgrade pip
"$INSTALL_DIR/.venv/bin/pip" install --quiet "$INSTALL_DIR"

if command -v restorecon &>/dev/null; then
    echo ">> Restoring SELinux contexts"
    restorecon -RFv "$INSTALL_DIR" >/dev/null
fi

if [[ $SKIP_IMAGE -eq 0 ]]; then
    if command -v docker &>/dev/null && [[ -f "$REPO_ROOT/dvps/build.sh" ]]; then
        echo ">> Rebuilding instance images"
        bash "$REPO_ROOT/dvps/build.sh" \
            || echo "   WARNING: some images failed to build (see above); continuing" >&2
    else
        echo ">> Skipping image build (docker or dvps/ not found)"
    fi
    if command -v docker &>/dev/null && [[ -f /etc/systemd/system/dvps-router.service ]]; then
        echo ">> Updating sshpiperd image"
        docker pull farmer1992/sshpiperd:latest
    fi
fi

if [[ $SKIP_SERVICE -eq 0 ]]; then
    if [[ -f /etc/systemd/system/dvps-admin.service ]]; then
        echo ">> Restarting dvps-admin.service"
        cp "$INSTALL_DIR/dvps-admin.service" /etc/systemd/system/
        systemctl daemon-reload
        systemctl restart dvps-admin
        systemctl is-active --quiet dvps-admin \
            && echo "   service is active" \
            || { echo "   WARNING: service is not active; check:" >&2
                 echo "   journalctl -u dvps-admin -n 30 --no-pager" >&2; }
    else
        echo ">> Service not installed; skipping restart"
        echo "   (first install: see the Admin UI section of the README)"
    fi
    if [[ -f /etc/systemd/system/dvps-router.service ]]; then
        echo ">> Restarting dvps-router.service"
        cp "$INSTALL_DIR/router/dvps-router.service" /etc/systemd/system/
        systemctl daemon-reload
        systemctl restart dvps-router
        systemctl is-active --quiet dvps-router \
            && echo "   router is active" \
            || { echo "   WARNING: router is not active; check:" >&2
                 echo "   journalctl -u dvps-router -n 30 --no-pager" >&2; }
    fi
fi

echo ">> Done. /etc/dvps-admin.env and /var/lib/dvps-admin were left untouched."
