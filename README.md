# dvps instances with Docker + Kata

## Quick install

One interactive script sets up a fresh server end to end: system packages
(docker, python, lxcfs, optionally kata-containers), the instance images,
the admin panel as a systemd service, and optionally the SSH router. It asks
for everything it needs; no domain required, a plain IP works.

```bash
curl -fsSL https://raw.githubusercontent.com/ION606/docker-vms/main/install.sh -o install.sh
sudo bash install.sh
```

(or `sudo ./install.sh` from a repo checkout). Fedora/RHEL and Debian/Ubuntu
are supported. It prompts for the admin password, the container runtime
(kata or runc), the panel bind address/port, and whether to install the SSH
router. The manual steps below remain for reference and custom setups.

## Assumptions

- Kata and SELinux are configured and verified.
- Friends receive SSH access only.
- Admins create, start, stop, and remove instances.
- A user may own **multiple instances**. The first is named after the user
  (`alice`); each additional one is named `<user>-<label>` (`alice-web`).
- Each instance has one private SSH public key and one persistent `/root` volume.
- Instance names use lowercase letters, numbers, and hyphens only.
- SSH keys and the SSH password are per **user**: they apply to every
  instance the user owns.
- `SSH_PUBLIC_KEY` contains a **public** key. Never collect private keys.
- Password SSH is optional; see [Password login](#password-login). Prefer keys.

## Build the instance images

Each instance runs one of four operating systems, chosen when it is created:

| OS | Image | Dockerfile | Based on |
|---|---|---|---|
| Artix | `dvps:artix` | `Dockerfile.artix` | `artixlinux/artixlinux:base-openrc` (rolling, x86_64 only) |
| Fedora (default) | `dvps:fedora` | `Dockerfile.fedora` | `fedora:45` |
| Ubuntu | `dvps:ubuntu` | `Dockerfile.ubuntu` | `ubuntu:26.04` |
| Debian | `dvps:local` | `Dockerfile` | `debian:trixie-slim` |

They live in `dvps/` and share `entrypoint.sh` and `sshd-dvps.conf`. Build them:

```bash
./dvps/build.sh                 # all four
./dvps/build.sh fedora ubuntu   # only these
```

The OS is fixed once an instance exists. No init system runs inside any of
them (sshd is the main process), so `systemctl` and Artix's OpenRC services do
not work in a guest.

## Create an instance

Choose a unique name, host port, and image. Example: `alice`, port `2201`,
Fedora.

```bash
NAME=alice
PORT=2201
IMAGE=dvps:fedora
SSH_PUBLIC_KEY='ssh-ed25519 AAAAC3... alice@laptop'

docker volume create "${NAME}-root"

docker run -d \
  --name "$NAME" \
  --hostname "$NAME" \
  --runtime kata \
  --security-opt label=type:container_kvm_t \
  --env SSH_PUBLIC_KEY="$SSH_PUBLIC_KEY" \
  --publish "${PORT}:22" \
  --volume "${NAME}-root:/root" \
  --memory 1g \
  --cpus 2 \
  --pids-limit 1024 \
  --restart unless-stopped \
  --log-driver json-file \
  --log-opt max-size=20m \
  --log-opt max-file=3 \
  "$IMAGE"
```

Repeat with a different `NAME`, `PORT`, and public key for each friend.

> Do not add `--privileged`, host-directory mounts, `/var/run/docker.sock`, or access to the host network.

## User dashboard (self-service)

The panel root (`/`) serves a small home page linking to the user login (`/u/login`)
and the admin login (`/login`); a logged-in user is forwarded straight to their
dashboard, an admin to theirs.

Friends can log into the panel themselves at `/u/login` (separate from the
admin login at `/login`) with a **web password** the admin sets on their user
page. The user dashboard lets them:

- view and edit their **email**
- change their **web password**
- set/clear their **SSH password** (applied to all of their VMs immediately)
- manage their **SSH keys** (add/remove; synced to all of their VMs and the
  SSH router automatically; removing the last key is blocked when no password
  is set)
- see their **VMs** (status, limits, and SSH command for each)
- **start, stop, and restart** each VM
- **request** more memory / CPUs / storage for a specific VM, or a new VM
  with a preferred OS (each with an optional note, editable while the request is still pending)

Requests land in a queue on the admin dashboard; the admin applies the change
via the normal instance page and marks the request **Done** (or **Deny** with
a note). The user sees the outcome in their dashboard.

Users can have several SSH keys; all of them are written to each
instance's `authorized_keys` and its router entry.

## Resource visibility (lxcfs)

Tools inside a container (`htop`, `free`, `nproc`) read the **host's**
`/proc`, so a 1 GB instance appears to have the host's full memory. The
cgroup limit is enforced regardless; this is about what tools *display*.
The fix is [lxcfs](https://linuxcontainers.org/lxcfs/):

```bash
sudo dnf install lxcfs
sudo systemctl enable --now lxcfs
```

When `/var/lib/lxcfs/proc` exists on the host, the panel automatically mounts
lxcfs's cgroup-aware files (`meminfo`, `cpuinfo`, `uptime`, `stat`,
`diskstats`, `swaps`) read-only into **newly created** instances, so `htop`
shows the instance's real limits. Existing instances get it on recreate. Set
`LXCFS=false` in `/etc/dvps-admin.env` to disable the mounts.

Related: containers share the host kernel, so `/sys/block` would otherwise
expose the host's disks to `lsblk` (visibility only; there are no device
nodes, `mknod` is blocked, and the device cgroup denies access; nothing can
be read or mounted). New instances mask it with an empty tmpfs, so `lsblk`
inside a VM shows nothing. Set `HIDE_DEVICES=false` to disable. Docker blocks
bind-mounts over `/proc`, so `/proc/partitions` remains readable if someone
cats it directly (cosmetic only).

