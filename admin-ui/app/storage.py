"""Loop-backed ext4 storage quotas, bind-mounted into containers as /root.

Tests inject a fake `runner` to avoid touching host mounts.
"""

from __future__ import annotations

import os
import re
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
    size = size.strip()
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
    return name.replace("-", "\\x2d")


def _unit_name(name: str) -> str:
    # systemd requires mount unit names to match escaped Where= (/srv/dvps/<name>)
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
    out = _run(["losetup", "-j", str(img)], runner)
    if not out.strip():
        raise StorageError(f"No loop device found for {img}. Is it mounted?")
    return out.split(":", 1)[0].strip()


def grow(name: str, new_size: str, base: str = DEFAULT_BASE, runner: Runner | None = None) -> None:
    new_size = parse_size(new_size)
    img = image_path(name, base)
    _run(["truncate", "-s", new_size, str(img)], runner)
    dev = _loop_device(img, runner)
    _run(["losetup", "-c", dev], runner)
    _run(["resize2fs", dev], runner)


def shrink(name: str, new_size: str, base: str = DEFAULT_BASE, runner: Runner | None = None) -> None:
    # Caller must stop the container first; unmounted and remounted here.
    new_size = parse_size(new_size)
    img = image_path(name, base)
    _run(["systemctl", "stop", _unit_name(name)], runner)
    _run(["e2fsck", "-f", "-y", str(img)], runner)
    _run(["resize2fs", str(img), new_size], runner)
    _run(["truncate", "-s", new_size, str(img)], runner)
    _run(["systemctl", "start", _unit_name(name)], runner)


def remove(name: str, base: str = DEFAULT_BASE, runner: Runner | None = None) -> None:
    unit = _unit_name(name)
    if _unit_path(name).exists() or runner is not None:
        _run(["systemctl", "disable", "--now", unit], runner)
        _unit_path(name).unlink(missing_ok=True)
        _run(["systemctl", "daemon-reload"], runner)
    image_path(name, base).unlink(missing_ok=True)
    shutil.rmtree(mount_path(name, base), ignore_errors=True)


def usage(name: str, base: str = DEFAULT_BASE) -> dict[str, int] | None:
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
