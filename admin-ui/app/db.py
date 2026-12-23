from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .models import AlertChannel, AlertLogEntry, InstanceRecord, Key, Request, User

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    public_key TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    web_password_hash TEXT NOT NULL DEFAULT '',
    must_change_password INTEGER NOT NULL DEFAULT 0,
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
    os TEXT NOT NULL DEFAULT 'debian',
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
    handled_at TEXT NOT NULL DEFAULT '',
    os TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS alert_channels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK(kind IN ('email', 'webhook')),
    target TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS alert_subscriptions (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    event TEXT NOT NULL,
    PRIMARY KEY (user_id, event)
);
CREATE TABLE IF NOT EXISTS alert_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    event TEXT NOT NULL,
    channel_kind TEXT NOT NULL,
    target TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('ok', 'error')),
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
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
    if "must_change_password" not in cols:
        conn.execute(
            "ALTER TABLE users ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0"
        )
    inst_cols = {row[1] for row in conn.execute("PRAGMA table_info(instances)")}
    if "storage" not in inst_cols:
        conn.execute("ALTER TABLE instances ADD COLUMN storage TEXT NOT NULL DEFAULT ''")
    if "cpuset" not in inst_cols:
        conn.execute("ALTER TABLE instances ADD COLUMN cpuset TEXT NOT NULL DEFAULT ''")
    if "os" not in inst_cols:
        # every instance created before the OS choice existed runs Debian
        conn.execute("ALTER TABLE instances ADD COLUMN os TEXT NOT NULL DEFAULT 'debian'")
    req_cols = {row[1] for row in conn.execute("PRAGMA table_info(requests)")}
    if "os" not in req_cols:
        conn.execute("ALTER TABLE requests ADD COLUMN os TEXT NOT NULL DEFAULT ''")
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
        must_change_password=row["must_change_password"],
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
        os=row["os"],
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
        os=row["os"],
    )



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


def set_user_web_password(
    conn: sqlite3.Connection, user_id: int, web_hash: str, must_change: bool = False
) -> None:
    conn.execute(
        "UPDATE users SET web_password_hash = ?, must_change_password = ?"
        " WHERE id = ?",
        (web_hash, 1 if must_change else 0, user_id),
    )
    conn.commit()


def delete_user(conn: sqlite3.Connection, user_id: int) -> None:
    conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
    conn.commit()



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



def create_instance_record(
    conn: sqlite3.Connection, name: str, user_id: int, port: int, memory: str, cpus: float,
    storage: str = "", cpuset: str = "", os: str = "debian",
) -> InstanceRecord:
    cur = conn.execute(
        "INSERT INTO instances (name, user_id, port, memory, cpus, storage, cpuset, os,"
        " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (name, user_id, port, memory, cpus, storage, cpuset, os, _now()),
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



def create_request(
    conn: sqlite3.Connection,
    user_id: int,
    kind: str,
    instance_name: str = "",
    details: str = "",
    os: str = "",
) -> Request:
    cur = conn.execute(
        "INSERT INTO requests (user_id, instance_name, kind, details, os, status, created_at)"
        " VALUES (?, ?, ?, ?, ?, 'pending', ?)",
        (user_id, instance_name, kind, details, os, _now()),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM requests WHERE id = ?", (cur.lastrowid,)).fetchone()
    return _request(row)


def get_request(conn: sqlite3.Connection, request_id: int) -> Request | None:
    row = conn.execute("SELECT * FROM requests WHERE id = ?", (request_id,)).fetchone()
    return _request(row) if row else None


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



def get_setting(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()



def _channel(row: sqlite3.Row) -> AlertChannel:
    return AlertChannel(
        id=row["id"],
        user_id=row["user_id"],
        kind=row["kind"],
        target=row["target"],
        created_at=row["created_at"],
    )


def list_channels(conn: sqlite3.Connection, user_id: int) -> list[AlertChannel]:
    rows = conn.execute(
        "SELECT * FROM alert_channels WHERE user_id = ? ORDER BY id", (user_id,)
    ).fetchall()
    return [_channel(r) for r in rows]


def add_channel(
    conn: sqlite3.Connection, user_id: int, kind: str, target: str
) -> AlertChannel:
    cur = conn.execute(
        "INSERT INTO alert_channels (user_id, kind, target, created_at)"
        " VALUES (?, ?, ?, ?)",
        (user_id, kind, target, _now()),
    )
    conn.commit()
    row = conn.execute(
        "SELECT * FROM alert_channels WHERE id = ?", (cur.lastrowid,)
    ).fetchone()
    return _channel(row)


def remove_channel(conn: sqlite3.Connection, channel_id: int, user_id: int) -> None:
    conn.execute(
        "DELETE FROM alert_channels WHERE id = ? AND user_id = ?",
        (channel_id, user_id),
    )
    conn.commit()



def get_subscriptions(conn: sqlite3.Connection, user_id: int) -> set[str]:
    rows = conn.execute(
        "SELECT event FROM alert_subscriptions WHERE user_id = ?", (user_id,)
    ).fetchall()
    return {r["event"] for r in rows}


def set_subscriptions(
    conn: sqlite3.Connection, user_id: int, events: set[str]
) -> None:
    conn.execute("DELETE FROM alert_subscriptions WHERE user_id = ?", (user_id,))
    conn.executemany(
        "INSERT INTO alert_subscriptions (user_id, event) VALUES (?, ?)",
        [(user_id, event) for event in events],
    )
    conn.commit()


def list_subscribed_user_ids(conn: sqlite3.Connection, event: str) -> list[int]:
    rows = conn.execute(
        "SELECT user_id FROM alert_subscriptions WHERE event = ?", (event,)
    ).fetchall()
    return [r["user_id"] for r in rows]



def _alert_log_entry(row: sqlite3.Row) -> AlertLogEntry:
    return AlertLogEntry(
        id=row["id"],
        user_id=row["user_id"],
        event=row["event"],
        channel_kind=row["channel_kind"],
        target=row["target"],
        status=row["status"],
        detail=row["detail"],
        created_at=row["created_at"],
    )


def add_alert_log(
    conn: sqlite3.Connection,
    user_id: int,
    event: str,
    channel_kind: str,
    target: str,
    status: str,
    detail: str = "",
) -> None:
    conn.execute(
        "INSERT INTO alert_log (user_id, event, channel_kind, target, status, detail,"
        " created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (user_id, event, channel_kind, target, status, detail[:500], _now()),
    )
    conn.execute(
        "DELETE FROM alert_log WHERE id NOT IN"
        " (SELECT id FROM alert_log ORDER BY id DESC LIMIT 500)"
    )
    conn.commit()


def list_alert_log(conn: sqlite3.Connection, limit: int = 50) -> list[AlertLogEntry]:
    rows = conn.execute(
        "SELECT * FROM alert_log ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
    return [_alert_log_entry(r) for r in rows]
