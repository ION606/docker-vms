"""User-facing self-service routes, mounted under /u/."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Request

from .. import alerts, db, docker_ops, router as ssh_router, sync
from ..auth import (
    check_csrf,
    current_user_id,
    flash,
    hash_password,
    require_user,
    verify_password,
)
from ..docker_ops import ValidationError
from ..os_images import validate_os
from ..passwords import sha512_crypt
from ..web import get_db, get_docker, redirect, render

router = APIRouter(prefix="/u")

REQUEST_KINDS = {"memory", "cpu", "storage", "new_vm"}


def _get_user(request: Request, conn: sqlite3.Connection):
    uid = require_user(request)
    user = db.get_user(conn, uid)
    if user is None:
        request.session.pop("user_id", None)
        return None, redirect("/u/login")
    return user, None


@router.get("/login")
def login_page(request: Request):
    if current_user_id(request) is not None:
        return redirect("/u/")
    return render(request, "user_login.html")


@router.post("/login")
async def login(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    name = str(form.get("name", "")).strip()
    password = str(form.get("password", ""))
    user = db.get_user_by_name(conn, name)
    if user is not None and user.web_password_hash and verify_password(
        password, user.web_password_hash
    ):
        request.session.clear()
        request.session["user_id"] = user.id
        if user.must_change_password:
            request.session["force_pw_change"] = True
            return redirect("/u/force-password")
        return redirect("/u/")
    flash(request, "Invalid username or password.", "error")
    return redirect("/u/login")


@router.post("/logout")
async def logout(request: Request):
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    request.session.pop("user_id", None)
    return redirect("/u/login")


@router.get("/")
def dashboard(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    user, resp = _get_user(request, conn)
    if resp:
        return resp
    records = db.list_instances_for_user(conn, user.id)
    keys = db.list_keys(conn, user.id)
    requests = db.list_requests_for_user(conn, user.id)
    containers = {}
    if records:
        try:
            client = get_docker(request)
            containers = {
                c.name: c
                for c in docker_ops.list_containers(client, request.app.state.settings.images)
            }
        except Exception:
            containers = {}
    settings = request.app.state.settings
    vms = []
    for record in records:
        if settings.router_enabled and settings.router_host:
            hint = ssh_router.ssh_hint(
                settings.router_host, settings.router_port, record.name
            )
        else:
            hint = f"ssh -p {record.port} root@<this-server>"
        vms.append(
            {
                "record": record,
                "container": containers.get(record.name),
                "ssh_hint": hint,
            }
        )
    return render(
        request,
        "user_dash.html",
        user=user,
        vms=vms,
        keys=keys,
        requests=requests,
        alert_channels=db.list_channels(conn, user.id),
        subscriptions=db.get_subscriptions(conn, user.id),
        event_labels=alerts.EVENT_LABELS,
        base_url="/u",
    )


@router.post("/email")
async def update_email(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    user, resp = _get_user(request, conn)
    if resp:
        return resp
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    email = str(form.get("email", "")).strip()
    db.update_user(conn, user.id, email=email)
    flash(request, "Email updated.", "success")
    return redirect("/u/")


def _apply_web_password(
    request: Request, conn: sqlite3.Connection, user_id: int, new: str
) -> str | None:
    # sets web + SSH password; returns an error string if the SSH sync failed
    db.set_user_web_password(conn, user_id, hash_password(new))
    request.session.pop("force_pw_change", None)
    try:
        pw_hash = sha512_crypt(new)
        db.set_user_password(conn, user_id, pw_hash)
        records = db.list_instances_for_user(conn, user_id)
        if records:
            client = get_docker(request)
            sync.set_password_on_instances(client, records, pw_hash)
            sync.sync_user_keys(conn, user_id, client, request.app.state.settings)
    except Exception as exc:
        return str(exc)
    return None


@router.get("/force-password")
def force_password_page(request: Request):
    if not request.session.get("force_pw_change"):
        return redirect("/u/")
    return render(request, "user_force_password.html")


@router.post("/force-password")
async def force_password_change(
    request: Request, conn: sqlite3.Connection = Depends(get_db)
):
    uid = require_user(request)
    if not request.session.get("force_pw_change"):
        return redirect("/u/")
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    new = str(form.get("password", ""))
    confirm = str(form.get("confirm", ""))
    if len(new) < 8:
        flash(request, "Password must be at least 8 characters.", "error")
    elif new != confirm:
        flash(request, "Passwords do not match.", "error")
    else:
        err = _apply_web_password(request, conn, uid, new)
        if err:
            flash(request, f"Password updated, but the SSH password could not "
                           f"be synced to your VMs: {err}", "error")
        else:
            flash(request, "Password updated. It now works for both web and "
                           "SSH login.", "success")
        return redirect("/u/")
    return redirect("/u/force-password")


@router.post("/password")
async def change_web_password(
    request: Request, conn: sqlite3.Connection = Depends(get_db)
):
    user, resp = _get_user(request, conn)
    if resp:
        return resp
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    new = str(form.get("password", ""))
    confirm = str(form.get("confirm", ""))
    if len(new) < 8:
        flash(request, "Password must be at least 8 characters.", "error")
    elif new != confirm:
        flash(request, "Passwords do not match.", "error")
    else:
        err = _apply_web_password(request, conn, user.id, new)
        if err:
            flash(request, f"Web password updated, but the SSH password could "
                           f"not be synced to your VMs: {err}", "error")
        else:
            flash(request, "Web password updated (SSH password set to the same "
                           "value).", "success")
    return redirect("/u/")


@router.post("/ssh-password")
async def set_ssh_password(
    request: Request, conn: sqlite3.Connection = Depends(get_db)
):
    user, resp = _get_user(request, conn)
    if resp:
        return resp
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    password = str(form.get("password", ""))
    if len(password) < 8:
        flash(request, "Password must be at least 8 characters.", "error")
        return redirect("/u/")
    try:
        pw_hash = sha512_crypt(password)
        db.set_user_password(conn, user.id, pw_hash)
        records = db.list_instances_for_user(conn, user.id)
        if records:
            client = get_docker(request)
            sync.set_password_on_instances(client, records, pw_hash)
            sync.sync_user_keys(conn, user.id, client, request.app.state.settings)
        flash(
            request,
            "SSH password set. It works on the direct port and console. Via the "
            "SSH router your keys take precedence: key login keeps working, but "
            "the password itself is not accepted there.",
            "success",
        )
    except Exception as exc:
        flash(request, f"Could not set SSH password: {exc}", "error")
    return redirect("/u/")


@router.post("/ssh-password/clear")
async def clear_ssh_password(
    request: Request, conn: sqlite3.Connection = Depends(get_db)
):
    user, resp = _get_user(request, conn)
    if resp:
        return resp
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    if db.key_count(conn, user.id) == 0:
        flash(
            request,
            "Add an SSH key before removing your password, or you'll be locked out.",
            "error",
        )
        return redirect("/u/")
    try:
        db.set_user_password(conn, user.id, "")
        records = db.list_instances_for_user(conn, user.id)
        if records:
            client = get_docker(request)
            sync.set_password_on_instances(client, records, "!")
            sync.sync_user_keys(conn, user.id, client, request.app.state.settings)
        flash(request, "SSH password removed (key-only login).", "success")
    except Exception as exc:
        flash(request, f"Could not remove password: {exc}", "error")
    return redirect("/u/")


@router.post("/keys/add")
async def add_key(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    user, resp = _get_user(request, conn)
    if resp:
        return resp
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    try:
        public_key = docker_ops.validate_public_key(str(form.get("public_key", "")))
        name = str(form.get("name", "")).strip()[:64]
        db.add_key(conn, user.id, name, public_key)
        client = get_docker(request)
        sync.sync_user_keys(conn, user.id, client, request.app.state.settings)
        flash(request, "Key added and synced to your VM.", "success")
    except Exception as exc:
        flash(request, f"Could not add key: {exc}", "error")
    return redirect("/u/")


@router.post("/keys/{key_id}/remove")
async def remove_key(
    request: Request, key_id: int, conn: sqlite3.Connection = Depends(get_db)
):
    user, resp = _get_user(request, conn)
    if resp:
        return resp
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    if db.key_count(conn, user.id) <= 1 and not user.password_hash:
        flash(
            request,
            "You can't remove your last key while you have no SSH password; "
            "you'd be locked out.",
            "error",
        )
        return redirect("/u/")
    try:
        db.remove_key(conn, key_id, user.id)
        client = get_docker(request)
        sync.sync_user_keys(conn, user.id, client, request.app.state.settings)
        flash(request, "Key removed and synced to your VM.", "success")
    except Exception as exc:
        flash(request, f"Could not remove key: {exc}", "error")
    return redirect("/u/")


async def _instance_action(
    request: Request, conn: sqlite3.Connection, fn, success: str
):
    user, resp = _get_user(request, conn)
    if resp:
        return resp
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    name = str(form.get("instance", "")).strip()
    record = db.get_instance_record_by_name(conn, name)
    if record is None or record.user_id != user.id:
        flash(request, "That VM doesn't belong to you.", "error")
        return redirect("/u/")
    try:
        client = get_docker(request)
        fn(client, record.name)
        flash(request, success.format(name=record.name), "success")
    except Exception as exc:
        flash(request, f"Could not apply that action: {exc}", "error")
    return redirect("/u/")


@router.post("/instance/start")
async def instance_start(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    return await _instance_action(
        request, conn, docker_ops.start_instance, "'{name}' started."
    )


@router.post("/instance/stop")
async def instance_stop(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    return await _instance_action(
        request, conn, docker_ops.stop_instance, "'{name}' stopped (30s grace)."
    )


@router.post("/instance/restart")
async def instance_restart(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    return await _instance_action(
        request, conn, docker_ops.restart_instance, "'{name}' restarted."
    )


@router.post("/requests")
async def create_request(
    request: Request, conn: sqlite3.Connection = Depends(get_db)
):
    user, resp = _get_user(request, conn)
    if resp:
        return resp
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    kind = str(form.get("kind", ""))
    instance_name = str(form.get("instance", ""))
    details = str(form.get("details", "")).strip()[:500]
    if kind not in REQUEST_KINDS:
        flash(request, "Unknown request type.", "error")
        return redirect("/u/")
    own_names = {r.name for r in db.list_instances_for_user(conn, user.id)}
    os_key = ""
    if kind == "new_vm":
        instance_name = ""
        os_raw = str(form.get("os", "")).strip()
        try:
            os_key = validate_os(os_raw) if os_raw else ""
        except ValidationError as exc:
            flash(request, str(exc), "error")
            return redirect("/u/")
    elif instance_name not in own_names:
        flash(request, "That instance doesn't belong to you.", "error")
        return redirect("/u/")
    db.create_request(conn, user.id, kind, instance_name, details, os_key)
    flash(request, "Request sent to the admin.", "success")
    return redirect("/u/")


@router.post("/requests/{request_id}/note")
async def edit_request_note(
    request: Request, request_id: int, conn: sqlite3.Connection = Depends(get_db)
):
    user, resp = _get_user(request, conn)
    if resp:
        return resp
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    details = str(form.get("details", "")).strip()[:500]
    if db.update_request_details(conn, request_id, user.id, details):
        flash(request, "Note updated.", "success")
    else:
        flash(request, "That request can't be edited (not yours or already handled).", "error")
    return redirect("/u/")


@router.post("/requests/{request_id}/cancel")
async def cancel_request(
    request: Request, request_id: int, conn: sqlite3.Connection = Depends(get_db)
):
    user, resp = _get_user(request, conn)
    if resp:
        return resp
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    db.cancel_request(conn, request_id, user.id)
    flash(request, "Request cancelled.", "success")
    return redirect("/u/")


def _validate_channel(kind: str, target: str) -> str:
    target = target.strip()[:200]
    if kind == "email":
        if not target or "@" not in target or " " in target:
            raise ValidationError("Enter a valid email address.")
    elif kind == "webhook":
        if not target.startswith(("http://", "https://")):
            raise ValidationError("Webhook URL must start with http:// or https://.")
    else:
        raise ValidationError("Unknown channel type.")
    return target


@router.post("/alerts/channels/add")
async def add_alert_channel(
    request: Request, conn: sqlite3.Connection = Depends(get_db)
):
    user, resp = _get_user(request, conn)
    if resp:
        return resp
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    try:
        kind = str(form.get("kind", ""))
        target = _validate_channel(kind, str(form.get("target", "")))
        db.add_channel(conn, user.id, kind, target)
        flash(request, "Alert destination added.", "success")
    except ValidationError as exc:
        flash(request, str(exc), "error")
    return redirect("/u/")


@router.post("/alerts/channels/{channel_id}/remove")
async def remove_alert_channel(
    request: Request, channel_id: int, conn: sqlite3.Connection = Depends(get_db)
):
    user, resp = _get_user(request, conn)
    if resp:
        return resp
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    db.remove_channel(conn, channel_id, user.id)
    flash(request, "Alert destination removed.", "success")
    return redirect("/u/")


@router.post("/alerts/channels/{channel_id}/test")
async def test_alert_channel(
    request: Request, channel_id: int, conn: sqlite3.Connection = Depends(get_db)
):
    user, resp = _get_user(request, conn)
    if resp:
        return resp
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    channel = next(
        (c for c in db.list_channels(conn, user.id) if c.id == channel_id), None
    )
    if channel is None:
        flash(request, "That alert destination doesn't belong to you.", "error")
        return redirect("/u/")
    try:
        if channel.kind == "email":
            alerts.send_email(
                alerts.load_smtp_config(conn), channel.target,
                "dvps test alert", "This is a test alert from dvps.",
            )
        else:
            alerts.send_webhook(
                channel.target,
                {"event": "test", "user": user.name, "vm_name": "",
                 "details": "test", "time": "", "message": "dvps test alert"},
            )
        flash(request, f"Test sent to {channel.target}.", "success")
    except Exception as exc:
        flash(request, f"Test failed: {exc}", "error")
    return redirect("/u/")


@router.post("/alerts/subscriptions")
async def save_alert_subscriptions(
    request: Request, conn: sqlite3.Connection = Depends(get_db)
):
    user, resp = _get_user(request, conn)
    if resp:
        return resp
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    events = {
        str(e) for e in form.getlist("events") if str(e) in alerts.ALL_EVENTS
    }
    db.set_subscriptions(conn, user.id, events)
    flash(request, "Alert preferences saved.", "success")
    return redirect("/u/")
