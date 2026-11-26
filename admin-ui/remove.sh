#!/usr/bin/env bash
# Uninstall the dvps admin panel from this host.
#
# Removes: systemd service + unit, /opt/dvps-admin, /etc/dvps-admin.env
# Keeps:   the user/instance database in /var/lib/dvps-admin (unless --purge),
#          and ALL dvps containers and volumes (never touched here).
set -euo pipefail

PURGE=0
for arg in "$@"; do
    case "$arg" in
        --purge) PURGE=1 ;;
        -h|--help)
            echo "Usage: sudo $0 [--purge]"
            echo "  --purge   also delete the user/instance database (/var/lib/dvps-admin)"
            exit 0
            ;;
        *) echo "Unknown option: $arg" >&2; exit 2 ;;
    esac
done

if [[ $EUID -ne 0 ]]; then
    echo "Run as root (sudo $0)" >&2
    exit 1
fi

if systemctl list-unit-files dvps-admin.service &>/dev/null; then
    systemctl disable --now dvps-admin.service || true
    echo "Stopped and disabled dvps-admin.service"
fi

if systemctl list-unit-files dvps-router.service &>/dev/null; then
    systemctl disable --now dvps-router.service || true
    echo "Stopped and disabled dvps-router.service"
fi
docker rm -f dvps-router >/dev/null 2>&1 || true

rm -f /etc/systemd/system/dvps-admin.service /etc/systemd/system/dvps-router.service
rm -rf /etc/systemd/system/dvps-admin.service.d /etc/systemd/system/dvps-router.service.d

# storage quota mounts (loop-backed ext4 images)
for unit in /etc/systemd/system/srv-dvps-*.mount; do
    [[ -e "$unit" ]] || continue
    systemctl disable --now "$(basename "$unit")" || true
    rm -f "$unit"
    echo "Removed $(basename "$unit")"
done

systemctl daemon-reload

rm -rf /opt/dvps-admin
rm -f /etc/dvps-admin.env
echo "Removed /opt/dvps-admin and /etc/dvps-admin.env"

if [[ $PURGE -eq 1 ]]; then
    rm -rf /var/lib/dvps-admin /srv/dvps
    echo "Purged /var/lib/dvps-admin (database, router state, storage images) and /srv/dvps (mount points)"
else
    echo "Kept /var/lib/dvps-admin and /srv/dvps (re-run with --purge to delete)"
fi

echo "Done. Friend instances, volumes, and the dvps image were not touched."
