from __future__ import annotations

from conftest import authed_csrf, extract_csrf, login

from test_user_dash import user_csrf, user_login

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKx friend@laptop"
WEB_PW = "webpass123"


def _make_user_with_web_access(client, name="alice", with_instance=True, user_id="1"):
    login(client)
    data = {"name": name, "public_key": KEY, "csrf": authed_csrf(client)}
    client.post("/users/create", data=data)
    if with_instance:
        client.post(
            "/instances/create",
            data={"user_id": user_id, "csrf": authed_csrf(client)},
        )
    client.post(
        f"/users/{name}/set-web-password",
        data={"password": WEB_PW, "csrf": authed_csrf(client)},
    )
    client.post("/logout", data={"csrf": authed_csrf(client)})


def test_instance_actions_require_login(client, fake_docker):
    for action in ("start", "stop", "restart"):
        resp = client.post(f"/u/instance/{action}", data={})
        assert resp.status_code in (303, 403), action


def test_start_stopped_instance(client, fake_docker):
    _make_user_with_web_access(client)
    user_login(client)
    container = fake_docker._containers["alice"]
    container.stop()
    assert "Start VM" in client.get("/u/").text

    resp = client.post(
        "/u/instance/start",
        data={"csrf": user_csrf(client), "instance": "alice"},
    )
    assert resp.status_code == 303
    assert ("start",) in container.calls
    assert "started" in client.get("/u/").text
    assert "Stop VM" in client.get("/u/").text


def test_stop_running_instance(client, fake_docker):
    _make_user_with_web_access(client)
    user_login(client)
    container = fake_docker._containers["alice"]

    resp = client.post(
        "/u/instance/stop",
        data={"csrf": user_csrf(client), "instance": "alice"},
    )
    assert resp.status_code == 303
    assert ("stop", 30) in container.calls
    assert "stopped" in client.get("/u/").text


def test_restart_running_instance(client, fake_docker):
    _make_user_with_web_access(client)
    user_login(client)
    container = fake_docker._containers["alice"]

    resp = client.post(
        "/u/instance/restart",
        data={"csrf": user_csrf(client), "instance": "alice"},
    )
    assert resp.status_code == 303
    assert ("restart", 30) in container.calls
    assert "restarted" in client.get("/u/").text


def test_instance_action_without_vm(client, fake_docker):
    _make_user_with_web_access(client, with_instance=False)
    user_login(client)

    resp = client.post("/u/instance/start", data={"csrf": user_csrf(client)})
    assert resp.status_code == 303
    assert "No VM" in client.get("/u/").text
    assert fake_docker._containers == {}


def test_instance_action_requires_csrf(client, fake_docker):
    _make_user_with_web_access(client)
    user_login(client)
    container = fake_docker._containers["alice"]

    resp = client.post("/u/instance/stop", data={})
    assert resp.status_code in (303, 403)
    assert container.calls == []


def test_user_cannot_act_on_other_users_instance(client, fake_docker):
    # bob names alice's instance explicitly; the ownership check refuses it
    _make_user_with_web_access(client, name="alice")
    _make_user_with_web_access(client, name="bob", user_id="2")
    user_login(client, name="bob")

    resp = client.post(
        "/u/instance/stop",
        data={"csrf": user_csrf(client), "instance": "alice"},
    )
    assert resp.status_code == 303
    assert fake_docker._containers["alice"].calls == []
    assert fake_docker._containers["bob"].calls == []
    assert "belong to you" in client.get("/u/").text


def test_action_surfaces_docker_errors(client, fake_docker):
    _make_user_with_web_access(client)
    user_login(client)
    del fake_docker._containers["alice"]  # container vanished under the panel

    resp = client.post(
        "/u/instance/restart",
        data={"csrf": user_csrf(client), "instance": "alice"},
    )
    assert resp.status_code == 303
    assert "Could not" in client.get("/u/").text