## CPU pinning

`--cpus 2` alone is a *time quota*: the guest may burn two cores' worth of
CPU time but still sees all host cores in `htop`/`nproc`. New instances are
additionally **pinned to whole physical cores** (SMT siblings stay together,
read from sysfs topology), which both tightens isolation and, combined with
lxcfs, makes the guest's tools show exactly its allocated cores.

- The allocator hands out free physical cores first; when the host is
  over-committed, the least-pinned cores get shared.
- Changing CPU count on the instance page re-pins **live** (no restart).
- Removing an instance frees its cores. Instances from before this feature
  stay unpinned until their limits are changed.
- `CPU_PIN=false` in `/etc/dvps-admin.env` disables pinning (quota only).

## Storage quotas

New instances get an enforceable storage quota: a sparse ext4 image per
instance (`/var/lib/dvps-admin/volumes/<name>.img`), loop-mounted at
`/srv/dvps/<name>` and bind-mounted into the container as `/root`. Inside the VM, `df` shows the
real size and writes fail at the limit. Defaults to **5g** per instance;
change the default with `STORAGE_DEFAULT` or per instance at creation, or
disable entirely with `STORAGE_QUOTA=false`.

- **Grow** is online (instance keeps running).
- **Shrink** stops the container briefly (fsck + resize + restart). Both from
  the instance page.
- Mounts persist across reboots via per-instance
  `dvps-storage-<name>.mount` units; the panel writes and removes them.
- The quota covers the persistent `/root` volume only; the container's own
  writable layer is not limited (that needs XFS+pquota as the docker root).
- Backup works the same (the panel tars the mounted directory instead of a
  named volume).
- **Removing an instance** keeps the image unless "delete data" is checked.
- Instances created before this feature keep their classic named volume
  (`storage` empty in the panel, no quota). To migrate one: create the new
  instance, tar-copy `/root` across, swap names.

If the host's docker root is on **XFS mounted with `pquota`**, project quotas
on named volumes are a lighter-weight alternative (instant online resize both
ways); this implementation chose loop images because they work on every
filesystem.

