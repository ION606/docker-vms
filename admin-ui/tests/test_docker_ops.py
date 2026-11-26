from __future__ import annotations

import pytest

from app import docker_ops
from app.docker_ops import ValidationError

from conftest import FakeDockerClient


def test_validate_name_accepts_valid():
    assert docker_ops.validate_name("alice") == "alice"
    assert docker_ops.validate_name("bob-2") == "bob-2"


@pytest.mark.parametrize("bad", ["", "Alice", "-alice", "a_b", "a" * 40, "alice;rm"])
def test_validate_name_rejects(bad):
    with pytest.raises(ValidationError):
        docker_ops.validate_name(bad)


def test_validate_public_key_accepts():
    key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKx comment@laptop"
    assert docker_ops.validate_public_key(key) == key


def test_validate_public_key_rejects_private():
    with pytest.raises(ValidationError):
        docker_ops.validate_public_key(
            "-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----"
        )


def test_validate_public_key_rejects_garbage():
    with pytest.raises(ValidationError):
        docker_ops.validate_public_key("not a key")


def test_validate_memory():
    assert docker_ops.validate_memory("1G") == "1g"
    assert docker_ops.validate_memory("512m") == "512m"
    with pytest.raises(ValidationError):
        docker_ops.validate_memory("lots")


def test_allocate_port_skips_used():
    client = FakeDockerClient()
    client.add_container("alice", port=2201)
    client.add_container("other", port=2203)
    port = docker_ops.allocate_port(client, {2202}, 2201, 2299)
    assert port == 2204


def test_allocate_port_exhausted():
    client = FakeDockerClient()
    client.add_container("a", port=2201)
    with pytest.raises(ValidationError):
        docker_ops.allocate_port(client, set(), 2201, 2201)


def test_create_instance_uses_readme_spec():
    client = FakeDockerClient()
    docker_ops.create_instance(
        client,
        image="dvps:local",
        name="alice",
        port=2201,
        public_key="ssh-ed25519 AAAA x",
        memory="1g",
        cpus=2.0,
        pids_limit=1024,
        runtime="kata",
        security_opt="label=type:container_kvm_t",
        user_name="alice",
        hide_devices=False,
    )
    image, _, kwargs = client.run_calls[0]
    assert image == "dvps:local"
    assert kwargs["name"] == "alice"
    assert kwargs["runtime"] == "kata"
    assert kwargs["security_opt"] == ["label=type:container_kvm_t"]
    assert kwargs["ports"] == {"22/tcp": 2201}
    assert kwargs["volumes"] == {"alice-root": {"bind": "/root", "mode": "rw"}}
    assert kwargs["mem_limit"] == "1g"
    assert kwargs["cpu_quota"] == 200_000
    assert kwargs["cpu_period"] == 100_000
    assert "nano_cpus" not in kwargs
    assert kwargs["pids_limit"] == 1024
    assert kwargs["restart_policy"] == {"Name": "unless-stopped"}
    assert kwargs["labels"]["vms.admin/managed"] == "true"
    assert "alice-root" in client._volumes


def test_lxcfs_volumes(tmp_path):
    # no lxcfs on host -> no mounts
    assert docker_ops.lxcfs_volumes(tmp_path / "nope") == {}
    # lxcfs present -> read-only /proc masks
    proc = tmp_path / "proc"
    proc.mkdir()
    (proc / "meminfo").write_text("MemTotal: 1048576 kB\n")
    (proc / "cpuinfo").write_text("processor\t: 0\n")
    vols = docker_ops.lxcfs_volumes(proc)
    assert vols[str(proc / "meminfo")] == {"bind": "/proc/meminfo", "mode": "ro"}
    assert vols[str(proc / "cpuinfo")] == {"bind": "/proc/cpuinfo", "mode": "ro"}
    assert len(vols) == 2  # only files that exist


def test_create_instance_with_lxcfs(tmp_path):
    client = FakeDockerClient()
    docker_ops.create_instance(
        client,
        image="dvps:local",
        name="alice",
        port=2201,
        public_key="ssh-ed25519 AAAA x",
        memory="1g",
        cpus=2.0,
        pids_limit=1024,
        runtime="runc",
        security_opt="",
        user_name="alice",
        hide_devices=False,
        lxcfs=True,
    )
    _, _, kwargs = client.run_calls[0]
    assert kwargs["volumes"]["alice-root"] == {"bind": "/root", "mode": "rw"}
    assert kwargs["security_opt"] is None  # empty security opt becomes None


