"""Temporary web passwords: admin issues them, user is forced to change on login."""

from __future__ import annotations

import re

from app import db

from conftest import authed_csrf, extract_csrf, login

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKx friend@laptop"
TEMP_PW_RE = re.compile(r"Temporary web password for &#39;(\w+)&#39;: (\S+?)\.")


def create_user(client, name="bob", **extra):
    login(client)
    token = authed_csrf(client)
    data = {"name": name, "public_key": KEY, "csrf": token, **extra}
    resp = client.post("/users/create", data=data)
    assert resp.status_code == 303, resp.text
    return token


def user_login(client, name, password):
    token = extract_csrf(client.get("/u/login").text)
    return client.post(
        "/u/login", data={"name": name, "password": password, "csrf": token}
    )


def force_page_csrf(client):
    resp = client.get("/u/force-password")
    assert resp.status_code == 200, resp.text
    return extract_csrf(resp.text)


def flag_for(conn, name):
    user = db.get_user_by_name(conn, name)
    return user.must_change_password if user else None


def test_auto_generated_temp_password(client, settings):
    create_user(client)
    # the generated password is shown once in the flash on the next page
    page = client.get("/")
    assert page.status_code == 200
    match = TEMP_PW_RE.search(page.text)
    assert match and match.group(1) == "bob"
    temp_pw = match.group(2)
    assert len(temp_pw) >= 12

    conn = db.connect(settings.db_path)
    try:
        assert flag_for(conn, "bob") == 1
    finally:
        conn.close()

    resp = user_login(client, "bob", temp_pw)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/u/force-password"


def test_manual_web_password_with_force_change(client, settings):
    create_user(client, web_password="initial-secret", must_change_web_password="on")
    conn = db.connect(settings.db_path)
    try:
        assert flag_for(conn, "bob") == 1
    finally:
        conn.close()

    resp = user_login(client, "bob", "initial-secret")
    assert resp.headers["location"] == "/u/force-password"


def test_web_password_without_checkbox_logs_in_normally(client, settings):
    create_user(client, web_password="initial-secret")
    conn = db.connect(settings.db_path)
    try:
        assert flag_for(conn, "bob") == 0
    finally:
        conn.close()

    resp = user_login(client, "bob", "initial-secret")
    assert resp.headers["location"] == "/u/"
    assert client.get("/u/").status_code == 200


def test_short_web_password_rejected_and_user_not_created(client, settings):
    create_user(client, web_password="short")
    conn = db.connect(settings.db_path)
    try:
        assert flag_for(conn, "bob") is None  # user was never inserted
    finally:
        conn.close()


def test_gated_user_cannot_reach_other_pages(client):
    create_user(client)
    temp_pw = TEMP_PW_RE.search(client.get("/").text).group(2)
    user_login(client, "bob", temp_pw)

    for path in ["/u/", "/u/keys/add", "/u/requests", "/u/password"]:
        resp = client.get(path) if path in ("/u/",) else client.post(path, data={})
        assert resp.status_code == 303, path
        assert resp.headers["location"] == "/u/force-password", path

    # allowlisted routes stay reachable
    assert client.get("/u/force-password").status_code == 200


def test_forced_password_change_clears_flag_and_gate(client, settings):
    create_user(client)
    temp_pw = TEMP_PW_RE.search(client.get("/").text).group(2)
    user_login(client, "bob", temp_pw)

    token = force_page_csrf(client)
    resp = client.post(
        "/u/force-password",
        data={"password": "short", "confirm": "short", "csrf": token},
    )
    assert resp.headers["location"] == "/u/force-password"  # still gated
    assert client.get("/u/").status_code == 303

    resp = client.post(
        "/u/force-password",
        data={"password": "brand-new-secret", "confirm": "different", "csrf": token},
    )
    assert resp.headers["location"] == "/u/force-password"

    resp = client.post(
        "/u/force-password",
        data={"password": "brand-new-secret", "confirm": "brand-new-secret",
              "csrf": token},
    )
    assert resp.headers["location"] == "/u/"
    assert client.get("/u/").status_code == 200

    conn = db.connect(settings.db_path)
    try:
        assert flag_for(conn, "bob") == 0
        user = db.get_user_by_name(conn, "bob")
        assert user.password_hash.startswith("$6$")  # SSH password synced
    finally:
        conn.close()

    # old temp password no longer works
    client.post("/u/logout", data={"csrf": token})
    resp = user_login(client, "bob", temp_pw)
    assert resp.headers["location"] == "/u/login"


def test_web_password_change_sets_ssh_password_on_instances(
    client, fake_docker, settings
):
    create_user(client, web_password="initial-secret")
    token = authed_csrf(client)
    client.post("/instances/create", data={"user_id": "1", "csrf": token})
    container = fake_docker._containers["bob"]
    user_login(client, "bob", "initial-secret")

    resp = client.post(
        "/u/password",
        data={"password": "brand-new-secret", "confirm": "brand-new-secret",
              "csrf": extract_csrf(client.get("/u/").text)},
    )
    assert resp.status_code == 303

    conn = db.connect(settings.db_path)
    try:
        user = db.get_user_by_name(conn, "bob")
        assert user.password_hash.startswith("$6$")
        assert user.must_change_password == 0
    finally:
        conn.close()
    assert any(
        cmd[:2] == ["usermod", "-p"] and cmd[2].startswith("$6$")
        for cmd in container.exec_calls
    )


def test_admin_set_web_password_can_force_change(client, settings):
    create_user(client)
    token = authed_csrf(client)
    resp = client.post(
        "/users/bob/set-web-password",
        data={"password": "reset-secret", "must_change": "on", "csrf": token},
    )
    assert resp.status_code == 303
    conn = db.connect(settings.db_path)
    try:
        assert flag_for(conn, "bob") == 1
    finally:
        conn.close()

    resp = user_login(client, "bob", "reset-secret")
    assert resp.headers["location"] == "/u/force-password"
