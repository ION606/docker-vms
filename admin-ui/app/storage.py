"""Loop-backed ext4 storage quotas for instances.

Each quota-managed instance gets a sparse ext4 image, loop-mounted on the
host and bind-mounted into the container as /root. Guests see a real
fixed-size filesystem (df reports the quota; writes fail at the limit).

All host mutations run as the panel's root process via subprocess. Tests
inject a fake `runner`.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Callable

DEFAULT_BASE = "/var/lib/dvps-admin"
MOUNT_ROOT = Path("/srv/dvps")
UNIT_DIR = Path("/etc/systemd/system")

Runner = Callable[[list[str]], str]


class StorageError(RuntimeError):
    pass


def _run_default(cmd: list[str]) -> str:
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise StorageError(f"{' '.join(cmd)}: {result.stderr.strip() or result.stdout.strip()}")
    return result.stdout


def _run(cmd: list[str], runner: Runner | None) -> str:
    return (runner or _run_default)(cmd)


def parse_size(size: str) -> str:
    """Normalize '5g' / '512m' / '2048' to an uppercase GNU suffix form."""
    size = size.strip()
    import re

    if not re.match(r"^\d+[bkmgBKMG]?$", size):
        raise StorageError(f"Invalid size '{size}'. Use e.g. 512m, 5g.")
    return size.upper()


def size_bytes(size: str) -> int:
    size = parse_size(size)
    mult = {"B": 1, "K": 1 << 10, "M": 1 << 20, "G": 1 << 30}
    if size[-1] in mult:
        return int(size[:-1]) * mult[size[-1]]
    return int(size)


def image_path(name: str, base: str = DEFAULT_BASE) -> Path:
    return Path(base) / "volumes" / f"{name}.img"


def mount_path(name: str, base: str = DEFAULT_BASE) -> Path:
    return MOUNT_ROOT / name


def _escape_name(name: str) -> str:
    # systemd unit name escaping for path components: '-' becomes \x2d
    return name.replace("-", "\\x2d")


def _unit_name(name: str) -> str:
    # Mount units MUST be named after Where= (escaped). Mounts live at
    # /srv/dvps/<name> -> srv-dvps-<name>.mount.
    return f"srv-dvps-{_escape_name(name)}.mount"


def _unit_path(name: str) -> Path:
    return UNIT_DIR / _unit_name(name)


def _write_unit(name: str, base: str) -> None:
    img = image_path(name, base)
    mnt = mount_path(name, base)
    _unit_path(name).write_text(
        "[Unit]\n"
        f"Description=dvps storage for {name}\n\n"
        "[Mount]\n"
        f"What={img}\n"
        f"Where={mnt}\n"
        "Type=ext4\n"
        "Options=loop,noatime\n\n"
        "[Install]\n"
        "WantedBy=local-fs.target\n"
    )


def create(name: str, size: str, base: str = DEFAULT_BASE, runner: Runner | None = None) -> None:
    """Create the sparse image, format ext4, write+enable+start the mount unit."""
    size = parse_size(size)
    img = image_path(name, base)
    mnt = mount_path(name, base)
    if img.exists():
        raise StorageError(f"Storage for '{name}' already exists.")
    img.parent.mkdir(parents=True, exist_ok=True)
    mnt.mkdir(parents=True, exist_ok=True)
    _run(["truncate", "-s", size, str(img)], runner)
    _run(["mkfs.ext4", "-q", "-F", str(img)], runner)
    _write_unit(name, base)
    _run(["systemctl", "daemon-reload"], runner)
    _run(["systemctl", "enable", "--now", _unit_name(name)], runner)


def _loop_device(img: Path, runner: Runner | None) -> str:
    # output like: /dev/loop0: [2049]:12345 (/path/img)
    out = _run(["losetup", "-j", str(img)], runner)
    if not out.strip():
        raise StorageError(f"No loop device found for {img} — is it mounted?")
    return out.split(":", 1)[0].strip()


def grow(name: str, new_size: str, base: str = DEFAULT_BASE, runner: Runner | None = None) -> None:
    """Grow the image and the live filesystem. Container keeps running."""
    new_size = parse_size(new_size)
    img = image_path(name, base)
    _run(["truncate", "-s", new_size, str(img)], runner)
    dev = _loop_device(img, runner)
    _run(["losetup", "-c", dev], runner)
    _run(["resize2fs", dev], runner)


def shrink(name: str, new_size: str, base: str = DEFAULT_BASE, runner: Runner | None = None) -> None:
    """Shrink the filesystem. Caller must have stopped the container first;
    the mount is unmounted during the operation and remounted after."""
    new_size = parse_size(new_size)
    img = image_path(name, base)
    _run(["systemctl", "stop", _unit_name(name)], runner)
    _run(["e2fsck", "-f", "-y", str(img)], runner)
    _run(["resize2fs", str(img), new_size], runner)
    _run(["truncate", "-s", new_size, str(img)], runner)
    _run(["systemctl", "start", _unit_name(name)], runner)


def remove(name: str, base: str = DEFAULT_BASE, runner: Runner | None = None) -> None:
    """Unmount, drop the unit, delete the image. Idempotent."""
    unit = _unit_name(name)
    if _unit_path(name).exists() or runner is not None:
        _run(["systemctl", "disable", "--now", unit], runner)
        _unit_path(name).unlink(missing_ok=True)
        _run(["systemctl", "daemon-reload"], runner)
    image_path(name, base).unlink(missing_ok=True)
    shutil.rmtree(mount_path(name, base), ignore_errors=True)


def usage(name: str, base: str = DEFAULT_BASE) -> dict[str, int] | None:
    """Filesystem usage of the mounted quota, or None if not mounted."""
    mnt = mount_path(name, base)
    try:
        st = os.statvfs(mnt)
    except FileNotFoundError:
        return None
    total = st.f_blocks * st.f_frsize
    free = st.f_bavail * st.f_frsize
    if total == 0:
        return None
    return {"total": total, "used": total - free, "free": free}
