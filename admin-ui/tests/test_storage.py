from __future__ import annotations

import pytest

from app import storage
from app.storage import StorageError


@pytest.fixture(autouse=True)
def _unit_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "UNIT_DIR", tmp_path / "units")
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
    assert any("enable --now dvps-storage-alice.mount" in c for c in cmds)
    assert (tmp_path / "volumes" / "alice.img").exists()
    assert (tmp_path / "mounts" / "alice").is_dir()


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
    assert cmds[0] == "systemctl stop dvps-storage-alice.mount"
    assert any("e2fsck -f -y" in c for c in cmds)
    assert any(c.startswith("resize2fs") and "5G" in c for c in cmds)
    assert cmds[-1] == "systemctl start dvps-storage-alice.mount"


def test_remove_cleans_everything(tmp_path):
    runner = FakeRunner()
    storage.create("alice", "5g", base=str(tmp_path), runner=runner)
    storage.remove("alice", base=str(tmp_path), runner=runner)
    assert not (tmp_path / "volumes" / "alice.img").exists()
    assert not (tmp_path / "mounts" / "alice").exists()
    cmds = runner.commands()
    assert any("disable --now dvps-storage-alice.mount" in c for c in cmds)


def test_usage(tmp_path):
    mnt = tmp_path / "mounts" / "alice"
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
