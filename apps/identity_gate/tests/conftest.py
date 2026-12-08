"""Shared fixtures: an RSA key standing in for identity's, a JWKS mock, and
a gate app wired to a mocked identity (respx).

No real identity is involved: tokens are signed here with the same claim
shape `apps/barrins_identity/app/core/security.py` produces.
"""

import base64
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import jwt
import pytest
import respx
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey

from app.config import GateSettings
from app.main import create_app

IDENTITY = "https://identity.test"
GOBLIN = "https://goblin.test"
GATE = "https://karn.test"
APP_KEY = "karn_jupyter"
KID = "test-kid"
USER_ID = "6f1c2b9e-1111-4a5b-9c3d-000000000001"


@pytest.fixture(scope="session")
def private_key() -> RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _b64url_uint(value: int) -> str:
    length = (value.bit_length() + 7) // 8
    return base64.urlsafe_b64encode(value.to_bytes(length, "big")).rstrip(b"=").decode()


def jwks_document(key: RSAPrivateKey) -> dict[str, Any]:
    numbers = key.public_key().public_numbers()
    return {
        "keys": [
            {
                "kty": "RSA",
                "use": "sig",
                "alg": "RS256",
                "kid": KID,
                "n": _b64url_uint(numbers.n),
                "e": _b64url_uint(numbers.e),
            }
        ]
    }


def app_session_token(
    key: RSAPrivateKey,
    *,
    issued_ago: float = 0,
    audience: str = APP_KEY,
    token_type: str = "app_session",
    expires_in: timedelta = timedelta(days=7),
) -> str:
    now = time.time()
    return jwt.encode(
        {
            "sub": USER_ID,
            "role": "user",  # never read by the gate (A-2.3)
            "tkv": 0,
            "aud": audience,
            "type": token_type,
            "account_type": "user",
            "auth_time": int(now - issued_ago),
            "iat": int(now - issued_ago),
            "exp": datetime.now(UTC) + expires_in,
        },
        key,
        algorithm="RS256",
        headers={"kid": KID},
    )


def session_body(token: str) -> dict[str, str]:
    return {
        "session_token": token,
        "token_type": "app_session",
        "expires_at": (datetime.now(UTC) + timedelta(days=7)).isoformat(),
    }


def settings(**overrides: Any) -> GateSettings:
    values: dict[str, Any] = {
        "application_key": APP_KEY,
        "identity_service_url": IDENTITY,
        "goblin_guide_url": GOBLIN,
        "service_client_id": "sa_gate",
        "service_client_secret": "gate-secret",
    }
    values.update(overrides)
    return GateSettings(_env_file=None, **values)  # ty: ignore[unknown-argument]


@pytest.fixture()
def identity(private_key: RSAPrivateKey) -> respx.MockRouter:
    """A mocked identity: JWKS + service-token always answer; SSO routes are
    left for each test to define."""
    with respx.mock(base_url=IDENTITY, assert_all_called=False) as router:
        router.get("/.well-known/jwks.json").respond(
            200, json=jwks_document(private_key)
        )
        router.post("/api/v1/service-token", name="service_token").respond(
            200,
            json={"access_token": "svc-1", "token_type": "bearer", "expires_in": 900},
        )
        yield router


@pytest.fixture()
async def gate(identity: respx.MockRouter) -> AsyncIterator[httpx.AsyncClient]:
    """The gate app (secure cookies) behind an httpx client on `GATE`."""
    async with httpx.AsyncClient() as outbound:
        app = create_app(settings(), http_client=outbound)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=GATE
        ) as client:
            yield client
