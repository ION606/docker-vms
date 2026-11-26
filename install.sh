#!/usr/bin/env bash
# dvps one-shot installer.
#
# Run as root, either from a repo checkout:
#     sudo ./install.sh
# or standalone (it clones the repo itself):
#     curl -fsSL https://raw.githubusercontent.com/ION606/docker-vms/main/install.sh -o install.sh
#     sudo bash install.sh
#
# It installs all required software, builds the dvps:local image, installs the
# admin panel as a systemd service, and optionally installs the SSH router.
# Everything configurable is asked up front. No domain is required — a plain
# IP address works for the router host.
set -euo pipefail

REPO_URL="https://github.com/ION606/docker-vms.git"
SRC_DIR_DEFAULT=/opt/docker-vms
INSTALL_DIR=/opt/dvps-admin
ENV_FILE=/etc/dvps-admin.env

if [[ $EUID -ne 0 ]]; then
    echo "Run as root (sudo $0)" >&2
    exit 1
fi

if [[ ! -t 0 ]]; then
    echo "This installer is interactive; run it from a terminal, not a pipe." >&2
    exit 1
fi

prompt() { # prompt <var> <message> [default]
    local __var="$1" msg="$2" default="${3:-}" reply
    if [[ -n "$default" ]]; then
        read -r -p "$msg [$default]: " reply
        printf -v "$__var" '%s' "${reply:-$default}"
    else
        read -r -p "$msg: " reply
        printf -v "$__var" '%s' "$reply"
    fi
}

prompt_yesno() { # prompt_yesno <message> [default y|n] -> 0 for yes
    local msg="$1" default="${2:-n}" reply hint="y/N"
    [[ "$default" == "y" ]] && hint="Y/n"
    read -r -p "$msg [$hint]: " reply
    reply="${reply:-$default}"
    [[ "${reply,,}" == y* ]]
}

# ---------------------------------------------------------------- distro ----
echo ">> Detecting operating system"
DISTRO=""
if [[ -r /etc/os-release ]]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    case " ${ID:-} ${ID_LIKE:-} " in
        *fedora*|*rhel*|*centos*) DISTRO=fedora ;;
        *debian*|*ubuntu*)        DISTRO=debian ;;
    esac
fi
if [[ -z "$DISTRO" ]]; then
    echo "Unsupported OS: expected a Fedora/RHEL or Debian/Ubuntu family system." >&2
    exit 1
fi
echo "   $DISTRO family detected (${PRETTY_NAME:-unknown})"

# --------------------------------------------------------------- prompts ----
echo
echo ">> Configuration (press Enter to accept a [default])"

