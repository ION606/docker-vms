from __future__ import annotations

import re

from conftest import authed_csrf, extract_csrf, login

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKx friend@laptop"
KEY2 = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAISecond second@phone"
WEB_PW = "webpass123"


def _make_user_with_web_access(client, name="alice", key=KEY, password=""):
    """Admin creates a user (+ instance) and sets their web password."""
    login(client)
    token = authed_csrf(client)
    data = {"name": name, "csrf": token}
    if key:
        data["public_key"] = key
    if password:
        data["password"] = password
    client.post("/users/create", data=data)
    client.post("/instances/create", data={"user_id": "1", "csrf": authed_csrf(client)})
    client.post(
        f"/users/{name}/set-web-password",
        data={"password": WEB_PW, "csrf": authed_csrf(client)},
    )
    client.post("/logout", data={"csrf": authed_csrf(client)})


def user_login(client, name="alice", password=WEB_PW):
    resp = client.get("/u/login")
    token = extract_csrf(resp.text)
    resp = client.post("/u/login", data={"name": name, "password": password, "csrf": token})
    assert resp.status_code == 303, resp.text
    return token


def user_csrf(client):
    resp = client.get("/u/")
    assert resp.status_code == 200, resp.text
    return extract_csrf(resp.text)


def test_user_routes_require_login(client):
    for path in ["/u/", "/u/keys/add", "/u/requests"]:
        resp = client.get(path) if path == "/u/" else client.post(path, data={})
        assert resp.status_code in (303, 403), path


def test_user_dashboard_has_logout_button(client, fake_docker):
    _make_user_with_web_access(client)
    user_login(client)
    page = client.get("/u/")
    assert 'action="/u/logout"' in page.text
    # the admin logout form must not leak into the user dashboard
    assert 'action="/logout"' not in page.text


def test_user_login_page_has_no_logout_button(client, fake_docker):
    page = client.get("/u/login")
    assert "Log out" not in page.text


def test_user_login_and_logout(client, fake_docker):
    _make_user_with_web_access(client)
    resp = client.post("/u/login", data={"name": "alice", "password": "wrong", "csrf": extract_csrf(client.get("/u/login").text)})
    assert resp.headers["location"] == "/u/login"
    user_login(client)
    page = client.get("/u/")
    assert page.status_code == 200
    assert "Hi, alice" in page.text
    token = user_csrf(client)
    client.post("/u/logout", data={"csrf": token})
    assert client.get("/u/").status_code == 303


def test_user_session_redirected_to_own_dashboard(client, fake_docker):
    _make_user_with_web_access(client)
    user_login(client)
    assert client.get("/").status_code == 303
    assert client.get("/").headers["location"] == "/u/"


def test_web_access_enabled_by_default(client):
    login(client)
    token = authed_csrf(client)
    client.post("/users/create", data={"name": "bob", "public_key": KEY, "csrf": token})
    # a temporary web password is generated and shown once in the flash
    match = re.search(
        r"Temporary web password for &#39;bob&#39;: (\S+?)\.", client.get("/").text
    )
    assert match
    temp_pw = match.group(1)
    client.post("/logout", data={"csrf": authed_csrf(client)})
    resp = client.post(
        "/u/login",
        data={"name": "bob", "password": "anything1", "csrf": extract_csrf(client.get("/u/login").text)},
    )
    assert resp.headers["location"] == "/u/login"
    resp = client.post(
        "/u/login",
        data={"name": "bob", "password": temp_pw, "csrf": extract_csrf(client.get("/u/login").text)},
    )
    # auto-generated passwords force a change on first login
    assert resp.headers["location"] == "/u/force-password"


def test_update_email(client, fake_docker):
    _make_user_with_web_access(client)
    user_login(client)
    client.post("/u/email", data={"email": "alice@example.com", "csrf": user_csrf(client)})
    assert "alice@example.com" in client.get("/u/").text


