from __future__ import annotations

import stat

from app import router as ssh_router

from conftest import authed_csrf, login

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKx friend@laptop"


def test_write_route_layout_and_perms(tmp_path):
    ssh_router.write_route(tmp_path, "alice", 2201, KEY)
    d = tmp_path / "alice"
    assert (d / "sshpiper_upstream").read_text() == "root@127.0.0.1:2201\n"
    assert (d / "authorized_keys").read_text() == KEY + "\n"
    assert (d / "id_rsa").exists()
    for f in ["sshpiper_upstream", "authorized_keys", "id_rsa"]:
        mode = stat.S_IMODE((d / f).stat().st_mode)
        assert mode & 0o077 == 0, f"{f} is group/other accessible"
    assert stat.S_IMODE(d.stat().st_mode) & 0o077 == 0


def test_write_route_password_only(tmp_path):
    ssh_router.write_route(tmp_path, "alice", 2201, "")
    d = tmp_path / "alice"
    assert (d / "sshpiper_upstream").exists()
    assert not (d / "authorized_keys").exists()
    assert not (d / "id_rsa").exists()


def test_mapping_key_stable_and_valid(tmp_path):
    pub1 = ssh_router.mapping_public_key(tmp_path)
    pub2 = ssh_router.mapping_public_key(tmp_path)
    assert pub1 == pub2
    assert pub1.startswith("ssh-rsa ")


def test_remove_route(tmp_path):
    ssh_router.write_route(tmp_path, "alice", 2201, KEY)
    ssh_router.remove_route(tmp_path, "alice")
    assert not (tmp_path / "alice").exists()
    ssh_router.remove_route(tmp_path, "alice")  # idempotent


def _router_settings(settings, tmp_path):
    from dataclasses import replace

    return replace(
        settings,
        router_enabled=True,
        router_dir=str(tmp_path / "routes"),
        router_host="vps.example.com",
        router_port=2222,
    )


def test_instance_create_writes_route_and_mapping_key(client, fake_docker, tmp_path):
    from app.main import create_app
    from fastapi.testclient import TestClient

    settings = _router_settings(client.app.state.settings, tmp_path)
    client = TestClient(create_app(settings=settings, docker_client=fake_docker),
                        follow_redirects=False)
    login(client)
    token = authed_csrf(client)
    client.post("/users/create", data={"name": "alice", "public_key": KEY, "csrf": token})
    client.post("/instances/create", data={"user_id": "1", "csrf": token})

    # container authorized_keys = friend key + mapping key
    _, _, kwargs = fake_docker.run_calls[0]
    env_key = kwargs["environment"]["SSH_PUBLIC_KEY"]
    lines = env_key.split("\n")
    assert lines[0] == KEY
    assert lines[1].startswith("ssh-rsa ")

    # route entry exists
    d = tmp_path / "routes" / "alice"
    assert (d / "sshpiper_upstream").read_text() == "root@127.0.0.1:2201\n"
    assert (d / "authorized_keys").read_text() == KEY + "\n"

    # instance page shows the router command
    page = client.get("/instances/alice")
    assert "ssh alice@vps.example.com -p 2222" in page.text

    # remove instance -> route entry gone
    client.post(
        "/instances/alice/remove",
        data={"confirm": "alice", "csrf": authed_csrf(client)},
    )
    assert not d.exists()


def test_add_key_updates_router_files(client, fake_docker, tmp_path):
    client = _router_client(client, fake_docker, tmp_path)
    login(client)
    token = authed_csrf(client)
    client.post("/users/create", data={"name": "alice", "public_key": KEY, "csrf": token})
    client.post("/instances/create", data={"user_id": "1", "csrf": token})

    new_key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINew new@laptop"
    client.post(
        "/users/alice/keys/add",
        data={"public_key": new_key, "key_name": "new", "csrf": authed_csrf(client)},
    )
    d = tmp_path / "routes" / "alice"
    route_keys = (d / "authorized_keys").read_text().splitlines()
    assert route_keys == [KEY, new_key]
    # container authorized_keys: both user keys + mapping key
    container = fake_docker._containers["alice"]
    parts = container.exec_calls[-1][-1].split("\n")
    assert parts[0] == KEY
    assert parts[1] == new_key
    assert parts[2].startswith("ssh-rsa ")


