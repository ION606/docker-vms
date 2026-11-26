from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .models import InstanceRecord, Key, Request, User

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    public_key TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    web_password_hash TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS keys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL DEFAULT '',
    public_key TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS instances (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    port INTEGER NOT NULL,
    memory TEXT NOT NULL,
    cpus REAL NOT NULL,
    storage TEXT NOT NULL DEFAULT '',
    cpuset TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    instance_name TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL CHECK(kind IN ('memory', 'cpu', 'storage', 'new_vm')),
    details TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'done', 'denied')),
    admin_note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    handled_at TEXT NOT NULL DEFAULT ''
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(db_path: str) -> sqlite3.Connection:
    if db_path != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    cols = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
    if "password_hash" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN password_hash TEXT NOT NULL DEFAULT ''")
    if "email" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN email TEXT NOT NULL DEFAULT ''")
    if "web_password_hash" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN web_password_hash TEXT NOT NULL DEFAULT ''")
    inst_cols = {row[1] for row in conn.execute("PRAGMA table_info(instances)")}
    if "storage" not in inst_cols:
        conn.execute("ALTER TABLE instances ADD COLUMN storage TEXT NOT NULL DEFAULT ''")
    if "cpuset" not in inst_cols:
        conn.execute("ALTER TABLE instances ADD COLUMN cpuset TEXT NOT NULL DEFAULT ''")
    conn.commit()
    # move legacy single-key field into the keys table
    for row in conn.execute(
        "SELECT u.id, u.public_key FROM users u"
        " WHERE u.public_key != ''"
        " AND NOT EXISTS (SELECT 1 FROM keys k WHERE k.user_id = u.id)"
    ):
        conn.execute(
            "INSERT INTO keys (user_id, name, public_key, created_at)"
            " VALUES (?, 'migrated', ?, ?)",
            (row["id"], row["public_key"], _now()),
        )
    conn.commit()


def _user(row: sqlite3.Row) -> User:
    return User(
        id=row["id"],
        name=row["name"],
        public_key=row["public_key"],
        password_hash=row["password_hash"],
        notes=row["notes"],
        created_at=row["created_at"],
        email=row["email"],
        web_password_hash=row["web_password_hash"],
    )


def _key(row: sqlite3.Row) -> Key:
    return Key(
        id=row["id"],
        user_id=row["user_id"],
        name=row["name"],
        public_key=row["public_key"],
        created_at=row["created_at"],
    )


def _request(row: sqlite3.Row) -> Request:
    return Request(
        id=row["id"],
        user_id=row["user_id"],
        instance_name=row["instance_name"],
        kind=row["kind"],
        details=row["details"],
        status=row["status"],
        admin_note=row["admin_note"],
        created_at=row["created_at"],
        handled_at=row["handled_at"],
    )


def _instance(row: sqlite3.Row) -> InstanceRecord:
    return InstanceRecord(
        id=row["id"],
        name=row["name"],
        user_id=row["user_id"],
        port=row["port"],
        memory=row["memory"],
        cpus=row["cpus"],
        created_at=row["created_at"],
        storage=row["storage"],
        cpuset=row["cpuset"],
    )


# --- users ---


def create_user(
    conn: sqlite3.Connection,
    name: str,
    public_key: str = "",
    notes: str = "",
    password_hash: str = "",
) -> User:
    cur = conn.execute(
        "INSERT INTO users (name, public_key, password_hash, notes, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (name, "", password_hash, notes, _now()),
    )
    conn.commit()
    user = get_user(conn, cur.lastrowid)
    if public_key:
        add_key(conn, user.id, "initial", public_key)
        user = get_user(conn, user.id)
    return user


def get_user(conn: sqlite3.Connection, user_id: int) -> User | None:
    row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return _user(row) if row else None


def get_user_by_name(conn: sqlite3.Connection, name: str) -> User | None:
    row = conn.execute("SELECT * FROM users WHERE name = ?", (name,)).fetchone()
    return _user(row) if row else None


def list_users(conn: sqlite3.Connection) -> list[User]:
    rows = conn.execute("SELECT * FROM users ORDER BY name").fetchall()
    return [_user(r) for r in rows]


def update_user(
    conn: sqlite3.Connection,
    user_id: int,
    notes: str | None = None,
    email: str | None = None,
) -> None:
    if notes is not None:
        conn.execute("UPDATE users SET notes = ? WHERE id = ?", (notes, user_id))
    if email is not None:
        conn.execute("UPDATE users SET email = ? WHERE id = ?", (email, user_id))
    conn.commit()


def set_user_password(conn: sqlite3.Connection, user_id: int, password_hash: str) -> None:
    conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (password_hash, user_id))
    conn.commit()


def set_user_web_password(conn: sqlite3.Connection, user_id: int, web_hash: str) -> None:
    conn.execute(
        "UPDATE users SET web_password_hash = ? WHERE id = ?", (web_hash, user_id)
    )
    conn.commit()


def delete_user(conn: sqlite3.Connection, user_id: int) -> None:
    conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
    conn.commit()


# --- keys ---