# Admin panel password
while :; do
    read -r -s -p "Admin panel password (min 8 chars): " ADMIN_PW; echo
    [[ ${#ADMIN_PW} -ge 8 ]] && break
    echo "   too short — 8 characters minimum"
done
read -r -s -p "Repeat admin panel password: " ADMIN_PW2; echo
if [[ "$ADMIN_PW" != "$ADMIN_PW2" ]]; then
    echo "Passwords do not match; aborting." >&2
    exit 1
fi
unset ADMIN_PW2

# Container runtime
if [[ "$DISTRO" == "fedora" ]]; then
    echo
    echo "Container runtime: kata runs each instance as a lightweight VM"
    echo "(strong isolation), runc is a plain container (works everywhere)."
    RUNTIME=runc
    prompt_yesno "Use Kata Containers for instance isolation?" y && RUNTIME=kata
else
    RUNTIME=runc
    echo
    echo "   runtime: runc (Kata + SELinux isolation is Fedora-specific;"
    echo "   see the README if you want to set it up by hand)"
fi

# Panel bind
echo
BIND_HOST=127.0.0.1
BIND_PORT=8080
if prompt_yesno "Bind the admin panel to 0.0.0.0 (reachable over the network, not just via SSH tunnel)?" n; then
    echo "   WARNING: the README recommends keeping the panel on 127.0.0.1"
    echo "   and reaching it through an SSH tunnel or a reverse proxy."
    BIND_HOST=0.0.0.0
fi
prompt BIND_PORT "Panel port" "$BIND_PORT"

# SSH router
echo
ROUTER_ENABLED=false
ROUTER_HOST=""
ROUTER_PORT=2222
if prompt_yesno "Install the SSH router (sshpiperd, one entry point for all instances)?" n; then
    ROUTER_ENABLED=true
    DEFAULT_ROUTER_HOST="$(curl -fsSL --max-time 5 https://ifconfig.me 2>/dev/null \
        || ip -4 addr show scope global 2>/dev/null | awk '/inet /{sub(/\/.*$/, "", $2); print $2; exit}' \
        || true)"
    echo "   A domain name is NOT required — an IP address is fine."
    prompt ROUTER_HOST "Router hostname or IP (friends connect here)" "$DEFAULT_ROUTER_HOST"
    while [[ -z "$ROUTER_HOST" ]]; do
        prompt ROUTER_HOST "Router hostname or IP (required)"
    done
    prompt ROUTER_PORT "Router port" "$ROUTER_PORT"
fi

# ------------------------------------------------------------ software ----
echo
echo ">> Installing system packages"
if [[ "$DISTRO" == "fedora" ]]; then
    PKGS=(docker python3 python3-pip git curl)
    [[ "$RUNTIME" == "kata" ]] && PKGS+=(kata-containers)
    dnf install -y "${PKGS[@]}"
    dnf install -y lxcfs 2>/dev/null \
        && echo "   lxcfs installed (guests see their real limits)" \
        || echo "   lxcfs not available; skipping (optional)"
else
    export DEBIAN_FRONTEND=noninteractive
    apt-get update
    apt-get install -y docker.io python3 python3-venv python3-pip git curl
    apt-get install -y lxcfs 2>/dev/null \
        && echo "   lxcfs installed (guests see their real limits)" \
        || echo "   lxcfs not available; skipping (optional)"
fi

echo ">> Enabling services for installed packages"
systemctl enable --now docker
if command -v lxcfs >/dev/null 2>&1 && systemctl list-unit-files lxcfs.service >/dev/null 2>&1; then
    systemctl enable --now lxcfs 2>/dev/null || true
fi

# ----------------------------------------------------------------- code ----
echo ">> Getting the dvps source"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -d "$SCRIPT_DIR/dvps" && -d "$SCRIPT_DIR/admin-ui" ]]; then
    SRC_DIR="$SCRIPT_DIR"
    echo "   using this checkout: $SRC_DIR"
else
    SRC_DIR="$SRC_DIR_DEFAULT"
    if [[ -d "$SRC_DIR/.git" ]]; then
        echo "   updating existing clone in $SRC_DIR"
        git -C "$SRC_DIR" pull --ff-only
    else
        git clone "$REPO_URL" "$SRC_DIR"
    fi
fi

echo ">> Building the dvps:local image"
docker build -t dvps:local "$SRC_DIR/dvps"

# ---------------------------------------------------------------- panel ----
echo ">> Installing the admin panel to $INSTALL_DIR"
mkdir -p "$INSTALL_DIR" /var/lib/dvps-admin
cp -r "$SRC_DIR/admin-ui/app" "$SRC_DIR/admin-ui/tests" "$INSTALL_DIR/"
cp "$SRC_DIR/admin-ui/pyproject.toml" \
   "$SRC_DIR/admin-ui/dvps-admin.service" \
   "$SRC_DIR/admin-ui/dvps-admin.env.example" \
   "$SRC_DIR/admin-ui/remove.sh" \
   "$SRC_DIR/admin-ui/update.sh" \
   "$INSTALL_DIR/"
if [[ -d "$SRC_DIR/router" ]]; then
    mkdir -p "$INSTALL_DIR/router"
    cp "$SRC_DIR/router/dvps-router.service" "$SRC_DIR/router/install.sh" \
       "$INSTALL_DIR/router/"
fi
find "$INSTALL_DIR/app" "$INSTALL_DIR/tests" -name __pycache__ -type d -prune \
    -exec rm -rf {} + 2>/dev/null || true

echo ">> Creating the Python environment"
if [[ ! -x "$INSTALL_DIR/.venv/bin/python" ]]; then
    python3 -m venv "$INSTALL_DIR/.venv"
fi
"$INSTALL_DIR/.venv/bin/pip" install --quiet --upgrade pip
"$INSTALL_DIR/.venv/bin/pip" install --quiet "$INSTALL_DIR"

if command -v restorecon &>/dev/null; then
    echo ">> Restoring SELinux contexts"
    restorecon -RF "$INSTALL_DIR" >/dev/null
fi

# ------------------------------------------------------------- env file ----
echo ">> Writing $ENV_FILE"
if [[ -f "$ENV_FILE" ]]; then
    cp "$ENV_FILE" "$ENV_FILE.bak"
    echo "   existing env file backed up to $ENV_FILE.bak"
fi
ADMIN_HASH="$(cd "$INSTALL_DIR" && printf '%s\n' "$ADMIN_PW" | .venv/bin/python -m app.auth hash-password)"
unset ADMIN_PW
SESSION_SECRET="$("$INSTALL_DIR/.venv/bin/python" -c 'import secrets; print(secrets.token_hex(32))')"

SECURITY_OPT=""
[[ "$RUNTIME" == "kata" ]] && SECURITY_OPT="label=type:container_kvm_t"

{
    echo "ADMIN_PASSWORD_HASH=$ADMIN_HASH"
    echo "SESSION_SECRET=$SESSION_SECRET"
    echo "BIND_HOST=$BIND_HOST"
    echo "BIND_PORT=$BIND_PORT"
    echo "DVPS_RUNTIME=$RUNTIME"
    echo "DVPS_SECURITY_OPT=$SECURITY_OPT"
    echo "ROUTER_ENABLED=$ROUTER_ENABLED"
    if [[ "$ROUTER_ENABLED" == "true" ]]; then
        echo "ROUTER_HOST=$ROUTER_HOST"
        echo "ROUTER_PORT=$ROUTER_PORT"
    fi
} > "$ENV_FILE"
chmod 0600 "$ENV_FILE"

# ------------------------------------------------------------- services ----
echo ">> Installing and starting dvps-admin"
cp "$INSTALL_DIR/dvps-admin.service" /etc/systemd/system/
# The unit hard-codes 127.0.0.1:8080; honor the chosen bind values via a drop-in.
mkdir -p /etc/systemd/system/dvps-admin.service.d
cat > /etc/systemd/system/dvps-admin.service.d/bind.conf <<EOF
[Service]
ExecStart=
ExecStart=$INSTALL_DIR/.venv/bin/uvicorn app.main:create_app --factory --host $BIND_HOST --port $BIND_PORT --proxy-headers --forwarded-allow-ips 127.0.0.1
EOF
systemctl daemon-reload
systemctl enable --now dvps-admin
if systemctl is-active --quiet dvps-admin; then
    echo "   dvps-admin is active"
else
    echo "   WARNING: dvps-admin failed to start; check:" >&2
    echo "   journalctl -u dvps-admin -n 30 --no-pager" >&2
    exit 1
fi

if [[ "$ROUTER_ENABLED" == "true" ]]; then
    echo ">> Installing the SSH router"
    bash "$SRC_DIR/router/install.sh"
fi

# --------------------------------------------------------------- summary ----
echo
echo "============================================================"
echo " Installation complete."
echo
if [[ "$BIND_HOST" == "127.0.0.1" ]]; then
    echo " Admin panel: reach it through an SSH tunnel:"
    echo "     ssh -L $BIND_PORT:127.0.0.1:$BIND_PORT <this-server>"
    echo " then open http://localhost:$BIND_PORT"
else
    echo " Admin panel: http://<this-server>:$BIND_PORT"
    echo " (bound to 0.0.0.0 — consider the hardening notes in the README)"
fi
if [[ "$ROUTER_ENABLED" == "true" ]]; then
    echo
    echo " SSH router: friends connect as their instance name:"
    echo "     ssh <instance-name>@$ROUTER_HOST -p $ROUTER_PORT"
fi
echo
echo " Config:  $ENV_FILE"
echo " Data:    /var/lib/dvps-admin"
echo " Update:  sudo $INSTALL_DIR/update.sh"
echo " Remove:  sudo $INSTALL_DIR/remove.sh"
echo "============================================================"
