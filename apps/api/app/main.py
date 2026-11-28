"""Composition root: the team's router, engine, search and durable storage."""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from openai import AsyncOpenAI
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from .agent import AgentError, ConsultationEngine, OpenAIChatModel, SearchTools
from .api.chat import create_chat_router
from .catalog.service import CatalogSearch
from .knowledge.service import KnowledgeSearch
from .settings import Settings
from .storage import PostgresChatStorage


class UnconfiguredModel:
    async def complete(self, *args, **kwargs):
        raise AgentError("model_unavailable")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    pool = AsyncConnectionPool(
        settings.data_dsn, min_size=1, max_size=settings.search_pool_size,
        kwargs={"autocommit": True, "row_factory": dict_row, "connect_timeout": 10},
        open=False, timeout=10,
    )
    storage = PostgresChatStorage(settings.data_dsn)
    headers = ({"cf-aig-gateway-id": settings.cloudflare_gateway_id}
               if settings.cloudflare_gateway_id else None)
    client = (AsyncOpenAI(api_key=settings.api_key, base_url=settings.base_url, max_retries=0,
                          timeout=45, default_headers=headers)
              if settings.api_key else None)
    catalog, knowledge = CatalogSearch(pool.connection), KnowledgeSearch(pool.connection)
    engine = ConsultationEngine(
        OpenAIChatModel(client, model=settings.model) if client else UnconfiguredModel(),
        SearchTools(catalog.search_products, catalog.get_product_options, knowledge.search_knowledge),
    )

    @asynccontextmanager
    async def lifespan(app):
        try:
            await pool.open(wait=True, timeout=15)
            await storage.migrate()
            yield
        finally:
            await pool.close()
            if client:
                await client.close()

    app = FastAPI(title="Softline support", lifespan=lifespan)
    # Internal routes are owned by the captain. This is configuration, not authorization:
    # the route must compare Bearer credentials and refuse access when the token is absent.
    app.state.internal_api_token = settings.internal_api_token
    if settings.cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=list(settings.cors_origins),
                           allow_methods=["GET", "POST"], allow_headers=["Content-Type", "Authorization"])
    app.include_router(create_chat_router(engine=engine, storage=storage, catalog_ready=catalog.catalog_ready))
    return app
