"""Explicit local UI/API/PostgreSQL check with a synthetic model; never a deployment entry point."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch
from urllib.parse import urlsplit

import uvicorn
from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from apps.api.app.agent.provider import ModelReply, ToolCall
from apps.api.app.main import create_app
from apps.api.app.settings import Settings

ROOT = Path(__file__).resolve().parents[2]


class SyntheticModel:
    async def complete(self, messages, tools):
        latest = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
        if "медленно" in latest.casefold():
            await asyncio.sleep(8)
        text = ("Какие функции программы вам нужны? " * 5 if "зацикл" in latest.casefold() else
                "Синтетическая проверка: уточните требования или обратитесь к оператору.")
        args = {"text": text, "status": "clarify", "offer_ids": [], "source_ids": [],
                "requirement_updates": [], "manager_reason": None}
        return ModelReply([ToolCall("local-check-finish", "finish_consultation", json.dumps(args, ensure_ascii=False))],
                          model="synthetic-ui-check", finish_reason="tool_calls")


def build_app(dsn):
    if urlsplit(dsn).hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("The integration check requires a local disposable PostgreSQL database")
    settings = Settings(data_dsn=dsn, model="synthetic-ui-check", api_key="synthetic-unused",
                        internal_api_token="local-operator-check")
    with patch("apps.api.app.main.OpenAIChatModel", return_value=SyntheticModel()):
        app = create_app(settings)
    dist = ROOT / "apps/web/dist"

    @app.get("/", include_in_schema=False)
    @app.get("/operator.html", include_in_schema=False)
    async def page(request: Request):
        name = "operator.html" if request.url.path == "/operator.html" else "index.html"
        html = (dist / name).read_text(encoding="utf-8")
        banner = '<div style="position:fixed;bottom:0;left:0;right:0;z-index:9999;background:#ffe9a6;font:12px sans-serif;text-align:center">Проверка настоящих API и PostgreSQL · синтетическая модель · только локально</div>'
        return HTMLResponse(html.replace("</body>", banner + "</body>"), headers={"Cache-Control": "no-store"})
    app.mount("/", StaticFiles(directory=dist, html=True))
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=4178)
    args = parser.parse_args()
    dsn = os.environ.get("SUPPORT_UI_CHECK_DSN")
    if not dsn:
        parser.error("Set SUPPORT_UI_CHECK_DSN to a local disposable database")
    app = build_app(dsn)
    print(f"Local API/PG check: http://127.0.0.1:{args.port}/ ; operator key: local-operator-check", flush=True)
    config = uvicorn.Config(app, host="127.0.0.1", port=args.port, log_level="warning")
    factory = asyncio.SelectorEventLoop if sys.platform == "win32" else asyncio.new_event_loop
    with asyncio.Runner(loop_factory=factory) as runner:
        runner.run(uvicorn.Server(config).serve())


if __name__ == "__main__":
    main()