def test_remove_key_updates_router_files(client, fake_docker, tmp_path):
    client = _router_client(client, fake_docker, tmp_path)
    login(client)
    token = authed_csrf(client)
    client.post("/users/create", data={"name": "alice", "public_key": KEY, "csrf": token})
    client.post("/instances/create", data={"user_id": "1", "csrf": token})

    new_key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINew new@laptop"
    client.post(
        "/users/alice/keys/add",
        data={"public_key": new_key, "key_name": "new", "csrf": authed_csrf(client)},
    )
    client.post(
        "/users/alice/keys/1/remove", data={"csrf": authed_csrf(client)}
    )
    d = tmp_path / "routes" / "alice"
    assert (d / "authorized_keys").read_text() == new_key + "\n"


def _router_client(client, fake_docker, tmp_path):
    from app.main import create_app
    from fastapi.testclient import TestClient

    settings = _router_settings(client.app.state.settings, tmp_path)
    return TestClient(create_app(settings=settings, docker_client=fake_docker),
                      follow_redirects=False)


def test_password_user_with_keys_keeps_key_route(client, fake_docker, tmp_path):
    client = _router_client(client, fake_docker, tmp_path)
    login(client)
    token = authed_csrf(client)
    client.post(
        "/users/create",
        data={"name": "bob", "public_key": KEY, "password": "hunter2hunter2",
              "csrf": token},
    )
    client.post("/instances/create", data={"user_id": "1", "csrf": token})

    d = tmp_path / "routes" / "bob"
    # password + keys coexist: route keeps the key material so key auth
    # works through the router (tried first), password passthrough alongside
    assert (d / "sshpiper_upstream").exists()
    assert (d / "authorized_keys").read_text() == KEY + "\n"
    assert (d / "id_rsa").exists()


def test_password_user_without_keys_gets_password_only_route(client, fake_docker, tmp_path):
    client = _router_client(client, fake_docker, tmp_path)
    login(client)
    token = authed_csrf(client)
    client.post(
        "/users/create",
        data={"name": "bob", "password": "hunter2hunter2", "csrf": token},
    )
    client.post("/instances/create", data={"user_id": "1", "csrf": token})

    d = tmp_path / "routes" / "bob"
    assert (d / "sshpiper_upstream").exists()
    assert not (d / "authorized_keys").exists()
    assert not (d / "id_rsa").exists()


def test_startup_reconcile_restores_stale_routes(client, fake_docker, tmp_path):
    from app import db, sync as db_sync

    client = _router_client(client, fake_docker, tmp_path)
    login(client)
    token = authed_csrf(client)
    client.post(
        "/users/create",
        data={"name": "bob", "public_key": KEY, "password": "hunter2hunter2",
              "csrf": token},
    )
    client.post("/instances/create", data={"user_id": "1", "csrf": token})

    d = tmp_path / "routes" / "bob"
    # simulate a stale pre-update password-mode route (key material stripped)
    (d / "authorized_keys").unlink()
    (d / "id_rsa").unlink()

    conn = db.connect(client.app.state.settings.db_path)
    try:
        db_sync.sync_all_routes(conn, client.app.state.settings)
    finally:
        conn.close()

    assert (d / "authorized_keys").read_text() == KEY + "\n"
    assert (d / "id_rsa").exists()


def test_set_and_clear_password_keeps_router_keys(client, fake_docker, tmp_path):
    client = _router_client(client, fake_docker, tmp_path)
    login(client)
    token = authed_csrf(client)
    client.post("/users/create", data={"name": "bob", "public_key": KEY, "csrf": token})
    client.post("/instances/create", data={"user_id": "1", "csrf": token})

    d = tmp_path / "routes" / "bob"
    assert (d / "authorized_keys").exists()  # starts in key mode

    client.post(
        "/users/bob/set-password",
        data={"password": "hunter2hunter2", "csrf": authed_csrf(client)},
    )
    # password no longer strips the route's key material
    assert (d / "authorized_keys").read_text() == KEY + "\n"
    assert (d / "id_rsa").exists()

    client.post("/users/bob/clear-password", data={"csrf": authed_csrf(client)})
    assert (d / "authorized_keys").read_text() == KEY + "\n"  # keys untouched