## Password login

Keys remain the recommended default (and the image still ships key-only by
default), but a friend may instead, or additionally, log in with a password.
The admin panel supports this directly: set a password when creating a user,
or later from the user's page. Passwords are stored **only as a sha512-crypt
hash** (`$6$…`), applied to all of the user's running instances immediately
(sshd reloads), and re-applied automatically if an instance is ever recreated.

Password auth is enabled per instance: the container only gets
`PasswordAuthentication yes` when a password hash is present.

Trade-offs to be aware of before enabling it:

- Password logins for `root` over the public internet are a brute-force
  target. Require long passwords (the panel enforces 8+ characters; prefer
  16+) and consider rate-limiting, e.g. fail2ban inside the guest.
- The hash (never the plaintext) is visible to the host administrator via
  `docker inspect`. This matches the existing trust model: the host admin
  can read instance volumes anyway.
- Users with both a key and a password can use either.

Manual equivalent, without the panel:

```bash
# generate the hash (any sha512-crypt tool works)
HASH=$(openssl passwd -6 'the-friends-password')

# at creation time
docker run -d --name alice ... \
  --env SSH_PASSWORD_HASH="$HASH" \
  dvps:fedora

# on a running instance
docker exec alice usermod -p "$HASH" root
docker exec alice sh -c \
  "printf '%s\n' 'PasswordAuthentication yes' 'KbdInteractiveAuthentication yes' 'PermitRootLogin yes' \
   > /etc/ssh/sshd_config.d/00-dvps-password.conf && /usr/sbin/sshd -t && { pkill -HUP -f '[s]shd -D' || :; }"
```

To remove password login from an instance (panel: "Remove password" on the
user page), or manually:

```bash
docker exec alice usermod -p '!' root
docker exec alice rm -f /etc/ssh/sshd_config.d/00-dvps-password.conf
```

## SSH router (optional)

Instead of handing each friend a port number, you can run
[sshpiper](https://github.com/tg123/sshpiper) as a single SSH entry point:
friends connect to one DNS name and the router forwards them to their own
instance based on the **username** (SSH has no SNI, so the username is what
routes; use unique instance names). Each instance gets its own routing
entry, so a user with several VMs logs in as the VM's name:

```bash
ssh alice@vps.ion606.com -p 2222        # reaches instance 'alice'
ssh alice-web@vps.ion606.com -p 2222    # reaches instance 'alice-web'
```

Authentication is checked by the friend's own instance, not the router:
passwords pass straight through, and for public keys the panel adds the
router's *mapping key* to each instance's `authorized_keys` (publickey
signatures can't be proxied, so the router re-signs with a key the instance
trusts).

**One auth method per user through the router.** sshpiper's workingdir
plugin decides a route's auth method from its files: a route *with* key
material (`authorized_keys` + `id_rsa`) accepts **publickey only**; a
keyless route accepts **password only** (passthrough). It cannot serve
both. The panel's precedence rule: **if the user has any SSH keys, the
router uses key mode; otherwise password mode.** So keys take precedence —
setting a password never disables key login through the router — but a
key-holding user's password will *not* work through the router (the
prompt still appears; the login is rejected). That password remains
usable on the instance's direct port and console. A password-only user
(no keys) gets password passthrough. Key/password changes re-sync routes
automatically, and a reconcile at panel startup converges all routes.

### Install

```bash
sudo ./router/install.sh        # pulls the image, installs + starts dvps-router
```

Then enable router mode in the panel (`/etc/dvps-admin.env`) and restart it:

```
ROUTER_ENABLED=true
ROUTER_HOST=vps.ion606.com
ROUTER_PORT=2222
```

Point a DNS A record for `ROUTER_HOST` at the server. From then on the panel
keeps routing entries in sync automatically (create / key rotation / remove),
and instance pages show the router SSH command.

### Notes

