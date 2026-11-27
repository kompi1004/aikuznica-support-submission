"""Serve the demo UI and API from one origin."""

from base64 import b64encode
from pathlib import Path
from secrets import compare_digest
import os

from fastapi import Request
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles

from apps.api.app.main import create_app


def create_demo_app():
    password = os.environ.get("SUPPORT_DEMO_PASSWORD", "")
    if not password:
        raise ValueError("SUPPORT_DEMO_PASSWORD is required")
    expected = b"Basic " + b64encode(f"jury:{password}".encode())
    app = create_app()

    @app.middleware("http")
    async def require_demo_password(request: Request, call_next):
        path = request.url.path
        health = request.method == "GET" and path == "/api/v1/health"
        # Operator endpoints perform their own Bearer check in the API router.
        if not health and not path.startswith("/api/v1/internal/"):
            supplied = request.headers.get("Authorization", "").encode()
            if not compare_digest(supplied, expected):
                return PlainTextResponse(
                    "Demo login required", status_code=401,
                    headers={"WWW-Authenticate": 'Basic realm="AIKuznica demo"', "Cache-Control": "no-store"},
                )
        return await call_next(request)

    dist = Path(__file__).resolve().parents[2] / "apps" / "web" / "dist"
    app.mount("/", StaticFiles(directory=dist, html=True), name="demo")
    return app
