from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from .config import Settings, load_settings
from .routes import actions, pages, user
from .web import STATIC_DIR


def create_app(settings: Settings | None = None, docker_client: Any = None) -> FastAPI:
    if settings is None:
        settings = load_settings()

    app = FastAPI(title="dvps Admin", docs_url=None, redoc_url=None)
    app.state.settings = settings

    if docker_client is None:
        try:
            import docker

            client = docker.from_env()
            client.ping()
            docker_client = client
        except Exception:
            docker_client = None
    app.state.docker = docker_client

    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.session_secret,
        https_only=settings.cookie_secure,
        same_site="lax",
    )
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    app.include_router(pages.router)
    app.include_router(actions.router)
    app.include_router(user.router)
    return app


# Serve with: uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8080
