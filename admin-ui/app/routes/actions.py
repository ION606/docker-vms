from __future__ import annotations

import math
import secrets
import sqlite3

from fastapi import APIRouter, Depends, Request

from .. import alerts, cpu_alloc, db, docker_ops, router as ssh_router, storage, sync
from ..auth import check_csrf, flash, hash_password, require_admin, verify_password
from ..passwords import sha512_crypt
from ..web import get_db, get_docker, redirect

router = APIRouter()


def _docker_error(exc: Exception) -> str:
    explanation = getattr(exc, "explanation", None)
    return str(explanation or exc)


def _storage_runner(request: Request):
    return getattr(request.app.state, "storage_runner", None)


def _alert(request: Request, user_id: int, event: str, vm_name: str = "",
           details: str = "") -> None:
    """Fire an alert; a broken alert system must never fail the admin action."""
    try:
        request.app.state.alerts.enqueue(user_id, event, vm_name, details)
    except Exception:
        pass


@router.post("/login")
async def login(request: Request):
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    password = str(form.get("password", ""))
    if verify_password(password, request.app.state.settings.password_hash):
        request.session.clear()
        request.session["admin"] = True
        return redirect("/")
    flash(request, "Wrong password.", "error")
    return redirect("/login")


@router.post("/logout")
async def logout(request: Request):
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    request.session.clear()
    return redirect("/login")


def _hash_password_field(form, field: str = "password") -> str:
    """Return a sha512-crypt hash for the form field, or '' if left blank."""
    password = str(form.get(field, "")).strip()
    if not password:
        return ""
    if len(password) < 8:
        raise docker_ops.ValidationError("Password must be at least 8 characters.")
    return sha512_crypt(password)


