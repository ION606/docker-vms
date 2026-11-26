"""Multiple VMs per user: creation, sync, self-service actions, deletion."""

from __future__ import annotations

from conftest import authed_csrf, login

from test_user_dash import user_csrf, user_login

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKx friend@laptop"
WEB_PW = "webpass123"


def _make_user(client, name="alice"):
    login(client)
    client.post(
        "/users/create",
        data={"name": name, "public_key": KEY, "csrf": authed_csrf(client)},
    )


def _make_instance(client, user_id="1", label=""):
    data = {"user_id": user_id, "csrf": authed_csrf(client)}
    if label:
        data["label"] = label
    return client.post("/instances/create", data=data)


def _make_user_with_two_vms(client, name="alice", user_id="1"):
    _make_user(client, name)
    _make_instance(client, user_id)
    resp = _make_instance(client, user_id, label="web")
    assert resp.headers["location"] == f"/instances/{name}-web"
    client.post(
        f"/users/{name}/set-web-password",
        data={"password": WEB_PW, "csrf": authed_csrf(client)},
    )
    client.post("/logout", data={"csrf": authed_csrf(client)})


def test_second_vm_named_with_label(client, fake_docker):
    _make_user(client)
    _make_instance(client)
    resp = _make_instance(client, label="web")
    assert resp.status_code == 303
    assert resp.headers["location"] == "/instances/alice-web"

    _, _, kwargs = fake_docker.run_calls[1]
    assert kwargs["name"] == "alice-web"
    assert kwargs["labels"]["vms.admin/user"] == "alice"
    assert "alice-web" in fake_docker._containers
    assert fake_docker._containers["alice-web"] is not fake_docker._containers["alice"]


def test_label_validation(client, fake_docker):
    _make_user(client)
    _make_instance(client)

    # garbage label fails name validation
    resp = _make_instance(client, label="Web!!")
    assert resp.headers["location"] == "/"
    assert len(fake_docker._containers) == 1

    # same label twice collides with the existing instance
    _make_instance(client, label="web")
    resp = _make_instance(client, label="web")
    assert resp.headers["location"] == "/"
    assert len(fake_docker._containers) == 2

    # label producing another user's login name is rejected: user 'alice-bob'
    # exists, so alice's VM 'alice-bob' would clash in the router namespace
    client.post(
        "/users/create",
        data={"name": "alice-bob", "public_key": KEY, "csrf": authed_csrf(client)},
    )
    resp = _make_instance(client, label="bob")
    assert resp.headers["location"] == "/"
    assert len(fake_docker._containers) == 2


def test_keys_sync_to_all_vms(client, fake_docker):
    _make_user_with_two_vms(client)
    login(client)
    new_key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINew new@laptop"
    client.post(
        "/users/alice/keys/add",
        data={"public_key": new_key, "key_name": "new", "csrf": authed_csrf(client)},
    )
    for name in ("alice", "alice-web"):
        container = fake_docker._containers[name]
        assert any(new_key in call[-1] for call in container.exec_calls), name


def test_password_applies_to_all_vms(client, fake_docker):
    _make_user_with_two_vms(client)
    login(client)
    client.post(
        "/users/alice/set-password",
        data={"password": "secretpw123", "csrf": authed_csrf(client)},
    )
    for name in ("alice", "alice-web"):
        container = fake_docker._containers[name]
        assert any(
            call[:2] == ["usermod", "-p"] for call in container.exec_calls
        ), name


def test_dashboard_lists_both_vms_with_actions(client, fake_docker):
    _make_user_with_two_vms(client)
    user_login(client)
    page = client.get("/u/")
    assert page.status_code == 200
    assert "alice" in page.text and "alice-web" in page.text
    # distinct ports → distinct SSH hints
    assert "ssh -p 2201" in page.text
    assert "ssh -p 2202" in page.text

    # stopping one VM leaves the other alone
    resp = client.post(
        "/u/instance/stop",
        data={"csrf": user_csrf(client), "instance": "alice-web"},
    )
    assert resp.status_code == 303
    assert ("stop", 30) in fake_docker._containers["alice-web"].calls
    assert fake_docker._containers["alice"].calls == []


def test_request_targets_specific_instance(client, fake_docker):
    _make_user_with_two_vms(client)
    user_login(client)

    for target in ("alice", "alice-web"):
        resp = client.post(
            "/u/requests",
            data={"kind": "memory", "instance": target, "csrf": user_csrf(client)},
        )
        assert resp.status_code == 303
    page = client.get("/u/")
    assert page.text.count("memory") >= 2

    resp = client.post(
        "/u/requests",
        data={"kind": "cpu", "instance": "someone-else", "csrf": user_csrf(client)},
    )
    assert resp.status_code == 303
    assert "belong to you" in client.get("/u/").text


def test_delete_user_removes_all_instances(client, fake_docker):
    _make_user(client)
    _make_instance(client)
    _make_instance(client, label="web")

    resp = client.post(
        "/users/alice/delete",
        data={
            "instance_action": "remove",
            "delete_volume": "on",
            "csrf": authed_csrf(client),
        },
    )
    assert resp.headers["location"] == "/"
    assert "alice" not in fake_docker._containers
    assert "alice-web" not in fake_docker._containers
    assert fake_docker._volumes["alice-root"].removed
    assert fake_docker._volumes["alice-web-root"].removed


def test_delete_user_stop_action_stops_all(client, fake_docker):
    _make_user(client)
    _make_instance(client)
    _make_instance(client, label="web")

    resp = client.post(
        "/users/alice/delete",
        data={"instance_action": "stop", "csrf": authed_csrf(client)},
    )
    assert resp.headers["location"] == "/"
    assert ("stop", 30) in fake_docker._containers["alice"].calls
    assert ("stop", 30) in fake_docker._containers["alice-web"].calls
