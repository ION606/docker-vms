from __future__ import annotations

import pytest

from app import storage
from app.storage import StorageError


@pytest.fixture(autouse=True)
def _unit_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "UNIT_DIR", tmp_path / "units")
    monkeypatch.setattr(storage, "MOUNT_ROOT", tmp_path / "srv" / "dvps")
    (tmp_path / "units").mkdir()


class FakeRunner:
    def __init__(self):
        self.calls: list[list[str]] = []

    def __call__(self, cmd: list[str]) -> str:
        self.calls.append(cmd)
        if cmd[0] == "truncate":
            from pathlib import Path

            Path(cmd[-1]).parent.mkdir(parents=True, exist_ok=True)
            Path(cmd[-1]).touch()
        if cmd[:2] == ["losetup", "-j"]:
            return "/dev/loop7: []:12345 (fake)\n"
        return ""

    def commands(self) -> list[str]:
        return [" ".join(c) for c in self.calls]


def test_parse_size():
    assert storage.parse_size("5g") == "5G"
    assert storage.parse_size("512m") == "512M"
    assert storage.size_bytes("2g") == 2 << 30
    with pytest.raises(StorageError):
        storage.parse_size("lots")


def test_create_sequence(tmp_path):
    runner = FakeRunner()
    storage.create("alice", "5g", base=str(tmp_path), runner=runner)
    cmds = runner.commands()
    assert cmds[0].startswith("truncate -s 5G ")
    assert any("mkfs.ext4" in c for c in cmds)
    assert any(c == "systemctl daemon-reload" for c in cmds)
    assert any("enable --now srv-dvps-alice.mount" in c for c in cmds)
    assert (tmp_path / "volumes" / "alice.img").exists()
    assert (storage.MOUNT_ROOT / "alice").is_dir()


def test_create_rejects_duplicate(tmp_path):
    runner = FakeRunner()
    storage.create("alice", "5g", base=str(tmp_path), runner=runner)
    with pytest.raises(StorageError):
        storage.create("alice", "5g", base=str(tmp_path), runner=runner)


def test_grow_is_online(tmp_path):
    runner = FakeRunner()
    storage.create("alice", "5g", base=str(tmp_path), runner=runner)
    runner.calls.clear()
    storage.grow("alice", "10g", base=str(tmp_path), runner=runner)
    cmds = runner.commands()
    assert cmds[0].startswith("truncate -s 10G ")
    assert any("losetup -c /dev/loop7" in c for c in cmds)
    assert any("resize2fs /dev/loop7" in c for c in cmds)
    assert not any("stop" in c for c in cmds)  # no container/systemd stop


def test_shrink_sequence(tmp_path):
    runner = FakeRunner()
    storage.create("alice", "10g", base=str(tmp_path), runner=runner)
    runner.calls.clear()
    storage.shrink("alice", "5g", base=str(tmp_path), runner=runner)
    cmds = runner.commands()
    assert cmds[0] == "systemctl stop srv-dvps-alice.mount"
    assert any("e2fsck -f -y" in c for c in cmds)
    assert any(c.startswith("resize2fs") and "5G" in c for c in cmds)
    assert cmds[-1] == "systemctl start srv-dvps-alice.mount"


def test_remove_cleans_everything(tmp_path):
    runner = FakeRunner()
    storage.create("alice", "5g", base=str(tmp_path), runner=runner)
    storage.remove("alice", base=str(tmp_path), runner=runner)
    assert not (tmp_path / "volumes" / "alice.img").exists()
    assert not (storage.MOUNT_ROOT / "alice").exists()
    cmds = runner.commands()
    assert any("disable --now srv-dvps-alice.mount" in c for c in cmds)


def test_unit_name_matches_mount_path(tmp_path):
    # systemd refuses mount units whose name doesn't match Where=
    storage.create("alice-web", "5g", base=str(tmp_path), runner=FakeRunner())
    unit = tmp_path / "units" / "srv-dvps-alice\\x2dweb.mount"
    assert unit.exists()
    content = unit.read_text()
    assert f"Where={storage.MOUNT_ROOT}/alice-web" in content


def test_usage(tmp_path):
    mnt = storage.MOUNT_ROOT / "alice"
    mnt.mkdir(parents=True)
    usage = storage.usage("alice", base=str(tmp_path))
    assert usage is not None
    assert usage["total"] > 0
    assert storage.usage("nonexistent", base=str(tmp_path)) is None


def test_runner_errors_propagate(tmp_path):
    def boom(cmd):
        raise StorageError("simulated failure")

    with pytest.raises(StorageError):
        storage.create("alice", "5g", base=str(tmp_path), runner=boom)
