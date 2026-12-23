from __future__ import annotations

import re

import pytest
from docker.errors import ImageNotFound
from fastapi.testclient import TestClient

from app.auth import hash_password
from app.config import Settings
from app.main import create_app

ADMIN_PASSWORD = "test-password-123"


class FakeImage:
    tags = ["dvps:local"]
    short_id = "sha256:fake"


class FakeContainer:
    def __init__(self, name, status="running", labels=None, port=None, memory=1 << 30,
                 nano_cpus=2_000_000_000, restart="unless-stopped", binds=None):
        self.name = name
        self.status = status
        self.labels = labels or {}
        self.image = FakeImage()
        self.attrs = {
            "Created": "2026-01-01T00:00:00Z",
            "HostConfig": {
                "Memory": memory,
                "NanoCpus": nano_cpus,
                "RestartPolicy": {"Name": restart},
                "Binds": binds or [f"{name}-root:/root"],
            },
        }
        self.ports = {"22/tcp": [{"HostPort": str(port)}]} if port else {}
        self.calls: list[tuple] = []
        self.exec_calls: list[list] = []
        self.logs_text = b"line1\nline2\n"
        self._stats = {
            "cpu_stats": {"cpu_usage": {"total_usage": 200}, "system_cpu_usage": 2000,
                          "online_cpus": 2},
            "precpu_stats": {"cpu_usage": {"total_usage": 100}, "system_cpu_usage": 1000},
            "memory_stats": {"usage": 100 * 1024 * 1024, "limit": 1 << 30},
            "pids_stats": {"current": 5},
        }

    def start(self):
        self.calls.append(("start",))
        self.status = "running"

    def stop(self, timeout=10):
        self.calls.append(("stop", timeout))
        self.status = "exited"

    def restart(self, timeout=10):
        self.calls.append(("restart", timeout))

    def update(self, **kwargs):
        self.calls.append(("update", kwargs))

    def remove(self, force=False):
        self.calls.append(("remove", force))
        client = getattr(self, "_client", None)
        if client is not None:
            client._containers.pop(self.name, None)

    def logs(self, tail=100):
        self.calls.append(("logs", tail))
        return self.logs_text

    def stats(self, stream=False):
        return self._stats

    def exec_run(self, cmd, **kwargs):
        self.exec_calls.append(cmd)
        return (0, b"")


class FakeVolume:
    def __init__(self, name):
        self.name = name
        self.removed = False

    def remove(self, force=False):
        self.removed = True


class FakeContainers:
    def __init__(self, client):
        self.client = client

    def list(self, all=False, filters=None):
        containers = list(self.client._containers.values())
        return containers

    def get(self, name):
        try:
            return self.client._containers[name]
        except KeyError:
            raise FakeNotFound(f"no such container: {name}")

    def run(self, image, command=None, **kwargs):
        self.client.run_calls.append((image, command, kwargs))
        name = kwargs.get("name")
        if kwargs.get("stream"):
            return iter([b"fake-tar-bytes"])
        container = FakeContainer(
            name or "unnamed",
            port=(kwargs.get("ports") or {}).get("22/tcp"),
            labels=kwargs.get("labels") or {},
        )
        container._client = self.client
        self.client._containers[container.name] = container
        return container


class FakeVolumes:
    def __init__(self, client):
        self.client = client

    def create(self, name=None):
        vol = FakeVolume(name)
        self.client._volumes[name] = vol
        return vol

    def get(self, name):
        try:
            return self.client._volumes[name]
        except KeyError:
            raise FakeNotFound(f"no such volume: {name}")


class FakeImages:
    def __init__(self):
        self.missing: set[str] = set()

    def get(self, name):
        if name in self.missing:
            raise ImageNotFound(f"No such image: {name}")
        return FakeImage()


class FakeNotFound(Exception):
    pass


class FakeDockerClient:
    def __init__(self):
        self._containers: dict[str, FakeContainer] = {}
        self._volumes: dict[str, FakeVolume] = {}
        self.containers = FakeContainers(self)
        self.volumes = FakeVolumes(self)
        self.images = FakeImages()
        self.run_calls: list[tuple] = []

    def ping(self):
        return True

    def events(self, decode=False, filters=None):
        return iter(())

    def add_container(self, name, **kwargs):
        container = FakeContainer(name, **kwargs)
        container._client = self
        self._containers[name] = container
        self._volumes[f"{name}-root"] = FakeVolume(f"{name}-root")
        return container


@pytest.fixture
def settings(tmp_path):
    return Settings(
        password_hash=hash_password(ADMIN_PASSWORD, iterations=1000),
        session_secret="test-secret",
        db_path=str(tmp_path / "test.db"),
        port_range_start=2201,
        port_range_end=2299,
        storage_quota=False,
        storage_dir=str(tmp_path / "storage"),
    )


@pytest.fixture
def fake_docker():
    return FakeDockerClient()


@pytest.fixture
def client(settings, fake_docker):
    app = create_app(settings=settings, docker_client=fake_docker, start_workers=False)
    return TestClient(app, follow_redirects=False)


def extract_csrf(html: str) -> str:
    match = re.search(r'name="csrf" value="([^"]+)"', html)
    assert match, "no csrf token found in page"
    return match.group(1)


def login(client: TestClient) -> str:
    resp = client.get("/login")
    token = extract_csrf(resp.text)
    resp = client.post(
        "/login", data={"password": ADMIN_PASSWORD, "csrf": token}
    )
    assert resp.status_code == 303, resp.text
    return token


def authed_csrf(client: TestClient) -> str:
    resp = client.get("/")
    assert resp.status_code == 200, resp.text
    return extract_csrf(resp.text)
