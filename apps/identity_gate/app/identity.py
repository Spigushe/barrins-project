"""Server-to-server calls from the gate to Barrin's Identity (ADR-21).

The gate authenticates as a service account (`POST /api/v1/service-token`)
and uses that token to redeem handoff codes (`/sso/token`) and renew app
session tokens (`/sso/refresh`). Identity's answers are mapped to three
outcomes the routes act on: rejected (401), denied (403), unavailable.
"""

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import datetime

import httpx
from pydantic import BaseModel, ValidationError

logger = logging.getLogger(__name__)

# Renew the service token this long before identity says it expires.
_SERVICE_TOKEN_MARGIN_SECONDS = 60


class IdentityGatewayError(Exception):
    """Base class of the gateway's outcomes."""


class GrantRejected(IdentityGatewayError):
    """Identity answered 401: the code or session is no longer usable."""


class AccessDenied(IdentityGatewayError):
    """Identity answered 403: this account may not open the application."""


class IdentityUnavailable(IdentityGatewayError):
    """Identity could not be reached, or answered something unexpected."""


@dataclass(frozen=True)
class AppSession:
    """An app session token and its absolute expiry."""

    token: str
    expires_at: datetime


class _ServiceTokenBody(BaseModel):
    access_token: str
    expires_in: int


class _AppSessionBody(BaseModel):
    session_token: str
    expires_at: datetime


class IdentityGateway:
    """Talks to identity on behalf of one gate instance (one process)."""

    def __init__(
        self,
        *,
        base_url: str,
        client_id: str,
        client_secret: str,
        http: httpx.AsyncClient,
    ) -> None:
        self._base_url = base_url
        self._client_id = client_id
        self._client_secret = client_secret
        self._http = http
        self._service_token: str | None = None
        self._service_token_valid_until = 0.0
        self._lock = asyncio.Lock()

    async def exchange(self, code: str) -> AppSession:
        """Redeem a handoff code for an app session token."""
        return await self._sso_call("/api/v1/sso/token", {"code": code})

    async def renew(self, session_token: str) -> AppSession:
        """Renew an app session token (identity re-checks access)."""
        return await self._sso_call(
            "/api/v1/sso/refresh", {"session_token": session_token}
        )

    async def _service_token_value(self, *, force_new: bool) -> str:
        async with self._lock:
            now = time.monotonic()
            if (
                not force_new
                and self._service_token is not None
                and now < self._service_token_valid_until
            ):
                return self._service_token
            try:
                response = await self._http.post(
                    f"{self._base_url}/api/v1/service-token",
                    json={
                        "client_id": self._client_id,
                        "client_secret": self._client_secret,
                    },
                )
            except httpx.HTTPError as exc:
                raise IdentityUnavailable("service-token request failed") from exc
            if response.status_code != 200:
                # A 401 here is a configuration problem (wrong or revoked
                # credentials), not something a user can fix.
                logger.error(
                    "Identity refused the gate's service credentials: HTTP %s",
                    response.status_code,
                )
                raise IdentityUnavailable("service-token refused")
            try:
                body = _ServiceTokenBody.model_validate(response.json())
            except (ValueError, ValidationError) as exc:
                raise IdentityUnavailable("malformed service-token response") from exc
            self._service_token = body.access_token
            self._service_token_valid_until = now + max(
                body.expires_in - _SERVICE_TOKEN_MARGIN_SECONDS, 0
            )
            return body.access_token

    async def _sso_call(self, path: str, payload: dict[str, str]) -> AppSession:
        # One retry with a fresh service token: a cached one may have been
        # revoked. Retrying is harmless — identity checks the service token
        # before touching the code, so a 401 never consumes it.
        for attempt in range(2):
            token = await self._service_token_value(force_new=attempt > 0)
            try:
                response = await self._http.post(
                    f"{self._base_url}{path}",
                    json=payload,
                    headers={"Authorization": f"Bearer {token}"},
                )
            except httpx.HTTPError as exc:
                raise IdentityUnavailable(f"{path} request failed") from exc

            if response.status_code == 200:
                try:
                    body = _AppSessionBody.model_validate(response.json())
                except (ValueError, ValidationError) as exc:
                    raise IdentityUnavailable(f"malformed {path} response") from exc
                return AppSession(token=body.session_token, expires_at=body.expires_at)
            if response.status_code == 401:
                if attempt == 0:
                    continue
                raise GrantRejected
            if response.status_code == 403:
                raise AccessDenied
            logger.error(
                "Unexpected answer from identity %s: HTTP %s",
                path,
                response.status_code,
            )
            raise IdentityUnavailable(f"{path} answered {response.status_code}")
        raise AssertionError("unreachable")  # pragma: no cover
