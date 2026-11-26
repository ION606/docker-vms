"""Sync a user's SSH keys to their instances and router entries.

Called after any change to a user's keys or SSH password. Rebuilds, for
EVERY instance the user owns:

- the instance's /root/.ssh/authorized_keys (all user keys + router mapping key)
- the sshpiper route (key mode only when the user has no password; the
  password-wins rule from the router docs)
"""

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
    """Write the user's authorized_keys to each of their containers. A missing
    container is skipped; other failures raise."""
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
                continue  # container is gone; nothing to sync to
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
        route_keys = (
            []
            if user.password_hash
            else [k.public_key for k in db.list_keys(conn, user_id)]
        )
        for record in records:
            ssh_router.write_route(
                settings.router_dir, record.name, record.port, route_keys
            )


def set_password_on_instances(client: Any, records, password_hash: str) -> None:
    """Set (or clear with '!') the root password on every container in records.
    A missing container is skipped; other failures raise."""
    for record in records:
        try:
            docker_ops.set_instance_password(client, record.name, password_hash)
        except Exception:
            try:
                docker_ops.get_container(client, record.name)
            except Exception:
                continue  # container is gone; nothing to apply to
            raise
