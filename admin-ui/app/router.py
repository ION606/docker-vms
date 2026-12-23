"""sshpiperd workingdir routing entries (files must be 0400 or it refuses them).

sshpiper re-signs with its own mapping key, so instances must trust
_mapping_id_rsa.pub in authorized_keys.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

MAPPING_PRIV = "_mapping_id_rsa"
MAPPING_PUB = "_mapping_id_rsa.pub"


def ensure_mapping_key(router_dir: str | Path) -> tuple[str, str]:
    router_dir = Path(router_dir)
    router_dir.mkdir(parents=True, exist_ok=True)
    priv_path = router_dir / MAPPING_PRIV
    pub_path = router_dir / MAPPING_PUB
    if priv_path.exists() and pub_path.exists():
        return priv_path.read_text(), pub_path.read_text().strip()

    key = rsa.generate_private_key(public_exponent=65537, key_size=4096)
    priv_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.OpenSSH,
        serialization.NoEncryption(),
    ).decode()
    pub_ssh = key.public_key().public_bytes(
        serialization.Encoding.OpenSSH,
        serialization.PublicFormat.OpenSSH,
    ).decode()

    priv_path.write_text(priv_pem)
    priv_path.chmod(0o600)
    pub_path.write_text(pub_ssh + "\n")
    pub_path.chmod(0o644)
    return priv_pem, pub_ssh


def mapping_public_key(router_dir: str | Path) -> str:
    _, pub = ensure_mapping_key(router_dir)
    return pub


def _write_protected(path: Path, content: str) -> None:
    # unlink first so the 0400 file mode never blocks rewriting
    path.unlink(missing_ok=True)
    path.write_text(content)
    path.chmod(0o400)


def write_route(
    router_dir: str | Path,
    name: str,
    port: int,
    public_key: str | list[str] = "",
) -> None:
    if isinstance(public_key, str):
        keys = [public_key] if public_key else []
    else:
        keys = [k for k in public_key if k]

    router_dir = Path(router_dir)
    user_dir = router_dir / name
    user_dir.mkdir(parents=True, exist_ok=True)
    user_dir.chmod(0o700)

    _write_protected(user_dir / "sshpiper_upstream", f"root@127.0.0.1:{port}\n")

    auth_keys = user_dir / "authorized_keys"
    id_rsa = user_dir / "id_rsa"
    if keys:
        _write_protected(auth_keys, "\n".join(keys) + "\n")
        priv_pem, _ = ensure_mapping_key(router_dir)
        _write_protected(id_rsa, priv_pem)
    else:
        auth_keys.unlink(missing_ok=True)
        id_rsa.unlink(missing_ok=True)


def remove_route(router_dir: str | Path, name: str) -> None:
    shutil.rmtree(Path(router_dir) / name, ignore_errors=True)


def ssh_hint(router_host: str, router_port: int, name: str) -> str:
    hint = f"ssh {name}@{router_host}"
    if router_port != 22:
        hint += f" -p {router_port}"
    return hint
