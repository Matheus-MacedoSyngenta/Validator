"""Authenticated, single-tester workspace behind the host's HTTPS proxy."""

import os
from base64 import b64encode
from hmac import compare_digest
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from starlette.middleware.base import RequestResponseEndpoint

from .app import create_app


def create_hosted_app(root: Path) -> FastAPI:
    origin = os.environ.get("D2DV_PUBLIC_ORIGIN") or os.environ.get("RENDER_EXTERNAL_URL")
    if not origin:
        raise ValueError("Set RENDER_EXTERNAL_URL or D2DV_PUBLIC_ORIGIN to the public HTTPS origin.")
    password = os.environ.get("D2DV_PILOT_PASSWORD", "")
    if not password.strip():
        raise ValueError("Set D2DV_PILOT_PASSWORD in the hosting service's secrets.")
    if not os.environ.get("PORTKEY_API_KEY", "").strip():
        raise ValueError("Set PORTKEY_API_KEY in the hosting service's secrets.")

    expected = b64encode(f"tester:{password}".encode("utf-8"))
    app = create_app(root, preview_origin=origin,
                     temporary_storage=os.environ.get("D2DV_EPHEMERAL_STORAGE") == "true")

    @app.middleware("http")
    async def authenticate(request: Request, call_next: RequestResponseEndpoint) -> Response:
        if request.method == "GET" and request.url.path == "/healthz":
            return JSONResponse({"status": "ok"})
        scheme, _, credentials = request.headers.get("Authorization", "").partition(" ")
        if scheme.lower() != "basic" or not compare_digest(credentials.encode("utf-8"), expected):
            return Response(status_code=401, headers={
                "WWW-Authenticate": 'Basic realm="D2D pilot", charset="UTF-8"',
                "Cache-Control": "no-store",
            })
        return await call_next(request)

    return app
