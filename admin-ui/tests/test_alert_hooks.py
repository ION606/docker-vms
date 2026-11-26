from __future__ import annotations

import pytest
from conftest import authed_csrf, login

from app import alerts, db

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKx friend@laptop"


class SpyAlerts:
    def __init__(self):
        self.calls: list[tuple] = []

    def enqueue(self, user_id, event, vm_name="", details=""):
        self.calls.append((user_id, event, vm_name, details))


@pytest.fixture
def spy(client):
    spy = SpyAlerts()
    client.app.state.alerts = spy
    return spy


def _make_user(client, token):
    client.post("/users/create", data={"name": "alice", "public_key": KEY, "csrf": token})


def _make_pending_request(settings, user_id=1, instance_name="alice"):
    conn = db.connect(settings.db_path)
    try:
        return db.create_request(conn, user_id, "memory", instance_name, "more RAM")
    finally:
        conn.close()


def test_request_done_enqueues_alert(client, settings, spy):
    login(client)
    token = authed_csrf(client)
    _make_user(client, token)
    req = _make_pending_request(settings)
    resp = client.post(
        f"/requests/{req.id}/done", data={"admin_note": "done!", "csrf": token}
    )
    assert resp.status_code == 303
    assert spy.calls == [(1, alerts.REQUEST_APPROVED, "alice", "done!")]


def test_request_deny_enqueues_alert(client, settings, spy):
    login(client)
    token = authed_csrf(client)
    _make_user(client, token)
    req = _make_pending_request(settings)
    resp = client.post(
        f"/requests/{req.id}/deny", data={"admin_note": "no RAM", "csrf": token}
    )
    assert resp.status_code == 303
    assert spy.calls == [(1, alerts.REQUEST_DENIED, "alice", "no RAM")]


def test_create_instance_enqueues_alert(client, spy):
    login(client)
    token = authed_csrf(client)
    _make_user(client, token)
    client.post("/instances/create", data={"user_id": "1", "csrf": token})
    assert (1, alerts.VM_CREATED, "alice", "") in spy.calls


def test_remove_instance_enqueues_alert(client, fake_docker, spy):
    login(client)
    token = authed_csrf(client)
    _make_user(client, token)
    client.post("/instances/create", data={"user_id": "1", "csrf": token})
    spy.calls.clear()
    resp = client.post(
        "/instances/alice/remove", data={"confirm": "alice", "csrf": token}
    )
    assert resp.status_code == 303
    assert spy.calls == [(1, alerts.VM_REMOVED, "alice", "")]


def test_delete_user_with_remove_enqueues_alert(client, spy):
    login(client)
    token = authed_csrf(client)
    _make_user(client, token)
    client.post("/instances/create", data={"user_id": "1", "csrf": token})
    spy.calls.clear()
    resp = client.post(
        "/users/alice/delete", data={"instance_action": "remove", "csrf": token}
    )
    assert resp.status_code == 303
    assert (1, alerts.VM_REMOVED, "alice", "") in spy.calls


def test_failing_dispatcher_does_not_break_route(client, settings):
    class Boom:
        def enqueue(self, *args, **kwargs):
            raise RuntimeError("alerts broken")

    client.app.state.alerts = Boom()
    login(client)
    token = authed_csrf(client)
    _make_user(client, token)
    req = _make_pending_request(settings)
    resp = client.post(f"/requests/{req.id}/done", data={"csrf": token})
    assert resp.status_code == 303
    conn = db.connect(settings.db_path)
    try:
        handled = [r for r in db.list_requests_for_user(conn, 1) if r.id == req.id]
        assert handled[0].status == "done"
    finally:
        conn.close()
