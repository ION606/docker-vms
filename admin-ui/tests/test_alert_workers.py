from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from app import alerts, db
from app.main import create_app


# --- map_docker_event ---


def _event(action, name="alice", exit_code=None, type_="container"):
    attrs = {"name": name}
    if exit_code is not None:
        attrs["exitCode"] = exit_code
    return {"Type": type_, "Action": action, "Actor": {"Attributes": attrs}}


def test_map_docker_event_start():
    assert alerts.map_docker_event(_event("start")) == (alerts.VM_STARTED, "alice")


def test_map_docker_event_die_clean():
    assert alerts.map_docker_event(_event("die", exit_code="0")) == (
        alerts.VM_STOPPED, "alice",
    )


def test_map_docker_event_die_nonzero():
    assert alerts.map_docker_event(_event("die", exit_code="137")) == (
        alerts.VM_CRASHED, "alice",
    )


def test_map_docker_event_ignores_other_actions_and_types():
    assert alerts.map_docker_event(_event("kill")) is None
    assert alerts.map_docker_event(_event("start", type_="network")) is None
    assert alerts.map_docker_event(_event("start", name="")) is None


# --- AlertDispatcher ---


@pytest.fixture
def recorded_emails(monkeypatch):
    record = []
    monkeypatch.setattr(
        alerts, "send_email",
        lambda cfg, to, subject, body: record.append((to, subject, body)),
    )
    return record


def _subscribed_user(db_path, event, email="alice@example.com"):
    conn = db.connect(db_path)
    try:
        user = db.create_user(conn, "alice")
        db.set_subscriptions(conn, user.id, {event})
        db.add_channel(conn, user.id, "email", email)
        return user
    finally:
        conn.close()


def test_dispatcher_delivers_queued_alert(settings, recorded_emails):
    user = _subscribed_user(settings.db_path, alerts.VM_STARTED)
    dispatcher = alerts.AlertDispatcher(settings.db_path)
    dispatcher.start()
    try:
        dispatcher.enqueue(user.id, alerts.VM_STARTED, vm_name="alice")
        dispatcher.flush()
    finally:
        dispatcher.stop()
    assert len(recorded_emails) == 1
    conn = db.connect(settings.db_path)
    try:
        log = db.list_alert_log(conn)
    finally:
        conn.close()
    assert [e.status for e in log] == ["ok"]


def test_dispatcher_survives_unknown_user(settings, recorded_emails):
    dispatcher = alerts.AlertDispatcher(settings.db_path)
    dispatcher.start()
    try:
        dispatcher.enqueue(9999, alerts.VM_STARTED, vm_name="ghost")
        dispatcher.flush()
        # worker is still alive and processing afterwards
        user = _subscribed_user(settings.db_path, alerts.VM_STOPPED)
        dispatcher.enqueue(user.id, alerts.VM_STOPPED, vm_name="alice")
        dispatcher.flush()
    finally:
        dispatcher.stop()
    assert len(recorded_emails) == 1


# --- DockerEventMonitor ---


class SpyDispatcher:
    def __init__(self):
        self.calls = []

    def enqueue(self, user_id, event, vm_name="", details=""):
        self.calls.append((user_id, event, vm_name))


class FakeEventsClient:
    def __init__(self, events):
        self._events = events

    def events(self, decode=False, filters=None):
        return iter(self._events)


def _monitor(settings, events, spy):
    return alerts.DockerEventMonitor(
        FakeEventsClient(events), spy, settings.db_path
    )


def test_monitor_enqueues_for_known_container(settings):
    conn = db.connect(settings.db_path)
    user = db.create_user(conn, "alice")
    db.create_instance_record(conn, "alice", user.id, 2201, "1g", 2.0)
    conn.close()
    spy = SpyDispatcher()
    monitor = _monitor(
        settings,
        [_event("start"), _event("die", exit_code="1"), _event("start", name="ghost")],
        spy,
    )
    monitor.start()
    monitor._thread.join(timeout=5)
    assert spy.calls == [
        (user.id, alerts.VM_STARTED, "alice"),
        (user.id, alerts.VM_CRASHED, "alice"),
    ]


# --- lifespan: host_shutdown ---


def test_host_shutdown_alert_on_lifespan_exit(
    settings, fake_docker, monkeypatch
):
    hooks = []
    monkeypatch.setattr(
        alerts, "send_webhook", lambda url, payload: hooks.append((url, payload))
    )
    conn = db.connect(settings.db_path)
    user = db.create_user(conn, "alice")
    db.set_subscriptions(conn, user.id, {alerts.HOST_SHUTDOWN})
    db.add_channel(conn, user.id, "webhook", "https://hooks.example.com/x")
    conn.close()

    app = create_app(settings=settings, docker_client=fake_docker, start_workers=True)
    with TestClient(app):
        pass

    assert len(hooks) == 1
    url, payload = hooks[0]
    assert url == "https://hooks.example.com/x"
    assert payload["event"] == alerts.HOST_SHUTDOWN
    assert payload["user"] == "alice"
