from __future__ import annotations

import re
import sqlite3
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app import db, docker_ops
from app.config import Settings, load_settings
from app.main import create_app
from app.os_images import DEFAULT_OS, OS_LABELS, validate_os

from conftest import FakeContainer, authed_csrf, login

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKx alice@laptop"
WEB_PW = "friend-web-pw"
IMAGES = {
    "artix": "dvps:artix",
    "fedora": "dvps:fedora",
    "ubuntu": "dvps:ubuntu",
    "debian": "dvps:local",
}


def _make_user(client) -> str:
    login(client)
    token = authed_csrf(client)
    client.post(
        "/users/create",
        data={
            "name": "alice",
            "public_key": KEY,
            "web_password": WEB_PW,
            "csrf": token,
        },
    )
    client.get("/")  # show the "created" message, as a browser would
    return token


def _record(settings, name="alice"):
    conn = db.connect(settings.db_path)
    try:
        return db.get_instance_record_by_name(conn, name)
    finally:
        conn.close()


def _selected_os(html: str) -> list[str]:
    return re.findall(r'<option value="(\w+)" selected>', html)


def test_validate_os():
    assert list(OS_LABELS) == ["artix", "fedora", "ubuntu", "debian"]
    assert validate_os(" Artix ") == "artix"
    assert validate_os("") == DEFAULT_OS == "fedora"
    with pytest.raises(docker_ops.ValidationError):
        validate_os("windows")


def test_images_from_env():
    env = {"ADMIN_PASSWORD_HASH": "x", "SESSION_SECRET": "y"}
    settings = load_settings(env)
    assert {key: settings.image_for(key) for key in OS_LABELS} == IMAGES
    assert sorted(settings.images) == sorted(IMAGES.values())

    # DVPS_IMAGE predates the OS choice and keeps meaning the Debian image
    settings = load_settings(
        {**env, "DVPS_IMAGE": "my:deb", "DVPS_IMAGE_ARTIX": "my:artix"}
    )
    assert settings.image_for("debian") == "my:deb"
    assert settings.image_for("artix") == "my:artix"
    assert settings.image_for("fedora") == "dvps:fedora"


@pytest.mark.parametrize("os_key,image", IMAGES.items())
def test_create_with_each_os(client, fake_docker, settings, os_key, image):
    token = _make_user(client)
    resp = client.post(
        "/instances/create", data={"user_id": "1", "os": os_key, "csrf": token}
    )
    assert resp.headers["location"] == "/instances/alice"
    assert fake_docker.run_calls[0][0] == image
    assert _record(settings).os == os_key

    label = OS_LABELS[os_key]
    assert f"<th>OS</th><td>{label}" in client.get("/instances/alice").text
    assert f"<td>{label}</td>" in client.get("/partials/instances").text
    assert f"({label})" in client.get("/users/alice").text


def test_create_without_os_uses_default(client, fake_docker, settings):
    token = _make_user(client)
    client.post("/instances/create", data={"user_id": "1", "csrf": token})
    assert fake_docker.run_calls[0][0] == "dvps:fedora"
    assert _record(settings).os == "fedora"


def test_create_rejects_unknown_os(client, fake_docker, settings):
    token = _make_user(client)
    resp = client.post(
        "/instances/create", data={"user_id": "1", "os": "windows", "csrf": token}
    )
    assert resp.headers["location"] == "/"
    assert "Unknown OS" in client.get("/").text
    assert fake_docker.run_calls == []
    assert _record(settings) is None


def test_create_with_unbuilt_image(settings, fake_docker, monkeypatch):
    settings = replace(settings, storage_quota=True)
    client = TestClient(
        create_app(settings=settings, docker_client=fake_docker, start_workers=False),
        follow_redirects=False,
    )
    created = []
    monkeypatch.setattr("app.storage.create", lambda *a, **k: created.append(a))
    fake_docker.images.missing.add("dvps:artix")
    token = _make_user(client)
    client.post(
        "/instances/create", data={"user_id": "1", "os": "artix", "csrf": token}
    )

    assert "dvps/build.sh artix" in client.get("/").text
    assert created == []  # no storage allocated
    assert fake_docker.run_calls == []
    assert _record(settings) is None


def test_create_form_offers_every_os(client):
    _make_user(client)
    page = client.get("/").text
    for key, label in OS_LABELS.items():
        assert re.search(rf'<option value="{key}"[^>]*>{label}</option>', page)
    assert _selected_os(page) == ["fedora"]


