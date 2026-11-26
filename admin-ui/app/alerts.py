"""Per-user alert events, templating, and delivery (email + webhook)."""

from __future__ import annotations

import json
import queue
import smtplib
import sqlite3
import threading
import time
import urllib.request
from datetime import datetime, timezone
from email.message import EmailMessage

from . import db

VM_STARTED = "vm_started"
VM_STOPPED = "vm_stopped"
VM_CRASHED = "vm_crashed"
VM_CREATED = "vm_created"
VM_REMOVED = "vm_removed"
REQUEST_APPROVED = "request_approved"
REQUEST_DENIED = "request_denied"
HOST_SHUTDOWN = "host_shutdown"

ALL_EVENTS = (
    VM_STARTED,
    VM_STOPPED,
    VM_CRASHED,
    VM_CREATED,
    VM_REMOVED,
    REQUEST_APPROVED,
    REQUEST_DENIED,
    HOST_SHUTDOWN,
)

EVENT_LABELS = {
    VM_STARTED: "VM powered on",
    VM_STOPPED: "VM shut down",
    VM_CRASHED: "VM crashed (non-zero exit)",
    VM_CREATED: "VM created",
    VM_REMOVED: "VM removed",
    REQUEST_APPROVED: "Request approved",
    REQUEST_DENIED: "Request denied",
    HOST_SHUTDOWN: "Server shutting down",
}


DEFAULT_SUBJECT_TEMPLATE = "[%EVENT%] %VM_NAME%"
DEFAULT_BODY_TEMPLATE = (
    "%USER%: your VM \"%VM_NAME%\" had event %EVENT% at %TIME%. %DETAILS%"
)


def render_template(
    template: str, *, user: str, vm_name: str, event: str, details: str, time: str
) -> str:
    return (
        template.replace("%USER%", user)
        .replace("%VM_NAME%", vm_name)
        .replace("%EVENT%", event)
        .replace("%DETAILS%", details)
        .replace("%TIME%", time)
    )


def load_smtp_config(conn: sqlite3.Connection) -> dict[str, str]:
    return {
        key: db.get_setting(conn, f"smtp_{key}")
        for key in ("host", "port", "username", "password", "from", "tls")
    }


def send_email(smtp_cfg: dict[str, str], to: str, subject: str, body: str) -> None:
    msg = EmailMessage()
    msg["From"] = smtp_cfg.get("from", "")
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    host = smtp_cfg.get("host", "")
    port = int(smtp_cfg.get("port") or "587")
    use_tls = smtp_cfg.get("tls", "").strip().lower() in {"1", "true", "yes"}
    smtp_cls = smtplib.SMTP_SSL if port == 465 else smtplib.SMTP
    with smtp_cls(host, port, timeout=10) as smtp:
        if use_tls and port != 465:
            smtp.starttls()
        if smtp_cfg.get("username"):
            smtp.login(smtp_cfg["username"], smtp_cfg.get("password", ""))
        smtp.send_message(msg)


def send_webhook(url: str, payload: dict) -> None:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10):
        pass


def dispatch_alert(
    conn: sqlite3.Connection,
    user_id: int,
    event: str,
    vm_name: str = "",
    details: str = "",
) -> None:
    """Send `event` to every channel of a subscribed user; log each attempt."""
    if event not in db.get_subscriptions(conn, user_id):
        return
    user = db.get_user(conn, user_id)
    if user is None:
        return
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    ctx = dict(user=user.name, vm_name=vm_name, event=event, details=details, time=now)
    subject = render_template(
        db.get_setting(conn, "alert_subject_template") or DEFAULT_SUBJECT_TEMPLATE, **ctx
    )
    body = render_template(
        db.get_setting(conn, "alert_body_template") or DEFAULT_BODY_TEMPLATE, **ctx
    )
    smtp_cfg = load_smtp_config(conn)
    for channel in db.list_channels(conn, user_id):
        try:
            if channel.kind == "email":
                send_email(smtp_cfg, channel.target, subject, body)
            else:
                send_webhook(
                    channel.target,
                    {
                        "event": event,
                        "user": user.name,
                        "vm_name": vm_name,
                        "details": details,
                        "time": now,
                        "message": body,
                    },
                )
            db.add_alert_log(
                conn, user_id, event, channel.kind, channel.target, "ok"
            )
        except Exception as exc:
            db.add_alert_log(
                conn, user_id, event, channel.kind, channel.target,
                "error", str(exc),
            )


class AlertService:
    """Synchronous alert delivery with the same enqueue() signature as
    AlertDispatcher. Used as the fallback when background workers are off."""

    def __init__(self, db_path: str):
        self.db_path = db_path

    def enqueue(
        self, user_id: int, event: str, vm_name: str = "", details: str = ""
    ) -> None:
        conn = db.connect(self.db_path)
        try:
            dispatch_alert(conn, user_id, event, vm_name, details)
        finally:
            conn.close()


def map_docker_event(event: dict) -> tuple[str, str] | None:
    """Map a docker events entry to (alert event, container name), or None."""
    if event.get("Type") != "container":
        return None
    attrs = (event.get("Actor") or {}).get("Attributes") or {}
    name = attrs.get("name", "")
    if not name:
        return None
    action = event.get("Action")
    if action == "start":
        return (VM_STARTED, name)
    if action == "die":
        try:
            code = int(attrs.get("exitCode", "0"))
        except ValueError:
            code = 0
        return (VM_CRASHED if code != 0 else VM_STOPPED, name)
    return None


class AlertDispatcher:
    """Queue-backed alert delivery: enqueue() never blocks a request handler."""

    def __init__(self, db_path: str):
        self.db_path = db_path
        self._queue: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._worker, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def enqueue(
        self, user_id: int, event: str, vm_name: str = "", details: str = ""
    ) -> None:
        self._queue.put((user_id, event, vm_name, details))

    def flush(self) -> None:
        self._queue.join()

    def stop(self) -> None:
        self._queue.put(None)
        self._thread.join(timeout=5)
        self.flush()

    def _worker(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item is None:
                    return
                user_id, event, vm_name, details = item
                conn = db.connect(self.db_path)
                try:
                    dispatch_alert(conn, user_id, event, vm_name, details)
                finally:
                    conn.close()
            except Exception:
                pass  # a broken alert must never kill the worker
            finally:
                self._queue.task_done()


class DockerEventMonitor:
    """Watches the docker event stream and turns container start/die into alerts."""

    def __init__(self, docker_client, dispatcher, db_path: str):
        self._client = docker_client
        self._dispatcher = dispatcher
        self._db_path = db_path
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                stream = self._client.events(
                    decode=True,
                    filters={"type": "container", "event": ["start", "die"]},
                )
                for event in stream:
                    if self._stop.is_set():
                        return
                    self._handle(event)
                return  # stream closed normally
            except Exception:
                if self._stop.is_set():
                    return
                time.sleep(5)  # daemon hiccup; reconnect

    def _handle(self, event: dict) -> None:
        mapped = map_docker_event(event)
        if mapped is None:
            return
        event_key, name = mapped
        conn = db.connect(self._db_path)
        try:
            record = db.get_instance_record_by_name(conn, name)
        finally:
            conn.close()
        if record is None:
            return  # not a dvps-managed instance
        self._dispatcher.enqueue(record.user_id, event_key, name)
