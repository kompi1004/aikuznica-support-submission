"""Serve the demo UI and API from one origin."""

from base64 import b64encode
from hmac import digest
from pathlib import Path
from secrets import compare_digest
from time import time
from urllib.parse import parse_qs
import os

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from apps.api.app.main import create_app

SESSION_COOKIE = "__Host-aikuznica_demo"
SESSION_SECONDS = 8 * 60 * 60
LOGIN_HTML = """<!doctype html>
<html lang="ru">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Вход в демо · ИИкузница</title>
<style>
body { margin: 0; background: #f2f4f7; color: #172333; font: 16px system-ui, sans-serif; }
main { max-width: 24rem; margin: 12vh auto; padding: 2rem; background: white; border-radius: 16px; }
form { display: grid; gap: .8rem; }
input, button { box-sizing: border-box; width: 100%; padding: .75rem; border-radius: 8px; font: inherit; }
input { border: 1px solid #8590a0; }
button { border: 0; background: #a01331; color: white; cursor: pointer; }
small { color: #a01331; }
@media (max-width: 30rem) { main { margin: 1rem; } }
</style>
<main>
<h1>Вход в демо</h1>
<form method="post" action="/login">
<label for="password">Пароль для жюри</label>
<input id="password" name="password" type="password" autocomplete="current-password" required autofocus>
{error}
<button>Открыть чат</button>
</form>
</main>
</html>
"""


def login_page(error="", status_code=200):
    body = LOGIN_HTML.replace("{error}", error)
    return HTMLResponse(body, status_code=status_code, headers={"Cache-Control": "no-store"})


def create_demo_app():
    password = os.environ.get("SUPPORT_DEMO_PASSWORD", "").encode()
    if not password:
        raise ValueError("SUPPORT_DEMO_PASSWORD is required")
    expected = b"Basic " + b64encode(b"jury:" + password)
    app = create_app()

    def sign(expiry):
        return digest(password, b"aikuznica-demo:" + expiry.encode(), "sha256").hex()

    @app.middleware("http")
    async def require_demo_password(request: Request, call_next):
        path = request.url.path
        health = request.method == "GET" and path == "/api/v1/health"
        # Operator endpoints perform their own Bearer check in the API router.
        if health or path == "/login" or path.startswith("/api/v1/internal/"):
            return await call_next(request)
        supplied = request.headers.get("Authorization", "").encode()
        expiry, _, signature = request.cookies.get(SESSION_COOKIE, "").partition(".")
        valid_session = (
            len(expiry) <= 12 and expiry.isascii() and expiry.isdecimal()
            and int(expiry) > time() and compare_digest(signature.encode(), sign(expiry).encode())
        )
        if compare_digest(supplied, expected) or valid_session:
            return await call_next(request)
        if path.startswith("/api/"):
            return JSONResponse(
                {"code": "demo_login_required", "message": "Откройте главную страницу и введите пароль."},
                status_code=401, headers={"Cache-Control": "no-store"},
            )
        return RedirectResponse("/login", status_code=303, headers={"Cache-Control": "no-store"})

    @app.get("/login", include_in_schema=False)
    async def login_form():
        return login_page()

    @app.post("/login", include_in_schema=False)
    async def log_in(request: Request):
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 4096:
                return login_page("<small>Пароль слишком длинный.</small>", 413)
            body.extend(chunk)
        submitted = parse_qs(body.decode("utf-8", errors="replace")).get("password", [""])[0].encode()
        if not compare_digest(submitted, password):
            return login_page("<small>Пароль не подошёл. Попробуйте ещё раз.</small>", 401)
        expiry = str(int(time()) + SESSION_SECONDS)
        response = RedirectResponse("/", status_code=303, headers={"Cache-Control": "no-store"})
        response.set_cookie(SESSION_COOKIE, f"{expiry}.{sign(expiry)}", max_age=SESSION_SECONDS,
                            secure=True, httponly=True, samesite="lax")
        return response

    dist = Path(__file__).resolve().parents[2] / "apps" / "web" / "dist"
    app.mount("/", StaticFiles(directory=dist, html=True), name="demo")
    return app
