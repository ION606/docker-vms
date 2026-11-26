from __future__ import annotations

from app import db

from conftest import authed_csrf, login

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKx friend@laptop"


def test_create_user_with_password_only(client):
    login(client)
    token = authed_csrf(client)
    resp = client.post(
        "/users/create",
        data={"name": "bob", "password": "hunter2hunter2", "csrf": token},
    )
    assert resp.status_code == 303
    page = client.get("/users/bob")
    assert page.status_code == 200
    assert "enabled" in page.text  # password status shown on user page


def test_create_user_needs_key_or_password(client):
    login(client)
    token = authed_csrf(client)
    resp = client.post("/users/create", data={"name": "bob", "csrf": token})
    assert resp.status_code == 303
    assert client.get("/users/bob").status_code == 303  # user was not created


def test_short_password_rejected(client):
    login(client)
    token = authed_csrf(client)
    client.post("/users/create", data={"name": "bob", "password": "short", "csrf": token})
    assert client.get("/users/bob").status_code == 303


def test_instance_created_with_password_env(client, fake_docker):
    login(client)
    token = authed_csrf(client)
    client.post(
        "/users/create",
        data={"name": "bob", "password": "correct horse battery staple", "csrf": token},
    )
    client.post("/instances/create", data={"user_id": "1", "csrf": token})
    _, _, kwargs = fake_docker.run_calls[0]
    env = kwargs["environment"]
    assert "SSH_PUBLIC_KEY" not in env
    assert env["SSH_PASSWORD_HASH"].startswith("$6$")


def test_set_password_applies_to_running_instance(client, fake_docker):
    login(client)
    token = authed_csrf(client)
    client.post("/users/create", data={"name": "bob", "public_key": KEY, "csrf": token})
    client.post("/instances/create", data={"user_id": "1", "csrf": token})
    container = fake_docker._containers["bob"]

    resp = client.post(
        "/users/bob/set-password",
        data={"password": "new secret pass", "csrf": token},
    )
    assert resp.status_code == 303
    # usermod -p <hash> root executed in the container
    assert any(cmd[:3] == ["usermod", "-p", cmd[2]] and cmd[3] == "root"
               and cmd[2].startswith("$6$")
               for cmd in container.exec_calls)
    # sshd password fragment written
    assert any("00-dvps-password.conf" in (cmd[2] if len(cmd) > 2 else "")
               for cmd in container.exec_calls if cmd[:2] == ["sh", "-c"])


def test_clear_password_requires_key(client, fake_docker):
    login(client)
    token = authed_csrf(client)
    # password-only user: clearing must be refused
    client.post(
        "/users/create",
        data={"name": "bob", "password": "hunter2hunter2", "csrf": token},
    )
    resp = client.post("/users/bob/clear-password", data={"csrf": token})
    assert resp.status_code == 303
    page = client.get("/users/bob")
    assert "enabled" in page.text  # still has password


def test_clear_password_locks_account(client, fake_docker):
    login(client)
    token = authed_csrf(client)
    client.post(
        "/users/create",
        data={"name": "bob", "public_key": KEY, "password": "hunter2hunter2",
              "csrf": token},
    )
    client.post("/instances/create", data={"user_id": "1", "csrf": token})
    container = fake_docker._containers["bob"]

    client.post("/users/bob/clear-password", data={"csrf": token})
    assert any(cmd == ["usermod", "-p", "!", "root"] for cmd in container.exec_calls)
    page = client.get("/users/bob")
    assert "disabled" in page.text


def test_password_hash_never_shown(client):
    login(client)
    token = authed_csrf(client)
    client.post(
        "/users/create",
        data={"name": "bob", "password": "hunter2hunter2", "csrf": token},
    )
    for path in ["/", "/users/bob"]:
        page = client.get(path)
        assert "$6$" not in page.text
        assert "hunter2hunter2" not in page.text


def test_db_migration_adds_password_column(tmp_path):
    import sqlite3 as s3
    from app import db as dbmod

    path = tmp_path / "old.db"
    raw = s3.connect(str(path))
    raw.execute(
        "CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL"
        " UNIQUE, public_key TEXT NOT NULL, notes TEXT NOT NULL DEFAULT '',"
        " created_at TEXT NOT NULL)"
    )
    raw.execute(
        "INSERT INTO users (name, public_key, notes, created_at)"
        " VALUES ('alice', 'k', '', 'now')"
    )
    raw.commit()
    raw.close()

    conn = dbmod.connect(str(path))
    user = dbmod.get_user_by_name(conn, "alice")
    assert user.password_hash == ""
    dbmod.set_user_password(conn, user.id, "$6$xyz")
    assert dbmod.get_user_by_name(conn, "alice").password_hash == "$6$xyz"
    conn.close()
