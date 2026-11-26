from __future__ import annotations

from conftest import authed_csrf, extract_csrf, login

from test_user_dash import user_csrf, user_login

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKx friend@laptop"
WEB_PW = "webpass123"


def _make_user_with_web_access(client, name="alice"):
    login(client)
    client.post(
        "/users/create",
        data={"name": name, "public_key": KEY, "csrf": authed_csrf(client)},
    )
    client.post(
        "/users/{}/set-web-password".format(name),
        data={"password": WEB_PW, "csrf": authed_csrf(client)},
    )
    client.post("/logout", data={"csrf": authed_csrf(client)})


def _request_with_note(client, details="need 2g for a minecraft server"):
    resp = client.post(
        "/u/requests",
        data={"kind": "new_vm", "details": details, "csrf": user_csrf(client)},
    )
    assert resp.status_code == 303


def test_request_note_shown_to_user_and_admin(client, fake_docker):
    _make_user_with_web_access(client)
    user_login(client)
    _request_with_note(client)

    assert "need 2g for a minecraft server" in client.get("/u/").text

    login(client)  # admin session replaces the user session
    assert "need 2g for a minecraft server" in client.get("/").text


def test_edit_note_on_pending_request(client, fake_docker):
    _make_user_with_web_access(client)
    user_login(client)
    _request_with_note(client)

    resp = client.post(
        "/u/requests/1/note",
        data={"details": "actually 4g please", "csrf": user_csrf(client)},
    )
    assert resp.status_code == 303
    page = client.get("/u/").text
    assert "/u/requests/1/note" in page  # edit form still offered while pending
    assert "actually 4g please" in page
    assert "minecraft" not in page


def test_note_edit_requires_csrf_and_login(client, fake_docker):
    _make_user_with_web_access(client)
    user_login(client)
    _request_with_note(client)

    resp = client.post("/u/requests/1/note", data={"details": "nope"})
    assert resp.status_code in (303, 403)
    assert "minecraft" in client.get("/u/").text

    client.post("/u/logout", data={"csrf": user_csrf(client)})
    resp = client.post("/u/requests/1/note", data={"details": "nope", "csrf": "x"})
    assert resp.status_code in (303, 403)


def test_cannot_edit_other_users_request_note(client, fake_docker):
    _make_user_with_web_access(client, name="alice")
    user_login(client)
    _request_with_note(client)
    client.post("/u/logout", data={"csrf": user_csrf(client)})

    _make_user_with_web_access(client, name="bob")
    user_login(client, name="bob")
    client.post(
        "/u/requests/1/note",
        data={"details": "bob was here", "csrf": user_csrf(client)},
    )
    assert "bob was here" not in client.get("/u/").text
    login(client)
    assert "minecraft" in client.get("/").text


def test_cannot_edit_note_after_request_handled(client, fake_docker):
    _make_user_with_web_access(client)
    user_login(client)
    _request_with_note(client)

    login(client)  # admin
    client.post("/requests/1/done", data={"csrf": authed_csrf(client)})

    user_login(client)
    client.post(
        "/u/requests/1/note",
        data={"details": "changed after done", "csrf": user_csrf(client)},
    )
    page = client.get("/u/").text
    assert "changed after done" not in page
    assert "minecraft" in page


def test_note_is_capped_at_500_chars(client, fake_docker):
    _make_user_with_web_access(client)
    user_login(client)
    _request_with_note(client, details="x" * 600)
    assert "x" * 600 not in client.get("/u/").text
    assert "x" * 500 in client.get("/u/").text
