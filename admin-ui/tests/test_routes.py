from __future__ import annotations

from conftest import ADMIN_PASSWORD, authed_csrf, extract_csrf, login

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKx friend@laptop"


def test_home_page_shown_when_logged_out(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert 'href="/login"' in resp.text
    assert 'href="/u/login"' in resp.text


def test_login_wrong_password(client):
    token = extract_csrf(client.get("/login").text)
    resp = client.post("/login", data={"password": "nope", "csrf": token})
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"
    assert client.get("/").status_code == 200  # still unauthenticated: home page
    assert 'href="/login"' in client.get("/").text


def test_login_and_logout(client):
    login(client)
    assert client.get("/").status_code == 200
    token = authed_csrf(client)
    resp = client.post("/logout", data={"csrf": token})
    assert resp.status_code == 303
    assert client.get("/").status_code == 200  # back on the logged-out home page


def test_csrf_required(client):
    login(client)
    resp = client.post("/users/create", data={"name": "alice", "public_key": KEY})
    assert resp.status_code == 403


def test_create_user_and_validation(client):
    login(client)
    token = authed_csrf(client)
    resp = client.post(
        "/users/create",
        data={"name": "alice", "public_key": KEY, "notes": "friend", "csrf": token},
    )
    assert resp.status_code == 303
    page = client.get("/")
    assert "alice" in page.text

    # invalid name
    resp = client.post(
        "/users/create", data={"name": "BAD NAME", "public_key": KEY, "csrf": token}
    )
    assert resp.status_code == 303
    assert "BAD NAME" not in client.get("/").text

    # private key rejected
    resp = client.post(
        "/users/create",
        data={
            "name": "mallory",
            "public_key": "-----BEGIN OPENSSH PRIVATE KEY-----",
            "csrf": token,
        },
    )
    assert resp.status_code == 303
    assert "mallory" not in client.get("/").text


def test_create_instance_flow(client, fake_docker):
    login(client)
    token = authed_csrf(client)
    client.post("/users/create", data={"name": "alice", "public_key": KEY, "csrf": token})

    resp = client.post(
        "/instances/create",
        data={"user_id": "1", "csrf": token},
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/instances/alice"

    _, _, kwargs = fake_docker.run_calls[0]
    assert kwargs["name"] == "alice"
    assert kwargs["ports"] == {"22/tcp": 2201}
    assert kwargs["environment"] == {"SSH_PUBLIC_KEY": KEY}
    assert kwargs["cpuset_cpus"]  # pinning on by default: got a cpuset

    page = client.get("/instances/alice")
    assert page.status_code == 200
    assert "ssh -p 2201" in page.text

    # second instance for same user needs a label
    resp = client.post("/instances/create", data={"user_id": "1", "csrf": token})
    assert resp.headers["location"] == "/"

    # with a label it becomes <user>-<label>
    resp = client.post(
        "/instances/create",
        data={"user_id": "1", "label": "web", "csrf": token},
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/instances/alice-web"
    _, _, kwargs = fake_docker.run_calls[1]
    assert kwargs["name"] == "alice-web"
    assert kwargs["ports"] == {"22/tcp": 2202}


def test_instance_actions(client, fake_docker):
    login(client)
    token = authed_csrf(client)
    client.post("/users/create", data={"name": "alice", "public_key": KEY, "csrf": token})
    client.post("/instances/create", data={"user_id": "1", "csrf": token})
    container = fake_docker._containers["alice"]

    assert client.post("/instances/alice/stop", data={"csrf": token}).status_code == 303
    assert ("stop", 30) in container.calls

    assert client.post("/instances/alice/start", data={"csrf": token}).status_code == 303
    assert ("start",) in container.calls

    assert client.post(
        "/instances/alice/limits", data={"memory": "2g", "cpus": "4", "csrf": token}
    ).status_code == 303
    update_calls = [c for c in container.calls if c[0] == "update"]
    assert any(
        c[1].get("mem_limit") == 2 << 30 and c[1].get("cpu_quota") == 400_000
        for c in update_calls
    )
    # pinning on by default: the limits update also re-pins
    assert any("cpuset_cpus" in c[1] for c in update_calls)

    # adding a key via the admin user page syncs it to the instance
    new_key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINew new@laptop"
    assert client.post(
        "/users/alice/keys/add",
        data={"public_key": new_key, "key_name": "new", "csrf": token},
    ).status_code == 303
    assert any(new_key in call[-1] for call in container.exec_calls)

    # key shows on the user page
    page = client.get("/users/alice")
    assert new_key[:40] in page.text


def test_logs_and_backup(client, fake_docker):
    login(client)
    token = authed_csrf(client)
    client.post("/users/create", data={"name": "alice", "public_key": KEY, "csrf": token})
    client.post("/instances/create", data={"user_id": "1", "csrf": token})

    resp = client.get("/instances/alice/logs")
    assert resp.status_code == 200
    assert "line1" in resp.text

    resp = client.get("/instances/alice/backup")
    assert resp.status_code == 200
    assert resp.content == b"fake-tar-bytes"
    assert "alice-root-backup.tar.gz" in resp.headers["content-disposition"]


def test_remove_requires_typed_confirmation(client, fake_docker):
    login(client)
    token = authed_csrf(client)
    client.post("/users/create", data={"name": "alice", "public_key": KEY, "csrf": token})
    client.post("/instances/create", data={"user_id": "1", "csrf": token})

    resp = client.post(
        "/instances/alice/remove", data={"confirm": "wrong", "csrf": token}
    )
    assert resp.headers["location"] == "/instances/alice"
    assert "alice" in fake_docker._containers

    resp = client.post(
        "/instances/alice/remove",
        data={"confirm": "alice", "delete_volume": "on", "csrf": token},
    )
    assert resp.headers["location"] == "/"
    assert "alice" not in fake_docker._containers
    assert fake_docker._volumes["alice-root"].removed


def test_delete_user_removes_instance(client, fake_docker):
    login(client)
    token = authed_csrf(client)
    client.post("/users/create", data={"name": "alice", "public_key": KEY, "csrf": token})
    client.post("/instances/create", data={"user_id": "1", "csrf": token})

    resp = client.post(
        "/users/alice/delete",
        data={"instance_action": "remove", "delete_volume": "on", "csrf": token},
    )
    assert resp.status_code == 303
    assert "alice" not in fake_docker._containers
    assert fake_docker._volumes["alice-root"].removed
    # user record is gone: detail page redirects back to the dashboard
    resp = client.get("/users/alice")
    assert resp.status_code == 303
    assert resp.headers["location"] == "/"


def test_all_routes_require_auth(client):
    for path in ["/", "/users/alice", "/instances/alice", "/instances/alice/logs",
                 "/instances/alice/backup", "/partials/instances"]:
        resp = client.get(path)
        if path == "/":
            # the home page is public and links to both logins
            assert resp.status_code == 200, path
            assert 'href="/u/login"' in resp.text
        else:
            assert resp.status_code == 303, path
            assert resp.headers["location"] == "/login", path
