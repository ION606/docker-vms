from __future__ import annotations

import pytest
from conftest import authed_csrf, extract_csrf, login

from app import alerts, db
from test_user_dash import _make_user_with_web_access, user_csrf, user_login

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKx friend@laptop"


def test_alerts_page_requires_admin(client):
    resp = client.get("/alerts")
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"


def test_alerts_page_renders(client):
    login(client)
    page = client.get("/alerts")
    assert page.status_code == 200
    assert 'name="smtp_host"' in page.text
    assert 'name="alert_body_template"' in page.text
    assert "%VM_NAME%" in page.text  # placeholder cheat-sheet
    assert "Alert log" in page.text


def test_admin_nav_has_alerts_link(client):
    login(client)
    assert 'href="/alerts"' in client.get("/").text


def test_save_alert_settings(client, settings):
    login(client)
    token = authed_csrf(client)
    resp = client.post(
        "/alerts/settings",
        data={
            "smtp_host": "mail.example.com",
            "smtp_port": "587",
            "smtp_username": "mailer",
            "smtp_password": "secret",
            "smtp_from": "alerts@example.com",
            "smtp_tls": "on",
            "alert_subject_template": "S %EVENT%",
            "alert_body_template": "B %USER%",
            "csrf": token,
        },
    )
    assert resp.status_code == 303
    conn = db.connect(settings.db_path)
    try:
        assert db.get_setting(conn, "smtp_host") == "mail.example.com"
        assert db.get_setting(conn, "smtp_password") == "secret"
        assert db.get_setting(conn, "smtp_tls") == "on"
        assert db.get_setting(conn, "alert_body_template") == "B %USER%"
    finally:
        conn.close()


def test_blank_password_keeps_stored_value_and_is_never_rendered(client, settings):
    login(client)
    token = authed_csrf(client)
    client.post(
        "/alerts/settings",
        data={"smtp_host": "h", "smtp_password": "secret", "csrf": token},
    )
    client.post(
        "/alerts/settings",
        data={"smtp_host": "h2", "smtp_password": "", "csrf": token},
    )
    conn = db.connect(settings.db_path)
    try:
        assert db.get_setting(conn, "smtp_host") == "h2"
        assert db.get_setting(conn, "smtp_password") == "secret"
    finally:
        conn.close()
    assert "secret" not in client.get("/alerts").text


def test_admin_test_email(client, monkeypatch):
    sent = []
    monkeypatch.setattr(
        alerts,
        "send_email",
        lambda cfg, to, subject, body: sent.append((to, subject, body)),
    )
    login(client)
    token = authed_csrf(client)
    resp = client.post("/alerts/test", data={"to": "me@example.com", "csrf": token})
    assert resp.status_code == 303
    assert len(sent) == 1
    assert sent[0][0] == "me@example.com"
    assert "test" in (sent[0][1] + sent[0][2]).lower()


def test_user_dash_shows_alerts_section(client, fake_docker):
    _make_user_with_web_access(client)
    user_login(client)
    page = client.get("/u/").text
    assert "Alerts" in page
    assert 'name="events"' in page
    for label in alerts.EVENT_LABELS.values():
        assert label in page


def test_user_add_channels(client, settings, fake_docker):
    _make_user_with_web_access(client)
    user_login(client)
    token = user_csrf(client)
    resp = client.post(
        "/u/alerts/channels/add",
        data={"kind": "email", "target": "alice@example.com", "csrf": token},
    )
    assert resp.status_code == 303
    resp = client.post(
        "/u/alerts/channels/add",
        data={
            "kind": "webhook",
            "target": "https://hooks.example.com/x",
            "csrf": token,
        },
    )
    assert resp.status_code == 303
    conn = db.connect(settings.db_path)
    try:
        channels = db.list_channels(conn, 1)
        assert [(c.kind, c.target) for c in channels] == [
            ("email", "alice@example.com"),
            ("webhook", "https://hooks.example.com/x"),
        ]
    finally:
        conn.close()
    page = client.get("/u/").text
    assert "alice@example.com" in page
    assert "https://hooks.example.com/x" in page


