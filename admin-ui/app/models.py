from __future__ import annotations

from dataclasses import dataclass


@dataclass
class User:
    id: int
    name: str
    public_key: str  # legacy column; the keys table is the source of truth
    password_hash: str
    notes: str
    created_at: str
    email: str = ""
    web_password_hash: str = ""
    must_change_password: int = 0


@dataclass
class Key:
    id: int
    user_id: int
    name: str
    public_key: str
    created_at: str


@dataclass
class Request:
    id: int
    user_id: int
    instance_name: str
    kind: str  # memory | cpu | storage | new_vm
    details: str
    status: str  # pending | done | denied
    admin_note: str
    created_at: str
    handled_at: str
    os: str = ""  # new_vm only: the OS the user asked for


@dataclass
class AlertChannel:
    id: int
    user_id: int
    kind: str  # email | webhook
    target: str
    created_at: str


@dataclass
class AlertLogEntry:
    id: int
    user_id: int
    event: str
    channel_kind: str
    target: str
    status: str  # ok | error
    detail: str
    created_at: str


@dataclass
class InstanceRecord:
    id: int
    name: str
    user_id: int
    port: int
    memory: str
    cpus: float
    created_at: str
    storage: str = ""
    cpuset: str = ""
    os: str = "debian"
