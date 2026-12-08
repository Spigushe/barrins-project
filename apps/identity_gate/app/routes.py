"""The gate's routes, all under `/_gate` (ADR-21, integration.md §8.8).

nginx sends every request for the protected application through
`auth_request /_gate/verify`; `/_gate/login`, `/_gate/callback` and
`/_gate/logout` are reached by the browser directly.
"""

import logging
import time
from dataclasses import dataclass
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from identity_client import InvalidToken, JWKSCache, JWKSError, verify_token

from app.config import GateSettings
from app.cookies import (
    CookieNames,
    clear_cookie,
    cookie_names,
    decode_handoff,
    new_handoff,
    safe_next,
    set_session_cookie,
    set_state_cookie,
)
from app.identity import (
    AccessDenied,
    GrantRejected,
    IdentityGateway,
    IdentityUnavailable,
)
from app.pages import page

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/_gate")

APP_SESSION_TOKEN_TYPE = "app_session"  # noqa: S105 — a JWT `type` value


@dataclass(frozen=True)
class GateContext:
    """Everything a route needs, built once per app (see `app.main`)."""

    settings: GateSettings
    gateway: IdentityGateway
    jwks: JWKSCache

    @property
    def cookies(self) -> CookieNames:
        return cookie_names(secure=self.settings.cookie_secure)

    @property
    def secure(self) -> bool:
        return self.settings.cookie_secure


def get_context(request: Request) -> GateContext:
    return request.app.state.gate


Context = Annotated[GateContext, Depends(get_context)]


def _login_href(next_path: str) -> str:
    return f"/_gate/login?{urlencode({'next': safe_next(next_path)})}"


@router.get("/health")
async def health() -> dict[str, str]:
    """Liveness for the service manager / monitoring (§31.2)."""
    return {"status": "ok"}


@router.get("/login")
async def login(
    request: Request,
    ctx: Context,
    next_path: Annotated[str | None, Query(alias="next", max_length=2048)] = None,
) -> RedirectResponse:
    """Start a handoff: remember `state` + `next`, send the browser to Goblin Guide.

    The return path comes from `?next=` or, when nginx's `@login` location
    proxies here after a 401, from `X-Original-URI` (nginx can't URL-encode
    `$request_uri` into a query string). Either way `safe_next` keeps it a
    same-origin path.
    """
    handoff = new_handoff(next_path or request.headers.get("x-original-uri") or "/")
    query = urlencode({"app": ctx.settings.application_key, "state": handoff.state})
    response = RedirectResponse(
        f"{ctx.settings.goblin_guide_url}/sso?{query}",
        status_code=status.HTTP_302_FOUND,
    )
    set_state_cookie(response, ctx.cookies, handoff, secure=ctx.secure)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/callback")
async def callback(
    request: Request,
    ctx: Context,
    code: Annotated[str | None, Query(max_length=128)] = None,
    state: Annotated[str | None, Query(max_length=512)] = None,
) -> Response:
    """Finish a handoff: check `state`, redeem `code`, set the session cookie."""
    handoff = decode_handoff(request.cookies.get(ctx.cookies.state))
    if not code or not state or handoff is None or not handoff.matches(state):
        logger.warning("Gate callback rejected: missing or mismatched state")
        response: Response = page(
            status_code=status.HTTP_400_BAD_REQUEST,
            title="This sign-in can't be completed",
            message="The sign-in link is incomplete or was not started from "
            "this browser. Start again.",
            link_href=_login_href(handoff.next_path if handoff else "/"),
            link_label="Sign in again",
        )
        clear_cookie(response, ctx.cookies.state, secure=ctx.secure)
        return response

    try:
        session = await ctx.gateway.exchange(code)
    except GrantRejected:
        response = page(
            status_code=status.HTTP_401_UNAUTHORIZED,
            title="Your sign-in expired",
            message="That sign-in link was already used or is too old. "
            "Sign in again to continue.",
            link_href=_login_href(handoff.next_path),
            link_label="Sign in again",
        )
    except AccessDenied:
        logger.info(
            "Gate callback: account may not open %s", ctx.settings.application_key
        )
        response = page(
            status_code=status.HTTP_403_FORBIDDEN,
            title="Your account can't open this application",
            message="Access is limited to some account roles.",
            link_href=ctx.settings.goblin_guide_url,
            link_label="Back to your account",
        )
    except IdentityUnavailable:
        response = page(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            title="Sign-in is unavailable",
            message="The sign-in service can't be reached right now. "
            "Try again in a moment.",
            link_href=_login_href(handoff.next_path),
            link_label="Try again",
        )
    else:
        response = RedirectResponse(
            handoff.next_path, status_code=status.HTTP_302_FOUND
        )
        set_session_cookie(
            response,
            ctx.cookies,
            session.token,
            session.expires_at,
            secure=ctx.secure,
        )
    clear_cookie(response, ctx.cookies.state, secure=ctx.secure)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/verify")
async def verify(request: Request, ctx: Context) -> Response:
    """nginx `auth_request` target: 204 allow, 401 sign in, 403 deny.

    Verifies the session locally (signature, `type`, `aud`, expiry). Once it
    is older than `recheck_seconds`, renews it through identity — which
    re-checks revocation, deactivation and the application's role rule —
    and returns the rotated cookie for nginx to forward. Fails closed (503)
    when identity or its JWKS can't be reached.
    """
    token = request.cookies.get(ctx.cookies.session)
    if not token:
        return Response(status_code=status.HTTP_401_UNAUTHORIZED)

    try:
        principal = await verify_token(
            token,
            ctx.jwks,
            expected_account_type="user",
            expected_token_type=APP_SESSION_TOKEN_TYPE,
            expected_audience=ctx.settings.application_key,
        )
    except InvalidToken:
        return _denied(ctx, status.HTTP_401_UNAUTHORIZED)
    except JWKSError:
        logger.error("Gate could not fetch identity's JWKS")
        return Response(status_code=status.HTTP_503_SERVICE_UNAVAILABLE)

    age = time.time() - (principal.issued_at or 0)
    if age < ctx.settings.recheck_seconds:
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    try:
        session = await ctx.gateway.renew(token)
    except GrantRejected:
        return _denied(ctx, status.HTTP_401_UNAUTHORIZED)
    except AccessDenied:
        logger.info("Gate renewal denied for %s", ctx.settings.application_key)
        return _denied(ctx, status.HTTP_403_FORBIDDEN)
    except IdentityUnavailable:
        return Response(status_code=status.HTTP_503_SERVICE_UNAVAILABLE)

    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    set_session_cookie(
        response, ctx.cookies, session.token, session.expires_at, secure=ctx.secure
    )
    return response


def _denied(ctx: GateContext, status_code: int) -> Response:
    response = Response(status_code=status_code)
    clear_cookie(response, ctx.cookies.session, secure=ctx.secure)
    return response


@router.get("/logout")
async def logout(ctx: Context) -> RedirectResponse:
    """Drop the gate's session and go back to Goblin Guide."""
    response = RedirectResponse(
        ctx.settings.goblin_guide_url, status_code=status.HTTP_302_FOUND
    )
    clear_cookie(response, ctx.cookies.session, secure=ctx.secure)
    response.headers["Cache-Control"] = "no-store"
    return response
