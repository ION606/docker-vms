from __future__ import annotations

import pytest

from app import alerts, db


@pytest.fixture
def conn():
    connection = db.connect(":memory:")
    yield connection
    connection.close()


@pytest.fixture
def user(conn):
    return db.create_user(conn, "alice")


# --- settings ---


def test_get_setting_returns_default_when_missing(conn):
    assert db.get_setting(conn, "smtp_host") == ""
    assert db.get_setting(conn, "smtp_host", "fallback") == "fallback"


def test_set_setting_round_trip(conn):
    db.set_setting(conn, "smtp_host", "mail.example.com")
    assert db.get_setting(conn, "smtp_host") == "mail.example.com"


def test_set_setting_overwrites(conn):
    db.set_setting(conn, "smtp_port", "25")
    db.set_setting(conn, "smtp_port", "587")
    assert db.get_setting(conn, "smtp_port") == "587"


# --- alert channels ---


def test_add_and_list_channels(conn, user):
    db.add_channel(conn, user.id, "email", "alice@example.com")
    db.add_channel(conn, user.id, "webhook", "https://hooks.example.com/x")
    channels = db.list_channels(conn, user.id)
    assert [(c.kind, c.target) for c in channels] == [
        ("email", "alice@example.com"),
        ("webhook", "https://hooks.example.com/x"),
    ]
    assert all(c.user_id == user.id for c in channels)


def test_remove_channel_only_own(conn, user):
    other = db.create_user(conn, "bob")
    channel = db.add_channel(conn, user.id, "email", "alice@example.com")
    db.remove_channel(conn, channel.id, other.id)
    assert len(db.list_channels(conn, user.id)) == 1
    db.remove_channel(conn, channel.id, user.id)
    assert db.list_channels(conn, user.id) == []


def test_channels_cascade_on_user_delete(conn, user):
    db.add_channel(conn, user.id, "email", "alice@example.com")
    db.delete_user(conn, user.id)
    assert db.list_channels(conn, user.id) == []


def test_add_channel_rejects_bad_kind(conn, user):
    import sqlite3

    with pytest.raises(sqlite3.IntegrityError):
        db.add_channel(conn, user.id, "pigeon", "coop 4")


# --- subscriptions ---


def test_subscriptions_round_trip(conn, user):
    assert db.get_subscriptions(conn, user.id) == set()
    db.set_subscriptions(conn, user.id, {"vm_started", "request_denied"})
    assert db.get_subscriptions(conn, user.id) == {"vm_started", "request_denied"}


def test_set_subscriptions_replaces(conn, user):
    db.set_subscriptions(conn, user.id, {"vm_started", "vm_stopped"})
    db.set_subscriptions(conn, user.id, {"vm_crashed"})
    assert db.get_subscriptions(conn, user.id) == {"vm_crashed"}


def test_subscriptions_cascade_on_user_delete(conn, user):
    db.set_subscriptions(conn, user.id, {"vm_started"})
    db.delete_user(conn, user.id)
    assert db.get_subscriptions(conn, user.id) == set()


# --- alert log ---


def test_alert_log_round_trip(conn, user):
    db.add_alert_log(conn, user.id, "vm_started", "email", "a@b.c", "ok", "")
    db.add_alert_log(conn, user.id, "vm_stopped", "webhook", "https://h", "error", "boom")
    entries = db.list_alert_log(conn)
    assert len(entries) == 2
    newest = entries[0]
    assert newest.event == "vm_stopped"
    assert newest.status == "error"
    assert newest.detail == "boom"
    assert entries[1].event == "vm_started"


def test_alert_log_limit(conn, user):
    for i in range(5):
        db.add_alert_log(conn, user.id, "vm_started", "email", f"t{i}", "ok", "")
    assert len(db.list_alert_log(conn, limit=3)) == 3


# --- event constants ---


def test_event_labels_cover_all_events():
    for event in alerts.ALL_EVENTS:
        assert event in alerts.EVENT_LABELS


# --- template rendering ---


def test_render_template_replaces_placeholders():
    out = alerts.render_template(
        "%USER% | %VM_NAME% | %EVENT% | %DETAILS% | %TIME%",
        user="alice",
        vm_name="alice-dev",
        event="vm_started",
        details="all good",
        time="2026-11-26T00:00:00+00:00",
    )
    assert out == "alice | alice-dev | vm_started | all good | 2026-11-26T00:00:00+00:00"


def test_render_template_leaves_unknown_text_alone():
    out = alerts.render_template(
        "hello %UNKNOWN% %USER%", user="alice", vm_name="", event="e",
        details="", time="t",
    )
    assert out == "hello %UNKNOWN% alice"


# --- send_email ---


class FakeSMTP:
    instances: list["FakeSMTP"] = []

    def __init__(self, host, port, timeout=None):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.tls_started = False
        self.logged_in = None
        self.sent = []
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def starttls(self):
        self.tls_started = True

    def login(self, username, password):
        self.logged_in = (username, password)

    def send_message(self, msg):
        self.sent.append(msg)