def list_keys(conn: sqlite3.Connection, user_id: int) -> list[Key]:
    rows = conn.execute(
        "SELECT * FROM keys WHERE user_id = ? ORDER BY id", (user_id,)
    ).fetchall()
    return [_key(r) for r in rows]


def add_key(conn: sqlite3.Connection, user_id: int, name: str, public_key: str) -> Key:
    cur = conn.execute(
        "INSERT INTO keys (user_id, name, public_key, created_at) VALUES (?, ?, ?, ?)",
        (user_id, name, public_key, _now()),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM keys WHERE id = ?", (cur.lastrowid,)).fetchone()
    return _key(row)


def remove_key(conn: sqlite3.Connection, key_id: int, user_id: int) -> None:
    conn.execute("DELETE FROM keys WHERE id = ? AND user_id = ?", (key_id, user_id))
    conn.commit()


def key_count(conn: sqlite3.Connection, user_id: int) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM keys WHERE user_id = ?", (user_id,)
    ).fetchone()[0]


# --- instances ---


def create_instance_record(
    conn: sqlite3.Connection, name: str, user_id: int, port: int, memory: str, cpus: float,
    storage: str = "", cpuset: str = "",
) -> InstanceRecord:
    cur = conn.execute(
        "INSERT INTO instances (name, user_id, port, memory, cpus, storage, cpuset, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (name, user_id, port, memory, cpus, storage, cpuset, _now()),
    )
    conn.commit()
    return get_instance_record(conn, cur.lastrowid)


def get_instance_record(conn: sqlite3.Connection, instance_id: int) -> InstanceRecord | None:
    row = conn.execute("SELECT * FROM instances WHERE id = ?", (instance_id,)).fetchone()
    return _instance(row) if row else None


def get_instance_record_by_name(conn: sqlite3.Connection, name: str) -> InstanceRecord | None:
    row = conn.execute("SELECT * FROM instances WHERE name = ?", (name,)).fetchone()
    return _instance(row) if row else None


def list_instances_for_user(conn: sqlite3.Connection, user_id: int) -> list[InstanceRecord]:
    rows = conn.execute(
        "SELECT * FROM instances WHERE user_id = ? ORDER BY name", (user_id,)
    ).fetchall()
    return [_instance(r) for r in rows]


def list_instance_records(conn: sqlite3.Connection) -> list[InstanceRecord]:
    rows = conn.execute("SELECT * FROM instances ORDER BY name").fetchall()
    return [_instance(r) for r in rows]


def update_instance_limits(
    conn: sqlite3.Connection, name: str, memory: str, cpus: float, cpuset: str = ""
) -> None:
    conn.execute(
        "UPDATE instances SET memory = ?, cpus = ?, cpuset = ? WHERE name = ?",
        (memory, cpus, cpuset, name),
    )
    conn.commit()


def update_instance_storage(conn: sqlite3.Connection, name: str, storage: str) -> None:
    conn.execute("UPDATE instances SET storage = ? WHERE name = ?", (storage, name))
    conn.commit()


def delete_instance_record(conn: sqlite3.Connection, name: str) -> None:
    conn.execute("DELETE FROM instances WHERE name = ?", (name,))
    conn.commit()


# --- requests ---


def create_request(
    conn: sqlite3.Connection,
    user_id: int,
    kind: str,
    instance_name: str = "",
    details: str = "",
) -> Request:
    cur = conn.execute(
        "INSERT INTO requests (user_id, instance_name, kind, details, status, created_at)"
        " VALUES (?, ?, ?, ?, 'pending', ?)",
        (user_id, instance_name, kind, details, _now()),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM requests WHERE id = ?", (cur.lastrowid,)).fetchone()
    return _request(row)


def list_requests_for_user(conn: sqlite3.Connection, user_id: int) -> list[Request]:
    rows = conn.execute(
        "SELECT * FROM requests WHERE user_id = ? ORDER BY id DESC", (user_id,)
    ).fetchall()
    return [_request(r) for r in rows]


def list_pending_requests(conn: sqlite3.Connection) -> list[Request]:
    rows = conn.execute(
        "SELECT * FROM requests WHERE status = 'pending' ORDER BY id"
    ).fetchall()
    return [_request(r) for r in rows]


def set_request_status(
    conn: sqlite3.Connection, request_id: int, status: str, admin_note: str = ""
) -> None:
    conn.execute(
        "UPDATE requests SET status = ?, admin_note = ?, handled_at = ? WHERE id = ?",
        (status, admin_note, _now(), request_id),
    )
    conn.commit()


def update_request_details(
    conn: sqlite3.Connection, request_id: int, user_id: int, details: str
) -> bool:
    """Edit a request's note while it is still pending. Returns False when the
    request doesn't belong to the user or has already been handled."""
    cur = conn.execute(
        "UPDATE requests SET details = ?"
        " WHERE id = ? AND user_id = ? AND status = 'pending'",
        (details, request_id, user_id),
    )
    conn.commit()
    return cur.rowcount > 0


def cancel_request(conn: sqlite3.Connection, request_id: int, user_id: int) -> None:
    conn.execute(
        "DELETE FROM requests WHERE id = ? AND user_id = ? AND status = 'pending'",
        (request_id, user_id),
    )
    conn.commit()
