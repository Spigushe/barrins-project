"""Aggregates general routes: root redirect, /health, and /api/v1 auth."""

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import RedirectResponse

from app.api.general import card_images, health, karn, mtgjson, scripture
from app.config import settings

router = APIRouter()


@router.get("/")
def read_root() -> RedirectResponse:
    # No /docs to redirect to in production (see app.main).
    if not settings.exposes_api_docs:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    return RedirectResponse(url="/docs", status_code=status.HTTP_301_MOVED_PERMANENTLY)


router.include_router(health.router)
router.include_router(mtgjson.router, prefix="/api/v1", tags=["mtgjson"])
router.include_router(card_images.router, prefix="/api/v1", tags=["card-images"])
router.include_router(
    scripture.router, prefix="/internal/scripture", tags=["scripture-internal"]
)
router.include_router(karn.router, prefix="/internal/karn", tags=["karn-internal"])
