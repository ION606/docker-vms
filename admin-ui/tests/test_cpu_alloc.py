from __future__ import annotations

from app import cpu_alloc


def test_parse_cpu_list():
    assert cpu_alloc._parse_cpu_list("0-3,32,34-35") == [0, 1, 2, 3, 32, 34, 35]
    assert cpu_alloc._parse_cpu_list("5") == [5]


def _fake_topology(root, cores):
    """cores: list of sibling lists, e.g. [[0,4],[1,5],[2,6],[3,7]]"""
    for siblings in cores:
        for cpu in siblings:
            topo = root / f"cpu{cpu}" / "topology"
            topo.mkdir(parents=True)
            (topo / "thread_siblings_list").write_text(",".join(map(str, siblings)))


def test_read_topology_groups_siblings(tmp_path):
    _fake_topology(tmp_path, [[0, 4], [1, 5], [2, 6], [3, 7]])
    cores = cpu_alloc.read_topology(tmp_path)
    assert cores == [[0, 4], [1, 5], [2, 6], [3, 7]]


def test_read_topology_no_smt(tmp_path):
    _fake_topology(tmp_path, [[0], [1]])
    assert cpu_alloc.read_topology(tmp_path) == [[0], [1]]


def test_read_topology_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(cpu_alloc.os, "cpu_count", lambda: 4)
    assert cpu_alloc.read_topology(tmp_path / "missing") == [[0], [1], [2], [3]]


def test_allocate_prefers_free_cores():
    cores = [[0, 4], [1, 5], [2, 6], [3, 7]]
    first = cpu_alloc.allocate_cpuset(cores, [], 2)
    assert first == "0,4"
    # 2 cpus = one SMT core pair; second instance gets the next free core
    second = cpu_alloc.allocate_cpuset(cores, [first], 2)
    assert second == "1,5"


def test_allocate_multiple_cores():
    cores = [[0, 4], [1, 5], [2, 6], [3, 7]]
    assert cpu_alloc.allocate_cpuset(cores, [], 4) == "0,1,4,5"


def test_allocate_overcommit_shares_least_used():
    cores = [[0, 4], [1, 5]]
    # both cores used once; a third request shares
    result = cpu_alloc.allocate_cpuset(cores, ["0,4", "1,5"], 2)
    assert result in ("0,4", "1,5")
    # usage 2 vs 0: the free one is picked
    result = cpu_alloc.allocate_cpuset(cores, ["0,4", "0,4", "1,5"], 2)
    assert result == "1,5"


def test_allocate_edge_cases():
    assert cpu_alloc.allocate_cpuset([], [], 2) == ""
    assert cpu_alloc.allocate_cpuset([[0]], [], 0) == ""
    # request exceeding the host clamps to everything
    assert cpu_alloc.allocate_cpuset([[0], [1]], [], 99) == "0,1"


def test_used_cpusets():
    class R:
        def __init__(self, cpuset):
            self.cpuset = cpuset

    records = [R("0,4"), R(""), R("1,5")]
    assert cpu_alloc.used_cpusets(records) == ["0,4", "1,5"]