@router.post("/users/create")
async def create_user(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    require_admin(request)
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    try:
        name = docker_ops.validate_name(str(form.get("name", "")))
        key_raw = str(form.get("public_key", "")).strip()
        key = docker_ops.validate_public_key(key_raw) if key_raw else ""
        password_hash = _hash_password_field(form)
        if not key and not password_hash:
            raise docker_ops.ValidationError(
                "A user needs an SSH public key, a password, or both."
            )
        notes = str(form.get("notes", "")).strip()
        email = str(form.get("email", "")).strip()
        if db.get_user_by_name(conn, name):
            raise docker_ops.ValidationError(f"User '{name}' already exists.")
        web_password = str(form.get("web_password", "")).strip()
        generated = ""
        if not web_password:
            generated = secrets.token_urlsafe(9)
            web_password = generated
        if len(web_password) < 8:
            raise docker_ops.ValidationError(
                "Web password must be at least 8 characters."
            )
        # An auto-generated password is temporary by definition; it always
        # forces a change on first login.
        must_change = (
            form.get("must_change_web_password") == "on" or bool(generated)
        )
        user = db.create_user(conn, name, key, notes, password_hash)
        if email:
            db.update_user(conn, user.id, email=email)
        db.set_user_web_password(
            conn, user.id, hash_password(web_password), must_change=must_change
        )
        flash(request, f"User '{name}' created.", "success")
        if generated:
            flash(
                request,
                f"Temporary web password for '{name}': {generated}. Shown only "
                "this once; the user must change it on first login.",
                "info",
            )
    except Exception as exc:
        flash(request, _docker_error(exc), "error")
    return redirect("/")


@router.post("/users/{name}/update")
async def update_user(
    request: Request, name: str, conn: sqlite3.Connection = Depends(get_db)
):
    require_admin(request)
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    user = db.get_user_by_name(conn, name)
    if user is None:
        return redirect("/")
    try:
        notes = str(form.get("notes", "")).strip()
        email = str(form.get("email", "")).strip()
        db.update_user(conn, user.id, notes=notes, email=email)
        flash(request, f"User '{name}' updated.", "success")
    except Exception as exc:
        flash(request, _docker_error(exc), "error")
    return redirect(f"/users/{name}")


def _add_key_for(request: Request, conn, user, public_key: str, key_name: str) -> None:
    key = docker_ops.validate_public_key(public_key)
    db.add_key(conn, user.id, key_name[:64], key)
    client = get_docker(request)
    sync.sync_user_keys(conn, user.id, client, request.app.state.settings)


def _remove_key_for(request: Request, conn, user, key_id: int) -> None:
    if db.key_count(conn, user.id) <= 1 and not user.password_hash:
        raise docker_ops.ValidationError(
            f"Refusing to remove '{user.name}'s last key: they have no SSH "
            "password and would be locked out. Set a password first."
        )
    db.remove_key(conn, key_id, user.id)
    client = get_docker(request)
    sync.sync_user_keys(conn, user.id, client, request.app.state.settings)


@router.post("/users/{name}/keys/add")
async def admin_add_key(
    request: Request, name: str, conn: sqlite3.Connection = Depends(get_db)
):
    require_admin(request)
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    user = db.get_user_by_name(conn, name)
    if user is None:
        return redirect("/")
    try:
        _add_key_for(
            request, conn, user,
            str(form.get("public_key", "")), str(form.get("key_name", "")).strip(),
        )
        flash(request, "Key added and synced.", "success")
    except Exception as exc:
        flash(request, _docker_error(exc), "error")
    return redirect(f"/users/{name}")


@router.post("/users/{name}/keys/{key_id}/remove")
async def admin_remove_key(
    request: Request, name: str, key_id: int, conn: sqlite3.Connection = Depends(get_db)
):
    require_admin(request)
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    user = db.get_user_by_name(conn, name)
    if user is None:
        return redirect("/")
    try:
        _remove_key_for(request, conn, user, key_id)
        flash(request, "Key removed and synced.", "success")
    except Exception as exc:
        flash(request, _docker_error(exc), "error")
    return redirect(f"/users/{name}")


@router.post("/users/{name}/set-password")
async def set_user_password(
    request: Request, name: str, conn: sqlite3.Connection = Depends(get_db)
):
    require_admin(request)
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    user = db.get_user_by_name(conn, name)
    if user is None:
        return redirect("/")
    try:
        password_hash = _hash_password_field(form)
        if not password_hash:
            raise docker_ops.ValidationError("Password field was empty.")
        db.set_user_password(conn, user.id, password_hash)
        records = db.list_instances_for_user(conn, user.id)
        applied = False
        if records:
            client = get_docker(request)
            sync.set_password_on_instances(client, records, password_hash)
            sync.sync_user_keys(conn, user.id, client, request.app.state.settings)
            applied = True
        flash(
            request,
            f"Password set for '{name}'"
            + (" and applied to their running instances." if applied
               else ". It will apply when their instance is created."),
            "success",
        )
    except Exception as exc:
        flash(request, _docker_error(exc), "error")
    return redirect(f"/users/{name}")


@router.post("/users/{name}/clear-password")
async def clear_user_password(
    request: Request, name: str, conn: sqlite3.Connection = Depends(get_db)
):
    require_admin(request)
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    user = db.get_user_by_name(conn, name)
    if user is None:
        return redirect("/")
    try:
        if db.key_count(conn, user.id) == 0:
            raise docker_ops.ValidationError(
                f"Refusing to remove '{name}'s password: they have no SSH key and "
                "would be locked out. Add a public key first."
            )
        db.set_user_password(conn, user.id, "")
        records = db.list_instances_for_user(conn, user.id)
        if records:
            client = get_docker(request)
            sync.set_password_on_instances(client, records, "!")
            sync.sync_user_keys(conn, user.id, client, request.app.state.settings)
        flash(request, f"Password removed for '{name}' (key-only login).", "success")
    except Exception as exc:
        flash(request, _docker_error(exc), "error")
    return redirect(f"/users/{name}")


@router.post("/users/{name}/set-web-password")
async def set_web_password(
    request: Request, name: str, conn: sqlite3.Connection = Depends(get_db)
):
    require_admin(request)
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    user = db.get_user_by_name(conn, name)
    if user is None:
        return redirect("/")
    password = str(form.get("password", "")).strip()
    if len(password) < 8:
        flash(request, "Password must be at least 8 characters.", "error")
    else:
        must_change = form.get("must_change") == "on"
        db.set_user_web_password(
            conn, user.id, hash_password(password), must_change=must_change
        )
        suffix = " They must change it on first login." if must_change else ""
        flash(
            request,
            f"Web password set for '{name}'. They can log in at /u/login.{suffix}",
            "success",
        )
    return redirect(f"/users/{name}")


@router.post("/users/{name}/clear-web-password")
async def clear_web_password(
    request: Request, name: str, conn: sqlite3.Connection = Depends(get_db)
):
    require_admin(request)
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    user = db.get_user_by_name(conn, name)
    if user is None:
        return redirect("/")
    db.set_user_web_password(conn, user.id, "")
    flash(request, f"Web access disabled for '{name}'.", "success")
    return redirect(f"/users/{name}")


@router.post("/users/{name}/delete")
async def delete_user(
    request: Request, name: str, conn: sqlite3.Connection = Depends(get_db)
):
    require_admin(request)
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    user = db.get_user_by_name(conn, name)
    if user is None:
        return redirect("/")
    action = str(form.get("instance_action", "keep"))
    delete_volume = form.get("delete_volume") == "on"
    records = db.list_instances_for_user(conn, user.id)
    try:
        if action in {"stop", "remove"}:
            client = get_docker(request)
            for record in records:
                if action == "stop":
                    try:
                        docker_ops.stop_instance(client, record.name)
                    except Exception:
                        continue  # container already gone
                else:
                    docker_ops.remove_instance(client, record.name, delete_volume)
                    if record.storage and delete_volume:
                        storage.remove(
                            record.name,
                            base=request.app.state.settings.storage_dir,
                            runner=_storage_runner(request),
                        )
                    db.delete_instance_record(conn, record.name)
                    _alert(request, user.id, alerts.VM_REMOVED, record.name)
                    if request.app.state.settings.router_enabled:
                        ssh_router.remove_route(
                            request.app.state.settings.router_dir, record.name
                        )
        db.delete_user(conn, user.id)
        flash(request, f"User '{name}' deleted (instance action: {action}).", "success")
    except Exception as exc:
        flash(request, _docker_error(exc), "error")
    return redirect("/")


@router.post("/instances/create")
async def create_instance(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    require_admin(request)
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    settings = request.app.state.settings
    try:
        user_id = int(str(form.get("user_id", "")))
        user = db.get_user(conn, user_id)
        if user is None:
            raise docker_ops.ValidationError("Pick a valid user.")
        label = str(form.get("label", "")).strip().lower()
        if label:
            name = docker_ops.validate_name(f"{user.name}-{label}")
            if db.get_instance_record_by_name(conn, name) is not None:
                raise docker_ops.ValidationError(f"Instance '{name}' already exists.")
            if db.get_user_by_name(conn, name) is not None:
                raise docker_ops.ValidationError(
                    f"'{name}' is a user's login name; pick a different label."
                )
        else:
            name = user.name
            if db.get_instance_record_by_name(conn, name) is not None:
                raise docker_ops.ValidationError(
                    f"'{user.name}' already has an instance named '{name}'; "
                    "give the new one a label."
                )
        memory = docker_ops.validate_memory(str(form.get("memory") or settings.memory))
        try:
            cpus = float(str(form.get("cpus") or settings.cpus))
        except ValueError:
            raise docker_ops.ValidationError("CPU count must be a number.")
        if cpus <= 0 or cpus > 64:
            raise docker_ops.ValidationError("CPU count must be between 0 and 64.")

        client = get_docker(request)
        try:
            docker_ops.get_container(client, name)
        except Exception:
            pass
        else:
            raise docker_ops.ValidationError(f"A container named '{name}' already exists.")
        port_raw = str(form.get("port", "")).strip()
        db_ports = {r.port for r in db.list_instance_records(conn)}
        if port_raw:
            port = int(port_raw)
            if not (settings.port_range_start <= port <= settings.port_range_end):
                raise docker_ops.ValidationError(
                    f"Port must be within {settings.port_range_start}-{settings.port_range_end}."
                )
            if port in docker_ops.used_ports(client) or port in db_ports:
                raise docker_ops.ValidationError(f"Port {port} is already in use.")
        else:
            port = docker_ops.allocate_port(
                client, db_ports, settings.port_range_start, settings.port_range_end
            )

        keys = [k.public_key for k in db.list_keys(conn, user.id)]
        authorized = "\n".join(keys)
        if settings.router_enabled and keys:
            authorized += "\n" + ssh_router.mapping_public_key(settings.router_dir)

        runner = _storage_runner(request)
        storage_size = ""
        if settings.storage_quota:
            storage_size = storage.parse_size(
                str(form.get("storage", "")).strip() or settings.storage_default
            )
            storage.create(name, storage_size, base=settings.storage_dir, runner=runner)
        root_bind = (
            str(storage.mount_path(name, settings.storage_dir)) if storage_size else ""
        )

        cpuset = ""
        if settings.cpu_pin:
            used = cpu_alloc.used_cpusets(db.list_instance_records(conn))
            cores = cpu_alloc.read_topology()
            cpuset = cpu_alloc.allocate_cpuset(cores, used, math.ceil(cpus))

        try:
            docker_ops.create_instance(
                client,
                image=settings.image,
                name=name,
                port=port,
                public_key=authorized,
                password_hash=user.password_hash,
                memory=memory,
                cpus=cpus,
                pids_limit=settings.pids_limit,
                runtime=settings.runtime,
                security_opt=settings.security_opt,
                user_name=user.name,
                lxcfs=settings.lxcfs,
                root_bind=root_bind,
                hide_devices=settings.hide_devices,
                cpuset=cpuset,
            )
        except Exception:
            if storage_size:
                storage.remove(name, base=settings.storage_dir, runner=runner)
            raise
        db.create_instance_record(conn, name, user.id, port, memory, cpus, storage_size, cpuset)
        _alert(request, user.id, alerts.VM_CREATED, name)

        hint = f"ssh -p {port} root@<this-server>"
        if settings.router_enabled:
            # sshpiper routes are single-mode: with key material the route
            # is publickey-only, without it password-passthrough-only. Keys
            # always win when the user has any.
            ssh_router.write_route(settings.router_dir, name, port, keys)
            if settings.router_host:
                hint = ssh_router.ssh_hint(
                    settings.router_host, settings.router_port, name
                )
        flash(
            request,
            f"Instance '{name}' created on port {port}. Connect with: {hint}",
            "success",
        )
        return redirect(f"/instances/{name}")
    except ValueError as exc:
        flash(request, f"Invalid input: {exc}", "error")
    except Exception as exc:
        flash(request, _docker_error(exc), "error")
    return redirect("/")


def _simple_action(request: Request, name: str, fn, success: str):
    require_admin(request)
    try:
        client = get_docker(request)
        fn(client, name)
        flash(request, success, "success")
    except Exception as exc:
        flash(request, _docker_error(exc), "error")
    return redirect(f"/instances/{name}")


@router.post("/instances/{name}/start")
async def start(request: Request, name: str):
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    return _simple_action(request, name, docker_ops.start_instance, f"'{name}' started.")


@router.post("/instances/{name}/stop")
async def stop(request: Request, name: str):
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    return _simple_action(
        request, name, docker_ops.stop_instance, f"'{name}' stopped (30s grace)."
    )


@router.post("/instances/{name}/restart")
async def restart(request: Request, name: str):
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    return _simple_action(
        request, name, docker_ops.restart_instance, f"'{name}' restarted."
    )


@router.post("/instances/{name}/restart-policy")
async def restart_policy(request: Request, name: str):
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    enabled = form.get("enabled") == "on"
    return _simple_action(
        request,
        name,
        lambda client, n: docker_ops.set_restart_policy(client, n, enabled),
        f"Restart policy for '{name}' set to {'unless-stopped' if enabled else 'no'}.",
    )


@router.post("/instances/{name}/limits")
async def limits(
    request: Request, name: str, conn: sqlite3.Connection = Depends(get_db)
):
    require_admin(request)
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    try:
        memory = docker_ops.validate_memory(str(form.get("memory", "")))
        cpus = float(str(form.get("cpus", "")))
        if cpus <= 0 or cpus > 64:
            raise docker_ops.ValidationError("CPU count must be between 0 and 64.")
        settings = request.app.state.settings
        cpuset = ""
        if settings.cpu_pin:
            # reallocate excluding this instance's current pin
            records = [r for r in db.list_instance_records(conn) if r.name != name]
            used = cpu_alloc.used_cpusets(records)
            cores = cpu_alloc.read_topology()
            cpuset = cpu_alloc.allocate_cpuset(cores, used, math.ceil(cpus))
        client = get_docker(request)
        docker_ops.update_limits(client, name, memory, cpus, cpuset)
        db.update_instance_limits(conn, name, memory, cpus, cpuset)
        flash(request, f"Limits for '{name}' set to {memory} / {cpus} CPUs"
              + (f" (pinned to {cpuset})." if cpuset else "."), "success")
    except Exception as exc:
        flash(request, _docker_error(exc), "error")
    return redirect(f"/instances/{name}")


@router.post("/instances/{name}/storage")
async def resize_storage(
    request: Request, name: str, conn: sqlite3.Connection = Depends(get_db)
):
    require_admin(request)
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    settings = request.app.state.settings
    record = db.get_instance_record_by_name(conn, name)
    if record is None or not record.storage:
        flash(request, f"Instance '{name}' has no quota-managed storage.", "error")
        return redirect(f"/instances/{name}")
    try:
        new_size = storage.parse_size(str(form.get("size", "")))
        current = storage.size_bytes(record.storage)
        target = storage.size_bytes(new_size)
        runner = _storage_runner(request)
        if target == current:
            flash(request, "Size unchanged.", "info")
        elif target > current:
            storage.grow(name, new_size, base=settings.storage_dir, runner=runner)
            db.update_instance_storage(conn, name, new_size)
            flash(request, f"Storage for '{name}' grew to {new_size} (online).", "success")
        else:
            client = get_docker(request)
            docker_ops.stop_instance(client, name)
            try:
                storage.shrink(name, new_size, base=settings.storage_dir, runner=runner)
            finally:
                docker_ops.start_instance(client, name)
            db.update_instance_storage(conn, name, new_size)
            flash(
                request,
                f"Storage for '{name}' shrank to {new_size} (container was stopped briefly).",
                "success",
            )
    except Exception as exc:
        flash(request, _docker_error(exc), "error")
    return redirect(f"/instances/{name}")


@router.post("/instances/{name}/remove")
async def remove(
    request: Request, name: str, conn: sqlite3.Connection = Depends(get_db)
):
    require_admin(request)
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    if str(form.get("confirm", "")) != name:
        flash(request, f"Type the instance name to confirm removal of '{name}'.", "error")
        return redirect(f"/instances/{name}")
    delete_volume = form.get("delete_volume") == "on"
    try:
        record = db.get_instance_record_by_name(conn, name)
        client = get_docker(request)
        docker_ops.remove_instance(client, name, delete_volume)
        db.delete_instance_record(conn, name)
        if record is not None:
            _alert(request, record.user_id, alerts.VM_REMOVED, name)
        if request.app.state.settings.router_enabled:
            ssh_router.remove_route(request.app.state.settings.router_dir, name)
        if record is not None and record.storage and delete_volume:
            storage.remove(
                name,
                base=request.app.state.settings.storage_dir,
                runner=_storage_runner(request),
            )
        flash(
            request,
            f"Instance '{name}' removed"
            + (" including its /root volume." if delete_volume else " (volume kept)."),
            "success",
        )
        return redirect("/")
    except Exception as exc:
        flash(request, _docker_error(exc), "error")
        return redirect(f"/instances/{name}")


@router.post("/alerts/settings")
async def save_alert_settings(
    request: Request, conn: sqlite3.Connection = Depends(get_db)
):
    require_admin(request)
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    for key in ("smtp_host", "smtp_port", "smtp_username", "smtp_from",
                "alert_subject_template", "alert_body_template"):
        db.set_setting(conn, key, str(form.get(key, "")).strip())
    db.set_setting(conn, "smtp_tls", "on" if form.get("smtp_tls") == "on" else "")
    password = str(form.get("smtp_password", "")).strip()
    if password:  # blank keeps the stored password
        db.set_setting(conn, "smtp_password", password)
    flash(request, "Alert settings saved.", "success")
    return redirect("/alerts")


@router.post("/alerts/test")
async def send_test_email(
    request: Request, conn: sqlite3.Connection = Depends(get_db)
):
    require_admin(request)
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    to = str(form.get("to", "")).strip()
    if not to or "@" not in to:
        flash(request, "Enter a valid email address for the test.", "error")
        return redirect("/alerts")
    try:
        alerts.send_email(
            alerts.load_smtp_config(conn), to,
            "dvps test alert", "This is a test alert from your dvps admin panel.",
        )
        flash(request, f"Test email sent to {to}.", "success")
    except Exception as exc:
        flash(request, f"Test email failed: {exc}", "error")
    return redirect("/alerts")


@router.post("/requests/{request_id}/done")
async def request_done(
    request: Request, request_id: int, conn: sqlite3.Connection = Depends(get_db)
):
    require_admin(request)
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    note = str(form.get("admin_note", "")).strip()[:500]
    req = db.get_request(conn, request_id)
    db.set_request_status(conn, request_id, "done", note)
    if req is not None:
        _alert(request, req.user_id, alerts.REQUEST_APPROVED, req.instance_name, note)
    flash(request, "Request marked done.", "success")
    return redirect("/")


@router.post("/requests/{request_id}/deny")
async def request_deny(
    request: Request, request_id: int, conn: sqlite3.Connection = Depends(get_db)
):
    require_admin(request)
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    note = str(form.get("admin_note", "")).strip()[:500]
    req = db.get_request(conn, request_id)
    db.set_request_status(conn, request_id, "denied", note)
    if req is not None:
        _alert(request, req.user_id, alerts.REQUEST_DENIED, req.instance_name, note)
    flash(request, "Request denied.", "success")
    return redirect("/")
