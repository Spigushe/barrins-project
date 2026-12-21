"""ASGI entry point: `uvicorn app.asgi:app` (reads the environment at import)."""

from app.main import create_app

app = create_app()
