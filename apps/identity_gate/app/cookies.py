"""The gate's two cookies and the `next` path it carries through the handoff.

- session cookie — the app session token issued by identity.
- state cookie   — the random `state` of an in-flight handoff, plus the
  path to return to; lives at most `STATE_TTL_SECONDS`.

Both are `HttpOnly`, `SameSite=Lax`, `Path=/` and host-only (no `Domain`).
With `cookie_secure` (the default) they are also `Secure` and carry the
`__Host-` prefix, which browsers only accept under exactly those
attributes: a sibling `*.barrins-codex.org` site cannot plant or overwrite
them, so it cannot force a victim into someone else's session.
"""

import base64
import binascii
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import Response

STATE_TTL_SECONDS = 600
_MAX_NEXT_LENGTH = 2048
_GATE_PREFIX = "/_gate"


@dataclass(frozen=True)
class CookieNames:
    session: str
    state: str


def cookie_names(*, secure: bool) -> CookieNames:
    prefix = "__Host-" if secure else ""
    return CookieNames(session=f"{prefix}gate_session", state=f"{prefix}gate_state")


def safe_next(candidate: str | None) -> str:
    """Return `candidate` if it is a same-origin path, else `/`.

    Rejects absolute and protocol-relative URLs (`//host`, `/\\host`),
    control characters, over-long values, and the gate's own routes (which
    would loop).
    """
    if (
        not candidate
        or len(candidate) > _MAX_NEXT_LENGTH
        or not candidate.startswith("/")
        or candidate.startswith(("//", "/\\"))
        or any(ord(char) < 0x20 or ord(char) == 0x7F for char in candidate)
        or candidate == _GATE_PREFIX
        or candidate.startswith(f"{_GATE_PREFIX}/")
    ):
        return "/"
    return candidate


@dataclass(frozen=True)
class PendingHandoff:
    """What the state cookie holds while the user is away at Goblin Guide."""

    state: str
    next_path: str

    def matches(self, state: str) -> bool:
        return hmac.compare_digest(self.state.encode(), state.encode())


def new_handoff(next_path: str) -> PendingHandoff:
    return PendingHandoff(
        state=secrets.token_urlsafe(32), next_path=safe_next(next_path)
    )


def encode_handoff(handoff: PendingHandoff) -> str:
    encoded_next = base64.urlsafe_b64encode(handoff.next_path.encode()).decode()
    return f"{handoff.state}.{encoded_next}"


def decode_handoff(raw: str | None) -> PendingHandoff | None:
    if not raw or "." not in raw:
        return None
    state, encoded_next = raw.split(".", 1)
    if not state:
        return None
    try:
        # Strict: urlsafe_b64decode would silently drop invalid characters.
        next_path = base64.b64decode(
            encoded_next, altchars=b"-_", validate=True
        ).decode()
    except binascii.Error, UnicodeDecodeError:
        return None
    return PendingHandoff(state=state, next_path=safe_next(next_path))


def _set(
    response: Response, name: str, value: str, *, max_age: int, secure: bool
) -> None:
    response.set_cookie(
        key=name,
        value=value,
        max_age=max_age,
        path="/",
        secure=secure,
        httponly=True,
        samesite="lax",
    )


def set_state_cookie(
    response: Response, names: CookieNames, handoff: PendingHandoff, *, secure: bool
) -> None:
    _set(
        response,
        names.state,
        encode_handoff(handoff),
        max_age=STATE_TTL_SECONDS,
        secure=secure,
    )


def set_session_cookie(
    response: Response,
    names: CookieNames,
    token: str,
    expires_at: datetime,
    *,
    secure: bool,
) -> None:
    max_age = max(int((expires_at - datetime.now(UTC)).total_seconds()), 0)
    _set(response, names.session, token, max_age=max_age, secure=secure)


def clear_cookie(response: Response, name: str, *, secure: bool) -> None:
    response.delete_cookie(
        key=name, path="/", secure=secure, httponly=True, samesite="lax"
    )