- The router listens on **2222** by default so the host's own sshd can keep
  port 22. Friends can drop the `-p 2222` with a `Port 2222` line for the
  host in their `~/.ssh/config`.
- Routing entries live in `/var/lib/dvps-admin/router/<name>/` and must not
  be group/other-readable; the panel sets the modes, and if you edit by hand,
  keep them `0400`.
- To use port 22 for the router instead, move the host sshd to another port
  or bind it to a LAN/Tailscale address, and set `--port 22` in
  `router/dvps-router.service` plus `ROUTER_PORT=22`.
- The router port aggregates SSH brute-force exposure for all instances;
  consider fail2ban. Auth is still enforced per-instance (key-only instances
  stay key-only).
- The unit's volume mounts carry `:z`/`:Z` suffixes, required on SELinux
  hosts (Fedora). Without them the container crash-loops with
  `permission denied` writing its host key. If you hand-edit the unit, keep
  the suffixes.
- `update.sh` refreshes the router image/unit and restarts it if installed;
  `remove.sh` stops and removes it (routing data goes with `--purge`).

### Behind a reverse proxy on another host

If Zoraxy (or another proxy) holds the public IP and the dvps server is only
reachable over Tailscale (`internet → Zoraxy → tailnet → server`), forward
SSH with a Zoraxy **Stream Proxy (TCP)** rule: public `2222` →
`<server-tailscale-ip>:2222`. SSH is just TCP at that layer, so it forwards
cleanly; TLS/ACLs do not apply (SSH encrypts itself, and the tailnet hop is
already encrypted too).

To keep friends' real IPs visible to sshpiperd (otherwise every connection
arrives from the Zoraxy node):

1. Enable **PROXY protocol** on the Zoraxy stream-proxy rule.
2. Tell sshpiperd to accept headers from the Zoraxy node's Tailscale IP via a
   drop-in (survives `update.sh`, which overwrites the unit file):

   ```bash
   sudo systemctl edit dvps-router
   # [Service]
   # Environment=ALLOWED_PROXY_ADDRESSES=100.64.1.2
   sudo systemctl restart dvps-router
   ```

On the server, also restrict port 2222 to the tailnet; the router binds all
interfaces (`--network host`), and only the Zoraxy node (plus tailnet admins)
should reach it:

```bash
sudo ufw allow in on tailscale0 to any port 2222
```

## Connect with SSH

The friend runs:

```bash
ssh -p 2201 root@your-server.example
```

If necessary:

```bash
ssh -i ~/.ssh/id_ed25519 -p 2201 root@your-server.example
```

Their shell is root **inside the guest VM**, not on the Fedora host.

## List instances

```bash
docker ps -a \
  --filter ancestor=dvps:artix --filter ancestor=dvps:fedora \
  --filter ancestor=dvps:ubuntu --filter ancestor=dvps:local \
  --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}'
```

Inspect one instance:

```bash
docker inspect alice \
  --format 'running={{.State.Running}} status={{.State.Status}} restart={{.HostConfig.RestartPolicy.Name}}'

docker port alice
docker stats alice
```

## Start, stop, and restart

Stop cleanly:

```bash
docker stop --time 30 alice
```

Start:

```bash
docker start alice
```

Restart:

```bash
docker restart --time 30 alice
```

Disable automatic startup:

```bash
docker update --restart no alice
```

Re-enable automatic startup:

```bash
docker update --restart unless-stopped alice
```

The container root filesystem, installed packages, and named `/root` volume survive ordinary stops and restarts.

## Read logs

```bash
docker logs --tail 100 alice
docker logs --follow alice
```

## Emergency admin shell

Prefer SSH. If SSH is unavailable:

```bash
docker exec -it alice bash
```

This enters the guest VM, not the host.

## Change CPU or memory limits

```bash
docker update --memory 2g --cpus 2 alice
```

Some runtime properties require recreating the instance. Test limit changes before relying on them.

## Replace a friend’s SSH key

Update the key on the running instance:

