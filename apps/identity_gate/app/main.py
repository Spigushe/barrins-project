"""Application factory for the gate.

`create_app()` builds everything explicitly — settings, one shared HTTP
client, the identity gateway and the JWKS cache — so tests can inject their
own. The ASGI server imports the ready-made instance from `app.asgi`.
"""

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from identity_client import JWKSCache

from app.config import GateSettings
from app.identity import IdentityGateway
from app.routes import GateContext, router


def create_app(
    settings: GateSettings | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> FastAPI:
    """Build the gate for one protected application."""
    settings = settings or GateSettings()
    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=settings.http_timeout_seconds)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        yield
        if owns_client:
            await client.aclose()

    logging.basicConfig(level=logging.INFO)
    app = FastAPI(
        title="Barrin's identity gate",
        # Nothing here is a public API: no interactive docs, no schema.
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.gate = GateContext(
        settings=settings,
        gateway=IdentityGateway(
            base_url=settings.identity_service_url,
            client_id=settings.service_client_id,
            client_secret=settings.service_client_secret.get_secret_value(),
            http=client,
        ),
        jwks=JWKSCache(
            settings.identity_service_url,
            cache_ttl_seconds=settings.jwks_cache_ttl_seconds,
            http_client=client,
        ),
    )
    app.include_router(router)
    return app