def test_user_add_channel_validation(client, settings, fake_docker):
    _make_user_with_web_access(client)
    user_login(client)
    token = user_csrf(client)
    for kind, target in [
        ("webhook", "ftp://nope"),
        ("email", "not-an-email"),
        ("pigeon", "coop"),
        ("webhook", ""),
    ]:
        resp = client.post(
            "/u/alerts/channels/add",
            data={"kind": kind, "target": target, "csrf": token},
        )
        assert resp.status_code == 303
    conn = db.connect(settings.db_path)
    try:
        assert db.list_channels(conn, 1) == []
    finally:
        conn.close()


def test_user_remove_channel_ownership(client, settings, fake_docker):
    _make_user_with_web_access(client)
    conn = db.connect(settings.db_path)
    other = db.create_user(conn, "bob")
    foreign = db.add_channel(conn, other.id, "email", "bob@example.com")
    conn.close()
    user_login(client)
    resp = client.post(
        f"/u/alerts/channels/{foreign.id}/remove", data={"csrf": user_csrf(client)}
    )
    assert resp.status_code == 303
    conn = db.connect(settings.db_path)
    try:
        assert len(db.list_channels(conn, other.id)) == 1  # untouched
    finally:
        conn.close()


def test_user_test_channel(client, settings, fake_docker, monkeypatch):
    sent = []
    monkeypatch.setattr(
        alerts,
        "send_email",
        lambda cfg, to, subject, body: sent.append((to, subject, body)),
    )
    _make_user_with_web_access(client)
    conn = db.connect(settings.db_path)
    channel = db.add_channel(conn, 1, "email", "alice@example.com")
    conn.close()
    user_login(client)
    resp = client.post(
        f"/u/alerts/channels/{channel.id}/test", data={"csrf": user_csrf(client)}
    )
    assert resp.status_code == 303
    assert len(sent) == 1
    assert sent[0][0] == "alice@example.com"


def test_user_test_channel_ownership(client, settings, fake_docker, monkeypatch):
    sent = []
    monkeypatch.setattr(
        alerts,
        "send_email",
        lambda cfg, to, subject, body: sent.append(to),
    )
    _make_user_with_web_access(client)
    conn = db.connect(settings.db_path)
    other = db.create_user(conn, "bob")
    foreign = db.add_channel(conn, other.id, "email", "bob@example.com")
    conn.close()
    user_login(client)
    client.post(
        f"/u/alerts/channels/{foreign.id}/test", data={"csrf": user_csrf(client)}
    )
    assert sent == []


def test_user_save_subscriptions(client, settings, fake_docker):
    _make_user_with_web_access(client)
    user_login(client)
    resp = client.post(
        "/u/alerts/subscriptions",
        data={
            "events": [alerts.VM_STARTED, alerts.REQUEST_DENIED],
            "csrf": user_csrf(client),
        },
    )
    assert resp.status_code == 303
    conn = db.connect(settings.db_path)
    try:
        assert db.get_subscriptions(conn, 1) == {
            alerts.VM_STARTED,
            alerts.REQUEST_DENIED,
        }
    finally:
        conn.close()
    page = client.get("/u/").text
    assert page.count("checked") >= 2


def test_user_save_subscriptions_ignores_unknown_events(client, settings, fake_docker):
    _make_user_with_web_access(client)
    user_login(client)
    client.post(
        "/u/alerts/subscriptions",
        data={"events": ["vm_started", "not_a_real_event"], "csrf": user_csrf(client)},
    )
    conn = db.connect(settings.db_path)
    try:
        assert db.get_subscriptions(conn, 1) == {alerts.VM_STARTED}
    finally:
        conn.close()