@pytest.fixture
def fake_smtp(monkeypatch):
    FakeSMTP.instances = []
    monkeypatch.setattr(alerts.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(alerts.smtplib, "SMTP_SSL", FakeSMTP)
    return FakeSMTP


def _smtp_cfg(**overrides):
    cfg = {
        "host": "mail.example.com",
        "port": "587",
        "username": "mailer",
        "password": "secret",
        "from": "alerts@example.com",
        "tls": "1",
    }
    cfg.update(overrides)
    return cfg


def test_send_email_starttls_and_login(fake_smtp):
    alerts.send_email(_smtp_cfg(), "user@example.com", "Subj", "Body text")
    smtp = fake_smtp.instances[0]
    assert (smtp.host, smtp.port) == ("mail.example.com", 587)
    assert smtp.tls_started
    assert smtp.logged_in == ("mailer", "secret")
    msg = smtp.sent[0]
    assert msg["To"] == "user@example.com"
    assert msg["From"] == "alerts@example.com"
    assert msg["Subject"] == "Subj"
    assert "Body text" in msg.get_content()


def test_send_email_no_tls_no_login(fake_smtp):
    alerts.send_email(
        _smtp_cfg(tls="", username="", password=""), "u@e.c", "S", "B"
    )
    smtp = fake_smtp.instances[0]
    assert not smtp.tls_started
    assert smtp.logged_in is None


# --- send_webhook ---


def test_send_webhook_posts_json(monkeypatch):
    captured = {}

    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["data"] = request.data
        captured["content_type"] = request.get_header("Content-type")
        captured["method"] = request.get_method()
        captured["timeout"] = timeout
        return FakeResponse()

    monkeypatch.setattr(alerts.urllib.request, "urlopen", fake_urlopen)
    alerts.send_webhook("https://hooks.example.com/x", {"event": "vm_started"})
    assert captured["url"] == "https://hooks.example.com/x"
    assert captured["method"] == "POST"
    assert captured["content_type"] == "application/json"
    assert b'"vm_started"' in captured["data"]
    assert captured["timeout"] == 10


# --- dispatch_alert ---


@pytest.fixture
def sent(monkeypatch):
    record = {"emails": [], "webhooks": []}
    monkeypatch.setattr(
        alerts, "send_email",
        lambda cfg, to, subject, body: record["emails"].append((to, subject, body)),
    )
    monkeypatch.setattr(
        alerts, "send_webhook",
        lambda url, payload: record["webhooks"].append((url, payload)),
    )
    return record


def test_dispatch_skips_unsubscribed(conn, user, sent):
    db.add_channel(conn, user.id, "email", "alice@example.com")
    alerts.dispatch_alert(conn, user.id, alerts.VM_STARTED, vm_name="alice-dev")
    assert sent["emails"] == []
    assert db.list_alert_log(conn) == []


def test_dispatch_sends_to_all_channels_and_logs(conn, user, sent):
    db.set_subscriptions(conn, user.id, {alerts.VM_STARTED})
    db.add_channel(conn, user.id, "email", "alice@example.com")
    db.add_channel(conn, user.id, "webhook", "https://hooks.example.com/x")
    db.set_setting(conn, "smtp_host", "mail.example.com")
    db.set_setting(conn, "smtp_from", "alerts@example.com")
    alerts.dispatch_alert(
        conn, user.id, alerts.VM_STARTED, vm_name="alice-dev", details="boot"
    )
    to, subject, body = sent["emails"][0]
    assert to == "alice@example.com"
    assert "alice-dev" in subject
    assert "alice" in body and "alice-dev" in body
    url, payload = sent["webhooks"][0]
    assert url == "https://hooks.example.com/x"
    assert payload["event"] == "vm_started"
    assert payload["user"] == "alice"
    assert payload["vm_name"] == "alice-dev"
    assert payload["message"]
    log = db.list_alert_log(conn)
    assert [e.status for e in log] == ["ok", "ok"]


def test_dispatch_failing_channel_does_not_block_others(conn, user, monkeypatch):
    db.set_subscriptions(conn, user.id, {alerts.VM_STARTED})
    db.add_channel(conn, user.id, "email", "alice@example.com")
    db.add_channel(conn, user.id, "webhook", "https://hooks.example.com/x")
    monkeypatch.setattr(
        alerts, "send_email",
        lambda *a: (_ for _ in ()).throw(OSError("smtp down")),
    )
    webhook_calls = []
    monkeypatch.setattr(
        alerts, "send_webhook", lambda url, payload: webhook_calls.append(url)
    )
    alerts.dispatch_alert(conn, user.id, alerts.VM_STARTED, vm_name="alice-dev")
    assert webhook_calls == ["https://hooks.example.com/x"]
    log = db.list_alert_log(conn)
    by_kind = {e.channel_kind: e for e in log}
    assert by_kind["email"].status == "error"
    assert "smtp down" in by_kind["email"].detail
    assert by_kind["webhook"].status == "ok"


def test_dispatch_uses_custom_template(conn, user, sent):
    db.set_subscriptions(conn, user.id, {alerts.REQUEST_DENIED})
    db.add_channel(conn, user.id, "email", "alice@example.com")
    db.set_setting(conn, "alert_body_template", "DENIED %USER%: %DETAILS%")
    alerts.dispatch_alert(
        conn, user.id, alerts.REQUEST_DENIED, details="not enough RAM"
    )
    _, _, body = sent["emails"][0]
    assert body == "DENIED alice: not enough RAM"


def test_get_request(conn, user):
    req = db.create_request(conn, user.id, "memory", "alice-dev", "more RAM")
    fetched = db.get_request(conn, req.id)
    assert fetched.id == req.id
    assert fetched.user_id == user.id
    assert fetched.instance_name == "alice-dev"
    assert db.get_request(conn, 9999) is None
