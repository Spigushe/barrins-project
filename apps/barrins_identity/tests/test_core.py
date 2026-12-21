"""Tests for app.main (lifespan, root redirect) and app.database.session."""

import importlib
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings


class TestMain:
    async def test_read_root_redirects(self, client: AsyncClient):
        response = await client.get("/", follow_redirects=False)
        assert response.status_code == 301
        assert response.headers["location"] == "/docs"

    async def test_api_docs_are_served_outside_production(self, client: AsyncClient):
        for path in ("/docs", "/redoc", "/openapi.json"):
            response = await client.get(path)
            assert response.status_code == 200, path

    async def test_read_root_is_404_in_production(
        self, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(settings.base, "environment", "production")
        response = await client.get("/", follow_redirects=False)
        assert response.status_code == 404

    async def test_api_docs_are_not_served_in_production(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """The doc routes are fixed when `app` is built, so this rebuilds
        `app.main` under production settings. Afterwards the module is
        rebuilt back and its original `app` object put back, since the
        test modules imported `app` before and must keep the object the
        `client` fixture overrides."""
        import app.main as main_module

        original_app = main_module.app
        monkeypatch.setattr(settings.base, "environment", "production")
        try:
            production_app = importlib.reload(main_module).app
            async with AsyncClient(
                transport=ASGITransport(app=production_app),
                base_url="http://testserver",
            ) as production_client:
                for path in ("/docs", "/redoc", "/openapi.json"):
                    response = await production_client.get(path)
                    assert response.status_code == 404, path
        finally:
            monkeypatch.undo()
            importlib.reload(main_module)
            main_module.app = original_app

    async def test_health(self, client: AsyncClient):
        response = await client.get("/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}

    async def test_lifespan_startup_and_shutdown(self):
        from app.main import app, lifespan

        async with lifespan(app):
            pass


class TestGetDb:
    async def test_get_db_yields_session(self):
        from app.database.session import get_db

        mock_session = AsyncMock(spec=AsyncSession)
        mock_ctx = MagicMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=None)

        with patch("app.database.session.AsyncSessionLocal", return_value=mock_ctx):
            yielded = []
            async for s in get_db():
                yielded.append(s)

        assert len(yielded) == 1
        assert yielded[0] is mock_session
