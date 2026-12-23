"""Push a user's SSH keys and password to their containers and router routes."""

from __future__ import annotations

import sqlite3
from typing import Any

from . import db, docker_ops
from . import router as ssh_router


def sync_instance_authorized_keys(
    conn: sqlite3.Connection,
    user_id: int,
    client: Any,
    settings,
    records,
) -> None:
    keys = [k.public_key for k in db.list_keys(conn, user_id)]
    if not keys:
        return
    authorized = "\n".join(keys)
    if settings.router_enabled:
        authorized += "\n" + ssh_router.mapping_public_key(settings.router_dir)
    for record in records:
        try:
            docker_ops.replace_key(client, record.name, authorized)
        except Exception:
            try:
                docker_ops.get_container(client, record.name)
            except Exception:
                continue  # container is gone
            raise


def sync_user_keys(conn: sqlite3.Connection, user_id: int, client: Any, settings) -> None:
    user = db.get_user(conn, user_id)
    if user is None:
        return
    records = db.list_instances_for_user(conn, user_id)
    if not records:
        return

    sync_instance_authorized_keys(conn, user_id, client, settings, records)

    if settings.router_enabled:
        # sshpiper workingdir routes are key-only if authorized_keys exists,
        # password-passthrough if it doesn't.
        route_keys = [k.public_key for k in db.list_keys(conn, user_id)]
        for record in records:
            ssh_router.write_route(
                settings.router_dir, record.name, record.port, route_keys
            )


def sync_all_routes(conn: sqlite3.Connection, settings) -> None:
    if not settings.router_enabled:
        return
    keys_cache: dict[int, list[str]] = {}
    for record in db.list_instance_records(conn):
        if record.user_id not in keys_cache:
            keys_cache[record.user_id] = [
                k.public_key for k in db.list_keys(conn, record.user_id)
            ]
        ssh_router.write_route(
            settings.router_dir, record.name, record.port, keys_cache[record.user_id]
        )


def set_password_on_instances(client: Any, records, password_hash: str) -> None:
    for record in records:
        try:
            docker_ops.set_instance_password(client, record.name, password_hash)
        except Exception:
            try:
                docker_ops.get_container(client, record.name)
            except Exception:
                continue  # container is gone
            raise
