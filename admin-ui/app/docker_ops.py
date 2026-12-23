from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator

from docker.errors import ImageNotFound

from .storage import size_bytes

LXCFS_PROC = Path("/var/lib/lxcfs/proc")
LXCFS_FILES = ("meminfo", "cpuinfo", "uptime", "stat", "diskstats", "swaps")

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")
KEY_RE = re.compile(r"^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521)) [A-Za-z0-9+/=]+( .*)?$")
MEM_RE = re.compile(r"^\d+[bkmg]?$", re.IGNORECASE)

MANAGED_LABEL = "vms.admin/managed"
USER_LABEL = "vms.admin/user"
LABEL_VERSION = "vms.admin/created-by"


class ValidationError(ValueError):
    pass


@dataclass
class ContainerInfo:
    name: str
    status: str  # running / exited / created / ...
    image: str
    port: int | None
    memory: str
    cpus: float | None
    restart_policy: str
    created: str
    managed: bool
    owner: str | None
    volume: str | None


def validate_name(name: str) -> str:
    if not NAME_RE.match(name):
        raise ValidationError(
            "Name must be 1-31 chars of lowercase letters, numbers and hyphens, "
            "starting with a letter or number."
        )
    return name


def validate_public_key(key: str) -> str:
    key = key.strip()
    if "PRIVATE KEY" in key.upper():
        raise ValidationError("That looks like a private key. Only public keys are accepted.")
    if not KEY_RE.match(key):
        raise ValidationError(
            "Not a valid public key. Expected e.g. 'ssh-ed25519 AAAA... comment'."
        )
    return key


def validate_memory(memory: str) -> str:
    memory = memory.strip().lower()
    if not MEM_RE.match(memory):
        raise ValidationError("Memory must look like 512m, 1g, 2048 (bytes), etc.")
    return memory


def _published_port(container: Any) -> int | None:
    ports = container.ports or {}
    for bindings in ports.values():
        if bindings:
            try:
                return int(bindings[0]["HostPort"])
            except (KeyError, TypeError, ValueError, IndexError):
                continue
    return None


def _memory_str(nano_bytes: int | None) -> str:
    if not nano_bytes:
        return "-"
    for unit, size in (("g", 1 << 30), ("m", 1 << 20), ("k", 1 << 10)):
        if nano_bytes >= size and nano_bytes % size == 0:
            return f"{nano_bytes // size}{unit}"
    return str(nano_bytes)


def _to_info(container: Any) -> ContainerInfo:
    host_config = container.attrs.get("HostConfig", {}) or {}
    labels = container.labels or {}
    nano_cpus = host_config.get("NanoCpus") or 0
    quota = host_config.get("CpuQuota") or 0
    period = host_config.get("CpuPeriod") or 100_000
    if nano_cpus:
        cpus = nano_cpus / 1e9
    elif quota > 0:
        cpus = quota / period
    else:
        cpus = None
    volumes = host_config.get("Binds") or []
    volume = None
    for bind in volumes:
        source, _, dest = bind.partition(":")
        if dest.startswith("/root"):
            volume = source
            break
    return ContainerInfo(
        name=container.name,
        status=container.status,
        image=(container.image.tags[0] if container.image.tags else container.image.short_id),
        port=_published_port(container),
        memory=_memory_str(host_config.get("Memory")),
        cpus=cpus,
        restart_policy=(host_config.get("RestartPolicy") or {}).get("Name", "no"),
        created=container.attrs.get("Created", ""),
        managed=labels.get(MANAGED_LABEL) == "true",
        owner=labels.get(USER_LABEL),
        volume=volume,
    )


def list_containers(client: Any, images: Iterable[str]) -> list[ContainerInfo]:
    # match by label (survives image rebuilds) or by one of our images
    found: dict[str, Any] = {}
    for filters in ({"label": f"{MANAGED_LABEL}=true"}, {"ancestor": list(images)}):
        for container in client.containers.list(all=True, filters=filters):
            found.setdefault(container.name, container)
    return [_to_info(found[name]) for name in sorted(found)]