```bash
NEW_PUBLIC_KEY='ssh-ed25519 AAAAC3... alice@new-laptop'

printf '%s\n' "$NEW_PUBLIC_KEY" |
  docker exec -i alice sh -c \
    'install -d -m 0700 /root/.ssh &&
     cat > /root/.ssh/authorized_keys &&
     chmod 0600 /root/.ssh/authorized_keys'
```

To make the key survive future recreation, recreate the container with the new `SSH_PUBLIC_KEY`.

## Upgrade the images

```bash
./dvps/build.sh
```

Running instances do not change automatically. Recreate one instance while preserving its `/root` volume. Keep the image it already uses:

```bash
NAME=alice
PORT=2201
IMAGE=$(docker inspect --format '{{.Config.Image}}' "$NAME")
SSH_PUBLIC_KEY='ssh-ed25519 AAAAC3... alice@laptop'

docker stop --time 30 "$NAME"
docker rename "$NAME" "${NAME}-old"

docker run -d \
  --name "$NAME" \
  --hostname "$NAME" \
  --runtime kata \
  --security-opt label=type:container_kvm_t \
  --env SSH_PUBLIC_KEY="$SSH_PUBLIC_KEY" \
  --publish "${PORT}:22" \
  --volume "${NAME}-root:/root" \
  --memory 1g \
  --cpus 2 \
  --pids-limit 1024 \
  --restart unless-stopped \
  "$IMAGE"
```

After verifying SSH:

```bash
docker rm "${NAME}-old"
```

Rollback if needed:

```bash
docker stop "$NAME"
docker rename "$NAME" "${NAME}-failed"
docker rename "${NAME}-old" "$NAME"
docker start "$NAME"
```

## Back up persistent files

The root filesystem outside `/root` is not included in the named volume. Document any additional data locations that require backup.

```bash
docker run --rm \
  --volume alice-root:/source:ro \
  --volume "$PWD":/backup \
  alpine \
  tar -C /source -czf "/backup/alice-root-$(date +%F).tar.gz" .
```

Verify the archive:

```bash
tar -tzf "alice-root-$(date +%F).tar.gz" >/dev/null
```

The host administrator can read these files. Do not describe the service as end-to-end encrypted or administrator-private.

## Remove an instance

Remove the container but retain persistent files:

```bash
docker stop --time 30 alice
docker rm alice
docker volume ls | grep alice-root
```

Delete the instance **and all `/root` data**:

```bash
docker rm -f alice
docker volume rm alice-root
```

This is irreversible without a backup.

## Admin UI

### dvps admin panel (`admin-ui/`)

A purpose-built single-admin web panel lives in `admin-ui/`. It manages users
(name + SSH public key + notes) and their instances: create, start, stop,
restart, logs, live stats, CPU/memory limits, key rotation, `/root` backups,
and removal: all the operations in this README, from a browser.

It runs as a host process (not a container) and talks to the Docker daemon
over `/var/run/docker.sock`, so the "no docker.sock in containers" rule above
still holds for friend instances. It binds to `127.0.0.1` only.

Install on the server:

```bash
sudo mkdir -p /opt/dvps-admin /var/lib/dvps-admin
sudo cp -r admin-ui/* /opt/dvps-admin/
cd /opt/dvps-admin
sudo python3 -m venv .venv
sudo .venv/bin/pip install .

# create config
sudo cp dvps-admin.env.example /etc/dvps-admin.env
sudo .venv/bin/python -m app.auth hash-password   # paste into ADMIN_PASSWORD_HASH
python3 -c 'import secrets; print(secrets.token_hex(32))'  # paste into SESSION_SECRET
sudoedit /etc/dvps-admin.env

sudo cp dvps-admin.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now dvps-admin
```

Access it through an SSH tunnel (never expose the port publicly):

```bash
ssh -L 8080:127.0.0.1:8080 admin@your-server.example
```

Then open `http://localhost:8080` and log in with the admin password.

