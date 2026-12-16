"""Configure the hosted pilot behind its HTTPS proxy."""

import os
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from starlette.middleware.base import RequestResponseEndpoint

from .app import create_app


def create_hosted_app(root: Path) -> FastAPI:
    origin = os.environ.get("D2DV_PUBLIC_ORIGIN") or os.environ.get("RENDER_EXTERNAL_URL")
    if not origin:
        raise ValueError("Set RENDER_EXTERNAL_URL or D2DV_PUBLIC_ORIGIN to the public HTTPS origin.")
    if not os.environ.get("PORTKEY_API_KEY", "").strip():
        raise ValueError("Set PORTKEY_API_KEY in the hosting service's secrets.")

    app = create_app(root, preview_origin=origin,
                     temporary_storage=os.environ.get("D2DV_EPHEMERAL_STORAGE") == "true")

    @app.middleware("http")
    async def health_probe(request: Request, call_next: RequestResponseEndpoint) -> Response:
        # The hosting service may check readiness using an internal host.
        if request.method == "GET" and request.url.path == "/healthz":
            return JSONResponse({"status": "ok"})
        return await call_next(request)

    return app