def require_image(client: Any, image: str, os_key: str) -> None:
    # don't let docker-py try pulling local-only image names from Docker Hub
    try:
        client.images.get(image)
    except ImageNotFound:
        raise ValidationError(
            f"The image '{image}' is not built on this server. Run "
            f"'dvps/build.sh {os_key}' from the repo checkout, then try again."
        ) from None


def get_container(client: Any, name: str) -> Any:
    return client.containers.get(name)


def used_ports(client: Any) -> set[int]:
    ports: set[int] = set()
    for c in client.containers.list(all=True):
        port = _published_port(c)
        if port is not None:
            ports.add(port)
    return ports


def allocate_port(client: Any, db_ports: Iterable[int], start: int, end: int) -> int:
    taken = used_ports(client) | set(db_ports)
    for port in range(start, end + 1):
        if port not in taken:
            return port
    raise ValidationError(f"No free ports in range {start}-{end}.")


def lxcfs_volumes(base: Path = LXCFS_PROC) -> dict[str, dict[str, str]]:
    volumes: dict[str, dict[str, str]] = {}
    if base.is_dir():
        for name in LXCFS_FILES:
            src = base / name
            if src.exists():
                volumes[str(src)] = {"bind": f"/proc/{name}", "mode": "ro"}
    return volumes


def host_device_masks() -> dict[str, str]:
    return {"/sys/block": ""}


def create_instance(
    client: Any,
    *,
    image: str,
    name: str,
    port: int,
    public_key: str,
    password_hash: str = "",
    memory: str,
    cpus: float,
    pids_limit: int,
    runtime: str,
    security_opt: str,
    user_name: str,
    lxcfs: bool = True,
    root_bind: str = "",
    hide_devices: bool = True,
    cpuset: str = "",
) -> Any:
    if not public_key and not password_hash:
        raise ValidationError("An instance needs an SSH public key or a password.")
    environment = {}
    if public_key:
        environment["SSH_PUBLIC_KEY"] = public_key
    if password_hash:
        environment["SSH_PASSWORD_HASH"] = password_hash
    volume = f"{name}-root"
    if root_bind:
        # quota-managed storage: bind a loop-mounted ext4 image; shared SELinux
        # label so the backup container can also read it later
        volumes = {root_bind: {"bind": "/root", "mode": "rw,z"}}
    else:
        client.volumes.create(name=volume)
        volumes = {volume: {"bind": "/root", "mode": "rw"}}
    if lxcfs:
        volumes.update(lxcfs_volumes())
    tmpfs = None
    if hide_devices:
        tmpfs = host_device_masks()
    try:
        return client.containers.run(
            image,
            name=name,
            hostname=name,
            runtime=runtime,
            security_opt=[security_opt] if security_opt else None,
            environment=environment,
            ports={"22/tcp": port},
            volumes=volumes,
            mem_limit=memory,
            cpu_period=100_000,
            cpu_quota=int(cpus * 100_000),  # NOT nano_cpus: update forbids mixing them
            pids_limit=pids_limit,
            restart_policy={"Name": "unless-stopped"},
            cpuset_cpus=cpuset or None,
            tmpfs=tmpfs,
            log_config={
                "Type": "json-file",
                "Config": {"max-size": "20m", "max-file": "3"},
            },
            labels={MANAGED_LABEL: "true", USER_LABEL: user_name, LABEL_VERSION: "1"},
            detach=True,
        )
    except Exception:
        try:
            client.volumes.get(volume).remove(force=True)
        except Exception:
            pass
        raise


def start_instance(client: Any, name: str) -> None:
    get_container(client, name).start()


def stop_instance(client: Any, name: str, timeout: int = 30) -> None:
    get_container(client, name).stop(timeout=timeout)


def restart_instance(client: Any, name: str, timeout: int = 30) -> None:
    get_container(client, name).restart(timeout=timeout)


def set_restart_policy(client: Any, name: str, enabled: bool) -> None:
    policy = {"Name": "unless-stopped"} if enabled else {"Name": "no"}
    get_container(client, name).update(restart_policy=policy)


def update_limits(client: Any, name: str, memory: str, cpus: float, cpuset: str = "") -> None:
    # update uses cpu_period/cpu_quota (nano_cpus is create-only) and requires
    # memswap_limit alongside mem_limit
    mem = size_bytes(memory)
    kwargs: dict[str, Any] = {
        "mem_limit": mem,
        "memswap_limit": mem * 2,
        "cpu_period": 100_000,
        "cpu_quota": int(cpus * 100_000),
    }
    if cpuset:
        kwargs["cpuset_cpus"] = cpuset
    get_container(client, name).update(**kwargs)