#### Zoraxy + Tailscale deployment

Instead of a manual SSH tunnel, you can gate the panel behind a Zoraxy reverse
proxy reachable only over your tailnet. Three layers, in order:

1. **Tailscale**: nothing off-tailnet can even connect.
2. **Zoraxy access rule**: IP allowlist / basic auth / client cert.
3. **Panel password**: keep it; it is cheap insurance against proxy
   misconfiguration.

Setup:

```bash
# on the server
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up --ssh          # Tailscale SSH replaces 'ssh -L' tunnels
```

In Zoraxy (itself installed per its docs, admin UI bound to localhost or the
tailnet only):

1. Create a proxy rule: `vps-admin.<your-domain>` (or the host's
   `*.ts.net` name) → `http://127.0.0.1:8080`. Websockets are not needed.
2. TLS: use Zoraxy's ACME for your own domain, or `tailscale cert
   <host>.<tailnet>.ts.net` for a tailnet-only name.
3. Add an access rule on that proxy rule: allow `100.64.0.0/10` (the tailnet
   range) and deny everything else, and/or enable Zoraxy basic auth or a
   client certificate.
4. Firewall the Zoraxy HTTPS listener so it only accepts traffic on
   `tailscale0`, e.g. `sudo ufw allow in on tailscale0 to any port 443`.

Then in `/etc/dvps-admin.env` set:

```
COOKIE_SECURE=true
```

and `sudo systemctl restart dvps-admin` (the unit already runs uvicorn
with `--proxy-headers`, so redirects and client IPs stay correct behind
Zoraxy). Open `https://vps-admin.<your-domain>` from any tailnet device; log
in with the panel password.

Friends are unaffected: they are not on the tailnet and keep using their
instance's published SSH port.

#### Updating

After pulling new code, run the update script from the checkout. It copies
the app into `/opt/dvps-admin`, refreshes the venv **on the server** (never
copies one in; see the SELinux note below), restores SELinux contexts,
rebuilds the instance images, and restarts the service. An image that fails to
build only prints a warning; the previous one stays in use:

```bash
cd /path/to/checkout
sudo ./admin-ui/update.sh
sudo ./admin-ui/update.sh --skip-image    # keep the current images
sudo ./admin-ui/update.sh --skip-service  # update files only, no restart
```

It never touches `/etc/dvps-admin.env`, the database, instances, or volumes.

> **SELinux note:** always copy the checkout onto the server *without*
> preserving contexts (plain `scp`/`cp`, not `rsync -a`/`cp -a`) and let
> `update.sh` handle `restorecon`. Files carrying home-directory labels
> (`user_home_t`, `usr_t` in the wrong place) fail to execute under systemd
> even though they work from a root shell.

#### Uninstall

```bash
sudo /opt/dvps-admin/remove.sh           # keeps the database
sudo /opt/dvps-admin/remove.sh --purge   # also deletes the database
```

This removes the service, `/opt/dvps-admin`, and the env file. It never
touches friend instances, volumes, or the `dvps` images.

Development:

```bash
cd admin-ui
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest
```

### Portainer (generic alternative)

**Portainer Community Edition** can provide a general Docker administration UI: start/stop/restart, logs, console, resource inspection, volumes, and images. It is not a dvps-specific control panel. Manage instance creation through the commands above or the admin panel first, then use Portainer for routine operations.

Install it using the normal `runc` runtime, **not Kata**:

```bash
docker volume create portainer-data

docker run -d \
  --name portainer \
  --restart unless-stopped \
  --publish 127.0.0.1:9443:9443 \
  --volume /var/run/docker.sock:/var/run/docker.sock \
  --volume portainer-data:/data \
  portainer/portainer-ce:lts
```

Access it through an SSH tunnel rather than exposing its administration port publicly:

```bash
ssh -L 9443:127.0.0.1:9443 admin@your-server.example
```

Then open `https://localhost:9443` and complete initial setup.