def test_change_web_password(client, fake_docker):
    _make_user_with_web_access(client)
    user_login(client)
    client.post(
        "/u/password",
        data={"password": "short", "confirm": "short", "csrf": user_csrf(client)},
    )
    client.post(
        "/u/password",
        data={"password": "newpassword1", "confirm": "different1", "csrf": user_csrf(client)},
    )
    client.post(
        "/u/password",
        data={"password": "newpassword1", "confirm": "newpassword1", "csrf": user_csrf(client)},
    )
    client.post("/u/logout", data={"csrf": user_csrf(client)})
    # old password no longer works, new one does
    resp = client.post(
        "/u/login",
        data={"name": "alice", "password": WEB_PW, "csrf": extract_csrf(client.get("/u/login").text)},
    )
    assert resp.headers["location"] == "/u/login"
    user_login(client, password="newpassword1")
    assert client.get("/u/").status_code == 200


def test_ssh_password_set_applies_to_instance(client, fake_docker):
    _make_user_with_web_access(client)
    user_login(client)
    client.post(
        "/u/ssh-password",
        data={"password": "sshpass123", "csrf": user_csrf(client)},
    )
    container = fake_docker._containers["alice"]
    assert any(
        cmd[:2] == ["usermod", "-p"] and cmd[2].startswith("$6$")
        for cmd in container.exec_calls
    )
    assert "set" in client.get("/u/").text


def test_ssh_password_clear_requires_key(client, fake_docker):
    _make_user_with_web_access(client, key="", password="sshpass123")
    user_login(client)
    # password-only user: cannot clear (would lock out)
    client.post("/u/ssh-password/clear", data={"csrf": user_csrf(client)})
    assert "locked out" in client.get("/u/").text


def test_user_key_add_remove_and_last_key_protection(client, fake_docker):
    _make_user_with_web_access(client)
    user_login(client)
    container = fake_docker._containers["alice"]

    client.post(
        "/u/keys/add",
        data={"public_key": KEY2, "name": "phone", "csrf": user_csrf(client)},
    )
    assert any(KEY2 in call[-1] for call in container.exec_calls)
    assert "phone" in client.get("/u/").text

    # cannot remove down to zero keys without a password
    client.post("/u/keys/1/remove", data={"csrf": user_csrf(client)})
    client.post("/u/keys/2/remove", data={"csrf": user_csrf(client)})
    page = client.get("/u/")
    assert "last key" in page.text
    assert KEY2[:40] in page.text  # the second key survived


def test_request_flow_and_admin_queue(client, fake_docker):
    _make_user_with_web_access(client)
    user_login(client)
    client.post(
        "/u/requests",
        data={"kind": "memory", "instance": "alice", "csrf": user_csrf(client)},
    )
    client.post(
        "/u/requests", data={"kind": "new_vm", "csrf": user_csrf(client)}
    )
    page = client.get("/u/")
    assert "memory" in page.text and "pending" in page.text

    # admin sees the queue and marks one done
    login(client)
    page = client.get("/")
    assert "Pending requests (2)" in page.text
    client.post("/requests/1/done", data={"csrf": authed_csrf(client)})
    client.post("/requests/2/deny", data={"csrf": authed_csrf(client)})
    page = client.get("/")
    assert "Pending requests" not in page.text

    # user sees the final statuses (admin login cleared the user session)
    user_login(client)
    page = client.get("/u/")
    assert "done" in page.text and "denied" in page.text


def test_request_validation(client, fake_docker):
    _make_user_with_web_access(client)
    user_login(client)
    client.post(
        "/u/requests",
        data={"kind": "bogus", "instance": "alice", "csrf": user_csrf(client)},
    )
    page = client.get("/u/")
    assert "Unknown request type" in page.text


def test_migration_moves_public_key_to_keys(tmp_path):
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
        " VALUES ('alice', 'ssh-ed25519 AAAA migrated', '', 'now')"
    )
    raw.commit()
    raw.close()

    conn = dbmod.connect(str(path))
    user = dbmod.get_user_by_name(conn, "alice")
    keys = dbmod.list_keys(conn, user.id)
    assert len(keys) == 1
    assert keys[0].public_key == "ssh-ed25519 AAAA migrated"
    assert keys[0].name == "migrated"
    assert user.email == "" and user.web_password_hash == ""
    conn.close()