def replace_key(client: Any, name: str, public_key: str) -> None:
    container = get_container(client, name)
    script = (
        "install -d -m 0700 /root/.ssh && "
        'printf \'%s\\n\' "$1" > /root/.ssh/authorized_keys && '
        "chmod 0600 /root/.ssh/authorized_keys"
    )
    result = container.exec_run(["/bin/sh", "-c", script, "sh", public_key])
    exit_code = result[0] if isinstance(result, tuple) else result.exit_code
    if exit_code != 0:
        raise RuntimeError(f"Failed to write authorized_keys (exit {exit_code})")


def _exec_checked(container: Any, cmd: list[str]) -> None:
    result = container.exec_run(cmd)
    exit_code = result[0] if isinstance(result, tuple) else result.exit_code
    if exit_code != 0:
        output = result[1] if isinstance(result, tuple) else b""
        if isinstance(output, bytes):
            output = output.decode("utf-8", errors="replace")
        raise RuntimeError(f"Command failed in '{container.name}' (exit {exit_code}): {output}")


def set_instance_password(client: Any, name: str, password_hash: str) -> None:
    container = get_container(client, name)
    # pass the hash as argv so it is never interpolated into the shell script
    _exec_checked(container, ["usermod", "-p", password_hash, "root"])
    if password_hash != "!":
        # '[s]shd' keeps pkill -f from matching (and killing) this very shell,
        # whose command line contains the pattern.
        _exec_checked(
            container,
            [
                "sh", "-c",
                "printf '%s\\n' 'PasswordAuthentication yes'"
                " 'KbdInteractiveAuthentication yes' 'PermitRootLogin yes'"
                " > /etc/ssh/sshd_config.d/00-dvps-password.conf"
                " && /usr/sbin/sshd -t"
                " && { pkill -HUP -f '[s]shd -D' || :; }",
            ],
        )


def tail_logs(client: Any, name: str, tail: int = 100) -> str:
    logs = get_container(client, name).logs(tail=tail)
    return logs.decode("utf-8", errors="replace")


def container_stats(client: Any, name: str) -> dict[str, Any] | None:
    container = get_container(client, name)
    if container.status != "running":
        return None
    stats = container.stats(stream=False)
    cpu_percent = _cpu_percent(stats)
    mem_usage = stats.get("memory_stats", {}).get("usage", 0)
    mem_limit = stats.get("memory_stats", {}).get("limit", 0)
    return {
        "cpu_percent": cpu_percent,
        "mem_usage": mem_usage,
        "mem_limit": mem_limit,
        "pids": stats.get("pids_stats", {}).get("current"),
    }


def _cpu_percent(stats: dict[str, Any]) -> float | None:
    try:
        cpu = stats["cpu_stats"]
        precpu = stats["precpu_stats"]
        cpu_delta = cpu["cpu_usage"]["total_usage"] - precpu["cpu_usage"]["total_usage"]
        system_delta = cpu["system_cpu_usage"] - precpu["system_cpu_usage"]
        online = cpu.get("online_cpus") or len(cpu["cpu_usage"].get("percpu_usage") or []) or 1
        if system_delta > 0 and cpu_delta >= 0:
            return round(cpu_delta / system_delta * online * 100, 1)
    except (KeyError, TypeError):
        pass
    return None


def remove_instance(client: Any, name: str, delete_volume: bool) -> None:
    container = get_container(client, name)
    volume = f"{name}-root"
    container.remove(force=True)
    if delete_volume:
        try:
            client.volumes.get(volume).remove(force=True)
        except Exception:
            pass


def stream_backup(client: Any, source: str) -> Iterator[bytes]:
    is_path = "/" in source
    return client.containers.run(
        "alpine",
        ["tar", "-C", "/source", "-czf", "-", "."],
        volumes={source: {"bind": "/source", "mode": "ro,z" if is_path else "ro"}},
        detach=False,
        stream=True,
        stdout=True,
        stderr=False,
        remove=True,
    )
