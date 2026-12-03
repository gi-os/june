"""The web client's files, served at ``<base>/web/`` (contract 0.11, Web client).

Plain HTML, CSS and JavaScript modules, with no build step and nothing from other sites. Only the files listed
here are served, each with a strict content policy: scripts and styles from this server only, never inline, no
frames, no forms posting anywhere, and (in browsers that have them) Trusted Types, so no script can write HTML
from a string.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import RedirectResponse, Response

from ..errors import not_found

STATIC = Path(__file__).resolve().parent / "static"

FILES = {
    "index.html": "text/html; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "api.js": "text/javascript; charset=utf-8",
    "passkey.js": "text/javascript; charset=utf-8",
    "views.js": "text/javascript; charset=utf-8",
    "style.css": "text/css; charset=utf-8",
    "icon.svg": "image/svg+xml",
}

POLICY = "; ".join([
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self'",
    "img-src 'self'",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'none'",
    "frame-ancestors 'none'",
    "require-trusted-types-for 'script'",
    "trusted-types 'none'",
])

HEADERS = {
    "Content-Security-Policy": POLICY,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cache-Control": "no-cache",
}

router = APIRouter(include_in_schema=False)


@cache
def _read(name: str) -> bytes:
    return (STATIC / name).read_bytes()


@router.get("/web")
def to_the_client() -> RedirectResponse:
    # Relative, so it works under a path June is served under (https://host/june/web -> https://host/june/web/).
    return RedirectResponse("web/", status_code=308)


@router.get("/web/")
def index() -> Response:
    return _file("index.html")


@router.get("/web/{name}")
def file(name: str) -> Response:
    return _file(name)


def _file(name: str) -> Response:
    if name not in FILES:
        raise not_found("File")
    return Response(_read(name), media_type=FILES[name], headers=HEADERS)
