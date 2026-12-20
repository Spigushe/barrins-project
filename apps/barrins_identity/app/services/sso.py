"""Goblin Guide SSO handoff — business rules (ADR-21).

Three steps, each re-checking access with the *same* rule the Goblin Guide
launcher uses (`compute_access`, ADR-19) — the per-application role
threshold lives only in the `applications` row, never in a gate:

1. `authorize` — a signed-in user asks to open an application; identity
   issues a 60-second, single-use code and the redirect to the app's
   registered callback (`code` mode). A `session`-mode application (a
   browser SPA that restores its own session from identity's refresh
   cookie, ADR-21 phase 2) only gets the access check and a redirect to
   its `url`; steps 2 and 3 do not apply to it.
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
from app.models.application import Application, SsoMode
from app.models.sso_handoff_code import SsoHandoffCode
from app.models.user import User
from app.schemas.applications import AccessState
from app.services.applications import compute_access

logger = get_logger(__name__)

SSO_CODE_TTL = timedelta(seconds=60)


class SsoError(Exception):
    """Base class of the handoff's domain errors (mapped to HTTP by the route)."""


class SsoApplicationNotFound(SsoError):
    """Unknown or inactive application, or one not reachable through SSO."""


class SsoStateRequired(SsoError):
    """A `code`-mode application was asked for without the gate's `state`."""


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


def safe_next_path(candidate: str | None) -> str:
    """Return `candidate` if it is a same-origin path, else `/`.

    Rejects absolute and protocol-relative URLs (`//host`, `/\\host`) and
    control characters — the same rule as the gate's `safe_next`, applied
    here because identity builds the session-mode redirect itself.
    """
    if (
        not candidate
        or not candidate.startswith("/")
        or candidate.startswith(("//", "/\\"))
        or any(ord(char) < 0x20 or ord(char) == 0x7F for char in candidate)
    ):
        return "/"
    return candidate


async def authorize(
    session: DatabaseSession,
    user: User,
    application_key: str,
    state: str | None,
    next_path: str | None = None,
) -> str:
    """Check `user` may open `application_key`; return where to send them.

    `code` mode: issues a single-use handoff code and returns the registered
    callback with `code` and `state`. `session` mode: returns the
    application's `url` followed by `next_path` (same-origin paths only),
    no code stored.

    Raises `SsoApplicationNotFound` (unknown / inactive / no SSO mode),
    `SsoStateRequired` (`code` mode without `state`) or `SsoAccessDenied`
    (the launcher would show `role_denied`).
    """
    application = await _active_application(session, application_key)
    if application is None or application.sso_mode is None:
        raise SsoApplicationNotFound
    if application.sso_mode == SsoMode.code and not state:
        raise SsoStateRequired
    if compute_access(application, user) is not AccessState.open:
        logger.info(
            "SSO authorize denied: user=%s application=%s", user.id, application.key
        )
        raise SsoAccessDenied

    if application.sso_mode == SsoMode.session:
        logger.info(
            "SSO session return: user=%s application=%s", user.id, application.key
        )
        return application.url.rstrip("/") + safe_next_path(next_path)

    if not application.sso_redirect_uri or not state:
        # Unreachable while the CHECK constraints hold; narrows the types.
        raise SsoApplicationNotFound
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
