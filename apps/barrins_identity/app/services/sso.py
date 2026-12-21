"""Goblin Guide SSO handoff — business rules (ADR-21).

Three steps, each re-checking access with the *same* rule the Goblin Guide
launcher uses (`compute_access`, ADR-19) — the per-application role
threshold lives only in the `applications` row, never in a gate:

1. `authorize` — a signed-in user asks to open an application; identity
   issues a 60-second, single-use code and the redirect to the app's
   registered callback.
2. `exchange` — the application's gate redeems the code for an app session
   token scoped to that application (`aud`).
3. `renew` — the gate periodically renews that token; revocation
   (`token_version`), deactivation and role changes bite here.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import jwt
from sqlalchemy import select, update

from app.core.log_config import get_logger
from app.core.security import (
    create_app_session_token,
    decode_app_session_token,
    generate_sso_code,
    hash_sso_code,
)
from app.database.session import DatabaseSession
from app.models.application import Application
from app.models.sso_handoff_code import SsoHandoffCode
from app.models.user import User
from app.schemas.applications import AccessState
from app.services.applications import compute_access

logger = get_logger(__name__)

SSO_CODE_TTL = timedelta(seconds=60)


class SsoError(Exception):
    """Base class of the handoff's domain errors (mapped to HTTP by the route)."""


class SsoApplicationNotFound(SsoError):
    """Unknown or inactive application, or one with no registered callback."""


class SsoAccessDenied(SsoError):
    """The user may not open this application (role below `min_role`)."""


class SsoInvalidGrant(SsoError):
    """Code or session token unusable: unknown, expired, consumed, revoked.

    Deliberately one error for every cause — no oracle on why it failed.
    """


class SsoWrongApplication(SsoError):
    """The calling gate is not allowed to act for this code's / token's app."""


@dataclass(frozen=True)
class AppSession:
    """An issued app session token and its absolute expiry."""

    token: str
    expires_at: datetime


async def _active_application(
    session: DatabaseSession, application_key: str
) -> Application | None:
    result = await session.execute(
        select(Application).where(
            Application.key == application_key,
            Application.is_active.is_(True),
        )
    )
    return result.scalar_one_or_none()


def _with_query(url: str, params: list[tuple[str, str]]) -> str:
    """Append `params` to `url`, keeping any query it already has."""
    parts = urlsplit(url)
    query = urlencode([*parse_qsl(parts.query, keep_blank_values=True), *params])
    return urlunsplit(parts._replace(query=query))


def _issue(user: User, application: Application, auth_time: datetime) -> AppSession:
    token, expires_at = create_app_session_token(
        sub=str(user.id),
        role=user.role.value,
        token_version=user.token_version,
        audience=application.key,
        auth_time=auth_time,
    )
    return AppSession(token=token, expires_at=expires_at)


async def authorize(
    session: DatabaseSession, user: User, application_key: str, state: str
) -> str:
    """Issue a handoff code for `user` → `application_key`; return the redirect.

    Raises `SsoApplicationNotFound` (unknown / inactive / no callback) or
    `SsoAccessDenied` (the launcher would show `role_denied`).
    """
    application = await _active_application(session, application_key)
    if application is None or not application.sso_redirect_uri:
        raise SsoApplicationNotFound
    if compute_access(application, user) is not AccessState.open:
        logger.info(
            "SSO authorize denied: user=%s application=%s", user.id, application.key
        )
        raise SsoAccessDenied

    code = generate_sso_code()
    session.add(
        SsoHandoffCode(
            code_hash=hash_sso_code(code),
            user_id=user.id,
            application_id=application.id,
            expires_at=datetime.now(UTC) + SSO_CODE_TTL,
        )
    )
    await session.commit()
    logger.info("SSO code issued: user=%s application=%s", user.id, application.key)
    return _with_query(application.sso_redirect_uri, [("code", code), ("state", state)])


async def exchange(
    session: DatabaseSession, allowed_applications: list[str], code: str
) -> AppSession:
    """Redeem a handoff code for an app session token.

    `allowed_applications` are the keys the calling gate's scopes cover.
    Raises `SsoInvalidGrant`, `SsoWrongApplication` or `SsoAccessDenied`.
    """
    now = datetime.now(UTC)
    result = await session.execute(
        select(SsoHandoffCode, Application)
        .join(Application, Application.id == SsoHandoffCode.application_id)
        .where(SsoHandoffCode.code_hash == hash_sso_code(code))
    )
    row = result.one_or_none()
    if row is None:
        raise SsoInvalidGrant
    handoff, application = row.tuple()
    if handoff.consumed_at is not None or handoff.expires_at <= now:
        raise SsoInvalidGrant
    if application.key not in allowed_applications:
        # Not consumed: the rightful gate can still redeem it within its TTL.
        logger.warning(
            "SSO code presented by a gate scoped to other applications: application=%s",
            application.key,
        )
        raise SsoWrongApplication

    # Atomic single use: of two concurrent redemptions, exactly one matches.
    consumed = await session.execute(
        update(SsoHandoffCode)
        .where(
            SsoHandoffCode.id == handoff.id,
            SsoHandoffCode.consumed_at.is_(None),
            SsoHandoffCode.expires_at > now,
        )
        .values(consumed_at=now)
        .returning(SsoHandoffCode.id)
        .execution_options(synchronize_session=False)
    )
    if consumed.scalar_one_or_none() is None:
        await session.rollback()
        raise SsoInvalidGrant
    await session.commit()

    user = await session.get(User, handoff.user_id)
    if user is None or not user.is_active or not application.is_active:
        raise SsoInvalidGrant
    # Re-checked: the role may have changed since the code was issued.
    if compute_access(application, user) is not AccessState.open:
        raise SsoAccessDenied

    logger.info("SSO code redeemed: user=%s application=%s", user.id, application.key)
    return _issue(user, application, auth_time=now)


async def renew(
    session: DatabaseSession, allowed_applications: list[str], session_token: str
) -> AppSession:
    """Renew an app session token after re-checking revocation and access.

    Keeps the original `auth_time`, so the absolute expiry never moves.
    Raises `SsoInvalidGrant`, `SsoWrongApplication` or `SsoAccessDenied`.
    """
    try:
        data = decode_app_session_token(session_token, audiences=allowed_applications)
    except jwt.InvalidAudienceError as err:
        raise SsoWrongApplication from err
    except jwt.PyJWTError as err:
        raise SsoInvalidGrant from err

    try:
        user_id = uuid.UUID(data.sub)
    except ValueError as err:
        raise SsoInvalidGrant from err
    user = await session.get(User, user_id)
    if user is None or not user.is_active or user.token_version != data.token_version:
        raise SsoInvalidGrant
    application = await _active_application(session, data.audience)
    if application is None:
        raise SsoInvalidGrant
    if compute_access(application, user) is not AccessState.open:
        logger.info(
            "SSO renewal denied: user=%s application=%s", user.id, application.key
        )
        raise SsoAccessDenied

    return _issue(user, application, auth_time=data.auth_time)