def test_hide_devices_masks(tmp_path):
    client = FakeDockerClient()
    docker_ops.create_instance(
        client,
        image="dvps:local",
        name="alice",
        port=2201,
        public_key="ssh-ed25519 AAAA x",
        memory="1g",
        cpus=2.0,
        pids_limit=1024,
        runtime="runc",
        security_opt="",
        user_name="alice",
        lxcfs=False,
    )
    _, _, kwargs = client.run_calls[0]
    assert kwargs["tmpfs"] == {"/sys/block": ""}


def test_create_instance_cleans_up_volume_on_failure():
    client = FakeDockerClient()

    def boom(image, command=None, **kwargs):
        raise RuntimeError("unknown or invalid runtime name: kata")

    client.containers.run = boom
    with pytest.raises(RuntimeError):
        docker_ops.create_instance(
            client,
            image="dvps:local",
            name="alice",
            port=2201,
            public_key="ssh-ed25519 AAAA x",
            memory="1g",
            cpus=2.0,
            pids_limit=1024,
            runtime="kata",
            security_opt="label=type:container_kvm_t",
            user_name="alice",
        hide_devices=False,
        )
    assert client._volumes["alice-root"].removed


def test_lifecycle_actions():
    client = FakeDockerClient()
    c = client.add_container("alice", port=2201)
    docker_ops.stop_instance(client, "alice")
    docker_ops.start_instance(client, "alice")
    docker_ops.restart_instance(client, "alice")
    docker_ops.set_restart_policy(client, "alice", False)
    docker_ops.update_limits(client, "alice", "2g", 4.0)
    names = [call[0] for call in c.calls]
    assert names == ["stop", "start", "restart", "update", "update"]
    assert c.calls[0] == ("stop", 30)
    assert c.calls[3] == ("update", {"restart_policy": {"Name": "no"}})
    assert c.calls[4] == (
        "update",
        {
            "mem_limit": 2 << 30,
            "memswap_limit": 2 * (2 << 30),
            "cpu_period": 100_000,
            "cpu_quota": 400_000,
        },
    )


def test_replace_key_passes_key_as_argv_not_shell():
    client = FakeDockerClient()
    c = client.add_container("alice")
    key = "ssh-ed25519 AAAA; rm -rf / # comment"
    docker_ops.replace_key(client, "alice", key)
    cmd = c.exec_calls[0]
    assert cmd[0] == "/bin/sh"
    assert cmd[-1] == key  # key is a positional arg, never interpolated into the script


def test_remove_instance_with_volume():
    client = FakeDockerClient()
    c = client.add_container("alice")
    docker_ops.remove_instance(client, "alice", delete_volume=True)
    assert ("remove", True) in c.calls
    assert client._volumes["alice-root"].removed


def test_remove_instance_keeps_volume():
    client = FakeDockerClient()
    client.add_container("alice")
    docker_ops.remove_instance(client, "alice", delete_volume=False)
    assert not client._volumes["alice-root"].removed


def test_container_info_mapping():
    client = FakeDockerClient()
    client.add_container(
        "alice",
        port=2201,
        labels={"vms.admin/managed": "true", "vms.admin/user": "alice"},
    )
    infos = docker_ops.list_containers(client, "dvps:local")
    assert len(infos) == 1
    info = infos[0]
    assert info.name == "alice"
    assert info.port == 2201
    assert info.memory == "1g"
    assert info.cpus == 2.0
    assert info.managed
    assert info.owner == "alice"
    assert info.volume == "alice-root"


def test_stats_and_logs():
    client = FakeDockerClient()
    client.add_container("alice", port=2201)
    stats = docker_ops.container_stats(client, "alice")
    assert stats["cpu_percent"] == 20.0
    assert stats["mem_usage"] == 100 * 1024 * 1024
    assert docker_ops.tail_logs(client, "alice") == "line1\nline2\n"


def test_stats_none_when_stopped():
    client = FakeDockerClient()
    client.add_container("alice", status="exited")
    assert docker_ops.container_stats(client, "alice") is None
