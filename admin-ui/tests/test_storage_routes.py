from __future__ import annotations

from dataclasses import replace

import pytest

from app import storage

from conftest import authed_csrf, login

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKx friend@laptop"


@pytest.fixture
def storage_client(client, fake_docker, tmp_path, monkeypatch):
    from app.main import create_app
    from fastapi.testclient import TestClient

    monkeypatch.setattr(storage, "UNIT_DIR", tmp_path / "units")
    (tmp_path / "units").mkdir()
    mount_dir = tmp_path / "srv" / "dvps"
    monkeypatch.setattr(storage, "MOUNT_ROOT", mount_dir)
    settings = replace(
        client.app.state.settings,
        storage_quota=True,
        storage_default="5g",
        storage_dir=str(tmp_path / "storage"),
    )
    app = create_app(settings=settings, docker_client=fake_docker)
    calls = []

    def _runner(cmd):
        calls.append(" ".join(cmd))
        if cmd[0] == "truncate":
            from pathlib import Path

            Path(cmd[-1]).parent.mkdir(parents=True, exist_ok=True)
            Path(cmd[-1]).touch()
        if cmd[:2] == ["losetup", "-j"]:
            return "/dev/loop7: []:1 (fake)\n"
        return ""

    app.state.storage_runner = _runner
    c = TestClient(app, follow_redirects=False)
    c.runner_calls = calls
    c.storage_dir = tmp_path / "storage"
    c.mount_dir = mount_dir
    return c


def _mk_instance(client, key=KEY, storage_field=""):
    login(client)
    token = authed_csrf(client)
    data = {"name": "alice", "public_key": key, "csrf": token}
    client.post("/users/create", data=data)
    create_data = {"user_id": "1", "csrf": token}
    if storage_field:
        create_data["storage"] = storage_field
    client.post("/instances/create", data=create_data)
    return token


def test_create_with_quota_uses_bind_mount(storage_client, fake_docker):
    _mk_instance(storage_client, storage_field="2g")
    _, _, kwargs = fake_docker.run_calls[0]
    bind = storage_client.mount_dir / "alice"
    assert kwargs["volumes"][str(bind)] == {"bind": "/root", "mode": "rw,z"}
    assert not any(
        k == "alice-root" for k in kwargs["volumes"]
    )  # no named volume
    assert any("mkfs.ext4" in c for c in storage_client.runner_calls)
    # instance page shows the quota section
    page = storage_client.get("/instances/alice")
    assert "Storage quota" in page.text
    assert "2G" in page.text


def test_grow_is_online(storage_client, fake_docker):
    _mk_instance(storage_client, storage_field="2g")
    container = fake_docker._containers["alice"]
    storage_client.post(
        "/instances/alice/storage",
        data={"size": "4g", "csrf": authed_csrf(storage_client)},
    )
    assert not any(c[0] == "stop" for c in container.calls)  # never stopped
    assert any("resize2fs" in c for c in storage_client.runner_calls)


def test_shrink_stops_container(storage_client, fake_docker):
    _mk_instance(storage_client, storage_field="4g")
    container = fake_docker._containers["alice"]
    storage_client.post(
        "/instances/alice/storage",
        data={"size": "2g", "csrf": authed_csrf(storage_client)},
    )
    names = [c[0] for c in container.calls]
    assert "stop" in names and "start" in names
    assert names.index("stop") < names.index("start")
    assert any("e2fsck" in c for c in storage_client.runner_calls)


def test_resize_rejected_without_quota(storage_client, fake_docker):
    login(storage_client)
    token = authed_csrf(storage_client)
    storage_client.post("/users/create", data={"name": "bob", "public_key": KEY, "csrf": token})
    # create with quota disabled via empty storage field override not possible;
    # legacy instances simply have no storage record — simulate by direct db edit
    storage_client.post("/instances/create", data={"user_id": "1", "csrf": token})
    import sqlite3

    from app import db as dbmod

    conn = dbmod.connect(storage_client.app.state.settings.db_path)
    dbmod.update_instance_storage(conn, "bob", "")
    conn.close()
    resp = storage_client.post(
        "/instances/bob/storage", data={"size": "9g", "csrf": authed_csrf(storage_client)}
    )
    assert resp.status_code == 303
    assert not any("resize2fs" in c for c in storage_client.runner_calls)


def test_remove_with_volume_cleans_storage(storage_client, fake_docker):
    _mk_instance(storage_client, storage_field="2g")
    storage_client.post(
        "/instances/alice/remove",
        data={"confirm": "alice", "delete_volume": "on",
              "csrf": authed_csrf(storage_client)},
    )
    assert not (storage_client.storage_dir / "volumes" / "alice.img").exists()
    assert any(
        "disable --now srv-dvps-alice.mount" in c
        for c in storage_client.runner_calls
    )


def test_remove_without_volume_keeps_image(storage_client, fake_docker):
    _mk_instance(storage_client, storage_field="2g")
    storage_client.post(
        "/instances/alice/remove",
        data={"confirm": "alice", "csrf": authed_csrf(storage_client)},
    )
    assert (storage_client.storage_dir / "volumes" / "alice.img").exists()


def test_backup_uses_mount_path(storage_client, fake_docker):
    _mk_instance(storage_client, storage_field="2g")
    resp = storage_client.get("/instances/alice/backup")
    assert resp.status_code == 200
    _, _, kwargs = fake_docker.run_calls[-1]
    source = next(iter(kwargs["volumes"]))
    assert str(storage_client.mount_dir / "alice") == source
    assert kwargs["volumes"][source]["mode"] == "ro,z"
