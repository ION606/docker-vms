"""Sync a user's SSH keys to their instance and router entry.

Called after any change to a user's keys or SSH password. Rebuilds:

- the instance's /root/.ssh/authorized_keys (all user keys + router mapping key)
- the sshpiper route (key mode only when the user has no password; the
  password-wins rule from the router docs)
"""

from __future__ import annotations

import sqlite3
from typing import Any

from . import db, docker_ops
from . import router as ssh_router


def sync_user_keys(conn: sqlite3.Connection, user_id: int, client: Any, settings) -> None:
    user = db.get_user(conn, user_id)
    if user is None:
        return
    record = db.get_instance_for_user(conn, user_id)
    if record is None:
        return

    keys = [k.public_key for k in db.list_keys(conn, user_id)]

    if keys:
        authorized = "\n".join(keys)
        if settings.router_enabled:
            authorized += "\n" + ssh_router.mapping_public_key(settings.router_dir)
        docker_ops.replace_key(client, record.name, authorized)

    if settings.router_enabled:
        route_keys = [] if user.password_hash else keys
        ssh_router.write_route(settings.router_dir, record.name, record.port, route_keys)
