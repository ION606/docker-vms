from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from . import alerts, db
from .alerts import AlertService
from .config import Settings, load_settings
from .routes import actions, pages, user
from .web import STATIC_DIR


def create_app(
    settings: Settings | None = None,
    docker_client: Any = None,
    start_workers: bool = True,
) -> FastAPI:
    if settings is None:
        settings = load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        monitor = None
        if start_workers:
            dispatcher = alerts.AlertDispatcher(settings.db_path)
            dispatcher.start()
            app.state.alerts = dispatcher
            if app.state.docker is not None:
                monitor = alerts.DockerEventMonitor(
                    app.state.docker, dispatcher, settings.db_path
                )
                monitor.start()
        try:
            yield
        finally:
            if start_workers:
                if monitor is not None:
                    monitor.stop()
                conn = db.connect(settings.db_path)
                try:
                    for uid in db.list_subscribed_user_ids(
                        conn, alerts.HOST_SHUTDOWN
                    ):
                        dispatcher.enqueue(uid, alerts.HOST_SHUTDOWN)
                finally:
                    conn.close()
                dispatcher.flush()
                dispatcher.stop()

    app = FastAPI(title="dvps Admin", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.settings = settings
    app.state.alerts = AlertService(settings.db_path)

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
