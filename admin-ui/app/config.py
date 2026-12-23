from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

DEFAULT_DB_PATH = str(Path(__file__).resolve().parent.parent / "admin.db")


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class Settings:
    password_hash: str
    session_secret: str
    db_path: str = DEFAULT_DB_PATH
    bind_host: str = "127.0.0.1"
    bind_port: int = 8080
    port_range_start: int = 2201
    port_range_end: int = 2299
    image: str = "dvps:local"  # the Debian image; the name predates the OS choice
    image_artix: str = "dvps:artix"
    image_fedora: str = "dvps:fedora"
    image_ubuntu: str = "dvps:ubuntu"
    runtime: str = "kata"
    security_opt: str = "label=type:container_kvm_t"
    memory: str = "1g"
    cpus: float = 2.0
    pids_limit: int = 1024
    cookie_secure: bool = False
    router_enabled: bool = False
    router_dir: str = "/var/lib/dvps-admin/router"
    router_host: str = ""
    router_port: int = 2222
    lxcfs: bool = True
    storage_quota: bool = True
    storage_default: str = "5g"
    storage_dir: str = "/var/lib/dvps-admin"
    hide_devices: bool = True
    cpu_pin: bool = True

    def image_for(self, os_key: str) -> str:
        return {
            "artix": self.image_artix,
            "fedora": self.image_fedora,
            "ubuntu": self.image_ubuntu,
            "debian": self.image,
        }[os_key]

    @property
    def images(self) -> list[str]:
        return [self.image_artix, self.image_fedora, self.image_ubuntu, self.image]


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if env is None else env

    password_hash = env.get("ADMIN_PASSWORD_HASH", "").strip()
    if not password_hash:
        raise ConfigError(
            "ADMIN_PASSWORD_HASH is required. Generate one with: "
            "python -m app.auth hash-password"
        )

    session_secret = env.get("SESSION_SECRET", "").strip()
    if not session_secret:
        raise ConfigError(
            "SESSION_SECRET is required. Generate one with: "
            "python -c 'import secrets; print(secrets.token_hex(32))'"
        )

    try:
        port_start = int(env.get("PORT_RANGE_START", "2201"))
        port_end = int(env.get("PORT_RANGE_END", "2299"))
        bind_port = int(env.get("BIND_PORT", "8080"))
        pids_limit = int(env.get("PIDS_LIMIT", "1024"))
        cpus = float(env.get("CPUS", "2"))
        router_port = int(env.get("ROUTER_PORT", "2222"))
    except ValueError as exc:
        raise ConfigError(f"Invalid numeric setting: {exc}") from exc

    if port_start > port_end:
        raise ConfigError("PORT_RANGE_START must be <= PORT_RANGE_END")

    return Settings(
        password_hash=password_hash,
        session_secret=session_secret,
        db_path=env.get("DB_PATH", DEFAULT_DB_PATH),
        bind_host=env.get("BIND_HOST", "127.0.0.1"),
        bind_port=bind_port,
        port_range_start=port_start,
        port_range_end=port_end,
        image=env.get("DVPS_IMAGE", "dvps:local"),
        image_artix=env.get("DVPS_IMAGE_ARTIX", "dvps:artix"),
        image_fedora=env.get("DVPS_IMAGE_FEDORA", "dvps:fedora"),
        image_ubuntu=env.get("DVPS_IMAGE_UBUNTU", "dvps:ubuntu"),
        runtime=env.get("DVPS_RUNTIME", "kata"),
        security_opt=env.get("DVPS_SECURITY_OPT", "label=type:container_kvm_t"),
        memory=env.get("MEMORY", "1g"),
        cpus=cpus,
        pids_limit=pids_limit,
        cookie_secure=env.get("COOKIE_SECURE", "").strip().lower() in {"1", "true", "yes"},
        router_enabled=env.get("ROUTER_ENABLED", "").strip().lower() in {"1", "true", "yes"},
        router_dir=env.get("ROUTER_DIR", "/var/lib/dvps-admin/router"),
        router_host=env.get("ROUTER_HOST", ""),
        router_port=router_port,
        lxcfs=env.get("LXCFS", "").strip().lower() not in {"0", "false", "no"},
        storage_quota=env.get("STORAGE_QUOTA", "").strip().lower() not in {"0", "false", "no"},
        storage_default=env.get("STORAGE_DEFAULT", "5g"),
        storage_dir=env.get("STORAGE_DIR", "/var/lib/dvps-admin"),
        hide_devices=env.get("HIDE_DEVICES", "").strip().lower() not in {"0", "false", "no"},
        cpu_pin=env.get("CPU_PIN", "").strip().lower() not in {"0", "false", "no"},
    )
