#!/usr/bin/env bash
# First-time install of the dvps SSH router (sshpiperd).
# Safe to re-run. After this, enable router mode in the panel (see the end).
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
    echo "Run as root (sudo $0)" >&2
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo ">> Creating data directories"
install -d -m 0755 /var/lib/dvps-admin/router
install -d -m 0755 /var/lib/dvps-admin/router-hostkey

echo ">> Pulling sshpiperd image"
docker pull farmer1992/sshpiperd:latest

echo ">> Installing systemd unit"
cp "$SCRIPT_DIR/dvps-router.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now dvps-router

if systemctl is-active --quiet dvps-router; then
    echo ">> dvps-router is active, listening on port 2222"
else
    echo ">> WARNING: dvps-router failed to start; check:" >&2
    echo "   journalctl -u dvps-router -n 30 --no-pager" >&2
    exit 1
fi

cat <<'EOF'

Router installed. To finish, enable router mode in the panel:
add these to /etc/dvps-admin.env and restart dvps-admin:

    ROUTER_ENABLED=true
    ROUTER_HOST=vps.ion606.com     # the public DNS name friends will use
    ROUTER_PORT=2222

Point a DNS A record for that name at this server. Friends then log in as:

    ssh <instance-name>@vps.ion606.com -p 2222

(their key or password is verified by their own instance; the router only
routes). See the README's "SSH router" section for details and hardening.
EOF
