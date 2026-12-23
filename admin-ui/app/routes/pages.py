from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from .. import alerts as alerts_mod, db, docker_ops, router as ssh_router, storage as storage_mod
from ..auth import current_user_id, is_admin, require_admin
from ..web import get_db, get_docker, redirect, render

router = APIRouter()


def _merge_instances(containers, records):
    by_name = {r.name: r for r in records}
    merged = []
    for c in containers:
        rec = by_name.get(c.name)
        merged.append({"container": c, "record": rec})
    return merged


def _dashboard_ctx(request: Request, conn: sqlite3.Connection) -> dict[str, Any]:
    docker_error = None
    containers = []
    try:
        client = get_docker(request)
        containers = docker_ops.list_containers(client, request.app.state.settings.images)
    except Exception as exc:
        docker_error = str(exc)

    users = db.list_users(conn)
    users_by_id = {u.id: u for u in users}
    records = db.list_instance_records(conn)
    instance_counts: dict[int, int] = {}
    for r in records:
        instance_counts[r.user_id] = instance_counts.get(r.user_id, 0) + 1
    pending = [
        {"request": r, "user": users_by_id.get(r.user_id)}
        for r in db.list_pending_requests(conn)
    ]
    key_counts = {u.id: db.key_count(conn, u.id) for u in users}
    return {
        "instances": _merge_instances(containers, records),
        "users": users,
        "key_counts": key_counts,
        "instance_counts": instance_counts,
        "pending_requests": pending,
        "docker_error": docker_error,
        "port_range": (
            request.app.state.settings.port_range_start,
            request.app.state.settings.port_range_end,
        ),
    }


@router.get("/login")
def login_page(request: Request):
    if is_admin(request):
        return redirect("/")
    return render(request, "login.html")


@router.get("/")
def home(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    if is_admin(request):
        return render(request, "dashboard.html", **_dashboard_ctx(request, conn))
    if current_user_id(request) is not None:
        return redirect("/u/")
    return render(request, "home.html")


@router.get("/alerts")
def alerts_page(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    require_admin(request)
    smtp = alerts_mod.load_smtp_config(conn)
    has_smtp_password = bool(smtp.pop("password"))
    return render(
        request,
        "alerts.html",
        smtp=smtp,
        has_smtp_password=has_smtp_password,
        subject_tpl=db.get_setting(conn, "alert_subject_template"),
        body_tpl=db.get_setting(conn, "alert_body_template"),
        default_subject=alerts_mod.DEFAULT_SUBJECT_TEMPLATE,
        default_body=alerts_mod.DEFAULT_BODY_TEMPLATE,
        log=db.list_alert_log(conn),
    )


@router.get("/partials/instances")
def instances_partial(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    require_admin(request)
    ctx = _dashboard_ctx(request, conn)
    return render(request, "partials/_instances_table.html", **ctx)


@router.get("/users/{name}")
def user_detail(
    request: Request, name: str, conn: sqlite3.Connection = Depends(get_db)
):
    require_admin(request)
    user = db.get_user_by_name(conn, name)
    if user is None:
        return redirect("/")
    records = db.list_instances_for_user(conn, user.id)
    containers = {}
    try:
        client = get_docker(request)
        containers = {
            c.name: c
            for c in docker_ops.list_containers(client, request.app.state.settings.images)
        }
    except Exception:
        containers = {}
    instances = []
    for record in records:
        stats = None
        if record.name in containers:
            try:
                stats = docker_ops.container_stats(client, record.name)
            except Exception:
                stats = None
        instances.append(
            {"record": record, "container": containers.get(record.name), "stats": stats}
        )
    return render(
        request,
        "user.html",
        user=user,
        instances=instances,
        keys=db.list_keys(conn, user.id),
        user_requests=db.list_requests_for_user(conn, user.id),
        router_enabled=request.app.state.settings.router_enabled,
    )


@router.get("/instances/{name}")
def instance_detail(
    request: Request, name: str, conn: sqlite3.Connection = Depends(get_db)
):
    require_admin(request)
    record = db.get_instance_record_by_name(conn, name)
    owner = db.get_user(conn, record.user_id) if record else None
    info = None
    stats = None
    logs = None
    error = None
    try:
        client = get_docker(request)
        infos = {
            c.name: c
            for c in docker_ops.list_containers(client, request.app.state.settings.images)
        }
        info = infos.get(name)
        if info is None:
            error = f"No container named '{name}' exists."
        else:
            stats = docker_ops.container_stats(client, name)
            logs = docker_ops.tail_logs(client, name, tail=100)
    except Exception as exc:
        error = str(exc)
    settings = request.app.state.settings
    ssh_hint = None
    if settings.router_enabled and settings.router_host:
        ssh_hint = ssh_router.ssh_hint(settings.router_host, settings.router_port, name)
    storage_usage = None
    if record is not None and record.storage:
        storage_usage = storage_mod.usage(name, settings.storage_dir)
    return render(
        request,
        "instance.html",
        name=name,
        ssh_hint=ssh_hint,
        storage_usage=storage_usage,
        record=record,
        owner=owner,
        container=info,
        stats=stats,
        logs=logs,
        tail=100,
        error=error,
    )


@router.get("/instances/{name}/logs")
def instance_logs(
    request: Request, name: str, tail: int = 100
):
    require_admin(request)
    tail = max(1, min(tail, 2000))
    try:
        client = get_docker(request)
        logs = docker_ops.tail_logs(client, name, tail=tail)
    except Exception as exc:
        logs = f"(could not read logs: {exc})"
    return render(request, "partials/_logs.html", name=name, logs=logs, tail=tail)


@router.get("/instances/{name}/backup")
def instance_backup(
    request: Request, name: str, conn: sqlite3.Connection = Depends(get_db)
):
    require_admin(request)
    client = get_docker(request)
    record = db.get_instance_record_by_name(conn, name)
    if record is not None and record.storage:
        source = str(storage_mod.mount_path(name, request.app.state.settings.storage_dir))
    else:
        source = f"{name}-root"
    stream = docker_ops.stream_backup(client, source)
    return StreamingResponse(
        stream,
        media_type="application/gzip",
        headers={
            "Content-Disposition": f'attachment; filename="{name}-root-backup.tar.gz"'
        },
    )
