"""Goblin Guide SSO handoff routes (ADR-21).

- `POST /sso/authorize` — signed-in user (Goblin Guide) → redirect: with a
  code (`code` mode) or straight back to the app (`session` mode).
- `POST /sso/token`     — application gate (service token) → app session.
- `POST /sso/refresh`   — application gate (service token) → renewed session.

Business rules live in `app/services/sso.py`; this module only maps its
domain errors to HTTP. See `docs/content/back/barrins_identity/integration.md`
§8.8 for the full flow.
"""

from fastapi import APIRouter, HTTPException, status

from app.database.session import DatabaseSession
from app.dependencies.auth import (
    CurrentUser,
    SsoExchanger,
    sso_exchangeable_applications,
)
from app.schemas.sso import (
    AppSessionTokenResponse,
    SsoAuthorizeRequest,
    SsoAuthorizeResponse,
    SsoRefreshRequest,
    SsoTokenRequest,
)
from app.services import sso

router = APIRouter()

_INVALID_GRANT = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Invalid or expired grant.",
)
_ACCESS_DENIED = HTTPException(
    status_code=status.HTTP_403_FORBIDDEN,
    detail="This account cannot open this application.",
)
_WRONG_APPLICATION = HTTPException(
    status_code=status.HTTP_403_FORBIDDEN,
    detail="This client is not allowed to act for this application.",
)


def _to_http(err: sso.SsoError) -> HTTPException:
    if isinstance(err, sso.SsoAccessDenied):
        return _ACCESS_DENIED
    if isinstance(err, sso.SsoWrongApplication):
        return _WRONG_APPLICATION
    if isinstance(err, sso.SsoStateRequired):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="This application requires a state.",
        )
    if isinstance(err, sso.SsoApplicationNotFound):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Unknown application, or not available through SSO.",
        )
    return _INVALID_GRANT


@router.post("/authorize", response_model=SsoAuthorizeResponse)
async def authorize(
    payload: SsoAuthorizeRequest,
    user: CurrentUser,
    session: DatabaseSession,
) -> SsoAuthorizeResponse:
    """Send the caller to an application, after checking they may open it.

    User access token required. `404` if the application is unknown,
    inactive, or not reachable through SSO; `422` if a `code`-mode
    application is asked for without `state`; `403` if the caller's role is
    below the application's `min_role`. The returned `redirect_url` is, in
    `code` mode, the application's registered callback with a single-use
    `code` and `state` added; in `session` mode, the application's `url`
    followed by `next` (same-origin paths only, else `/`), with no code.
    """
    try:
        redirect_url = await sso.authorize(
            session, user, payload.application_key, payload.state, payload.next
        )
    except sso.SsoError as err:
        raise _to_http(err) from err
    return SsoAuthorizeResponse(redirect_url=redirect_url)


@router.post("/token", response_model=AppSessionTokenResponse)
async def exchange_code(
    payload: SsoTokenRequest,
    gate: SsoExchanger,
    session: DatabaseSession,
) -> AppSessionTokenResponse:
    """Redeem a handoff code for an app session token.

    Service token with `identity:sso:exchange:<application>` required.
    `401` for any unusable code (unknown, expired, already used, account
    deactivated) — one answer for every cause; `403` if the code belongs to
    an application outside the caller's scopes, or the user's role no
    longer allows the application.
    """
    try:
        app_session = await sso.exchange(
            session, sso_exchangeable_applications(gate), payload.code
        )
    except sso.SsoError as err:
        raise _to_http(err) from err
    return AppSessionTokenResponse(
        session_token=app_session.token, expires_at=app_session.expires_at
    )


@router.post("/refresh", response_model=AppSessionTokenResponse)
async def refresh_session(
    payload: SsoRefreshRequest,
    gate: SsoExchanger,
    session: DatabaseSession,
) -> AppSessionTokenResponse:
    """Renew an app session token (rotation, same absolute expiry).

    Service token with `identity:sso:exchange:<application>` required.
    `401` if the token is invalid, expired, revoked (`token_version`), or
    its account deactivated; `403` if it belongs to an application outside
    the caller's scopes, or the user's role no longer allows the application.
    """
    try:
        app_session = await sso.renew(
            session, sso_exchangeable_applications(gate), payload.session_token
        )
    except sso.SsoError as err:
        raise _to_http(err) from err
    return AppSessionTokenResponse(
        session_token=app_session.token, expires_at=app_session.expires_at
    )
