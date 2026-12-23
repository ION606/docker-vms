from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Iterator

from fastapi import Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from . import db
from .auth import csrf_token, is_admin, pop_flashes
from .os_images import DEFAULT_OS, OS_LABELS

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
STATIC_DIR = Path(__file__).resolve().parent / "static"

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def _format_bytes(value: int | float | None) -> str:
    if value is None:
        return "-"
    value = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{value:.1f} TiB"


templates.env.filters["bytes"] = _format_bytes
templates.env.globals["OS_LABELS"] = OS_LABELS
templates.env.globals["DEFAULT_OS"] = DEFAULT_OS


def render(request: Request, template: str, **ctx: Any):
    ctx.setdefault("csrf", csrf_token(request))
    ctx.setdefault("flashes", pop_flashes(request))
    ctx.setdefault("admin", is_admin(request))
    return templates.TemplateResponse(request, template, ctx)


def get_db(request: Request) -> Iterator[sqlite3.Connection]:
    conn = db.connect(request.app.state.settings.db_path)
    try:
        yield conn
    finally:
        conn.close()


def get_docker(request: Request) -> Any:
    client = request.app.state.docker
    if client is None:
        raise RuntimeError("Docker daemon is not reachable from the admin service.")
    return client


def redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)
