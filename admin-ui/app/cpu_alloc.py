"""Pin instances to whole physical cores (SMT siblings together)."""

from __future__ import annotations

import math
import os
import re
from pathlib import Path


def _parse_cpu_list(text: str) -> list[int]:
    cpus: list[int] = []
    for part in text.strip().split(","):
        if not part:
            continue
        if "-" in part:
            lo, hi = part.split("-", 1)
            cpus.extend(range(int(lo), int(hi) + 1))
        else:
            cpus.append(int(part))
    return sorted(cpus)


def format_cpuset(cpus: list[int]) -> str:
    return ",".join(str(c) for c in sorted(cpus))


def read_topology(sysfs_root: str | Path = "/sys/devices/system/cpu") -> list[list[int]]:
    # Fall back to one CPU per core when topology files are missing.
    root = Path(sysfs_root)
    groups: dict[tuple[int, ...], None] = {}
    cpu_dirs = sorted(
        (d for d in root.glob("cpu[0-9]*") if re.fullmatch(r"cpu\d+", d.name)),
        key=lambda d: int(d.name[3:]),
    )
    if not cpu_dirs:
        count = os.cpu_count() or 1
        return [[i] for i in range(count)]

    for d in cpu_dirs:
        cpu = int(d.name[3:])
        siblings_file = d / "topology" / "thread_siblings_list"
        try:
            siblings = tuple(_parse_cpu_list(siblings_file.read_text()))
        except (OSError, ValueError):
            siblings = (cpu,)
        groups.setdefault(siblings, None)
    cores = [list(g) for g in groups]
    cores.sort(key=lambda g: g[0])
    return cores


def allocate_cpuset(
    cores: list[list[int]], used_cpusets: list[str], n_cpus: int
) -> str:
    # Prefer free cores, then least-pinned ones when over-committed.
    if n_cpus <= 0 or not cores:
        return ""
    per_core = min(len(c) for c in cores)
    need = max(1, math.ceil(n_cpus / per_core))

    used_sets = [set(_parse_cpu_list(u)) for u in used_cpusets if u]

    def usage(core: list[int]) -> int:
        return sum(1 for s in used_sets if s & set(core))

    free = [c for c in cores if usage(c) == 0]
    if len(free) >= need:
        chosen = free[:need]
    else:
        chosen = sorted(cores, key=usage)[:need]
    return format_cpuset([cpu for core in chosen for cpu in core])


def used_cpusets(records) -> list[str]:
    return [r.cpuset for r in records if getattr(r, "cpuset", "")]