class FilteringContainers:
    """Applies the label/ancestor filters the way the Docker API does."""

    def __init__(self, entries):
        self.entries = entries  # (container, image)

    def list(self, all=False, filters=None):
        filters = filters or {}
        out = []
        for container, image in self.entries:
            if "label" in filters:
                key, _, value = filters["label"].partition("=")
                if container.labels.get(key) != value:
                    continue
            if "ancestor" in filters and image not in filters["ancestor"]:
                continue
            out.append(container)
        return out


def test_list_containers_by_label_or_image():
    managed = {docker_ops.MANAGED_LABEL: "true"}

    class Client:
        containers = FilteringContainers(
            [
                (FakeContainer("panel-made", labels=managed), "dvps:artix"),
                (FakeContainer("image-rebuilt", labels=managed), "sha256:old"),
                (FakeContainer("by-hand"), "dvps:local"),
                (FakeContainer("unrelated"), "postgres:17"),
            ]
        )

    settings = Settings(password_hash="x", session_secret="y")
    names = [c.name for c in docker_ops.list_containers(Client(), settings.images)]
    assert names == ["by-hand", "image-rebuilt", "panel-made"]


def test_old_database_is_migrated(tmp_path):
    path = str(tmp_path / "old.db")
    db.connect(path).close()
    old = sqlite3.connect(path)
    old.execute("ALTER TABLE instances DROP COLUMN os")
    old.execute("ALTER TABLE requests DROP COLUMN os")
    old.execute("INSERT INTO users (id, name, created_at) VALUES (1, 'alice', 'now')")
    old.execute(
        "INSERT INTO instances (name, user_id, port, memory, cpus, created_at)"
        " VALUES ('alice', 1, 2201, '1g', 2, 'now')"
    )
    old.execute(
        "INSERT INTO requests (user_id, kind, created_at) VALUES (1, 'new_vm', 'now')"
    )
    old.commit()
    old.close()

    conn = db.connect(path)
    assert db.get_instance_record_by_name(conn, "alice").os == "debian"
    assert db.list_pending_requests(conn)[0].os == ""
    conn.close()
    db.connect(path).close()  # migrating twice is harmless


def _login_user(client) -> str:
    token = re.search(
        r'name="csrf" value="([^"]+)"', client.get("/u/login").text
    ).group(1)
    client.post("/u/login", data={"name": "alice", "password": WEB_PW, "csrf": token})
    page = client.get("/u/")
    assert page.status_code == 200
    return re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)


def _requests(settings):
    conn = db.connect(settings.db_path)
    try:
        return db.list_pending_requests(conn)
    finally:
        conn.close()


@pytest.fixture
def user_client(client, settings):
    token = _make_user(client)
    conn = db.connect(settings.db_path)
    conn.execute("UPDATE users SET must_change_password = 0")
    conn.commit()
    conn.close()
    client.post("/logout", data={"csrf": token})
    return client


def test_request_os_reaches_admin(user_client, settings):
    token = _login_user(user_client)
    assert _selected_os(user_client.get("/u/").text) == ["fedora"]
    user_client.post(
        "/u/requests", data={"kind": "new_vm", "os": "artix", "csrf": token}
    )
    assert [r.os for r in _requests(settings)] == ["artix"]
    assert "new vm (Artix)" in user_client.get("/u/").text

    login(user_client)
    assert "<td>Artix</td>" in user_client.get("/").text


def test_request_rejects_unknown_os(user_client, settings):
    token = _login_user(user_client)
    user_client.post(
        "/u/requests", data={"kind": "new_vm", "os": "windows", "csrf": token}
    )
    assert _requests(settings) == []
    assert "Unknown OS" in user_client.get("/u/").text


def test_os_ignored_for_other_requests(user_client, settings, fake_docker):
    conn = db.connect(settings.db_path)
    db.create_instance_record(conn, "alice", 1, 2201, "1g", 2.0)
    conn.close()
    token = _login_user(user_client)
    user_client.post(
        "/u/requests",
        data={"kind": "memory", "instance": "alice", "os": "artix", "csrf": token},
    )
    assert [(r.kind, r.os) for r in _requests(settings)] == [("memory", "")]


def test_password_reload_does_not_match_its_own_shell(fake_docker):
    """pkill -f sees the full command line of the shell that runs it; a plain
    pattern made the shell kill itself (exit 129) after setting the password."""
    container = fake_docker.add_container("alice")
    docker_ops.set_instance_password(fake_docker, "alice", "$6$hash")
    script = container.exec_calls[-1][-1]
    pattern = re.search(r"pkill -HUP -f '([^']+)'", script).group(1)
    assert re.search(pattern, "sshd: /usr/sbin/sshd -D -e [listener]")
    assert not re.search(pattern, script)
