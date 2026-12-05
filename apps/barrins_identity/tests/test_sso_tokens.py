"""Unit tests for the app session token and SSO code helpers (ADR-21).

Pure functions — no database needed.
"""

from datetime import UTC, datetime, timedelta

import jwt
import pytest

from app.config import settings
from app.core.security import (
    create_access_token,
    create_app_session_token,
    create_refresh_token,
    decode_access_token,
    decode_app_session_token,
    decode_refresh_token,
    generate_sso_code,
    hash_sso_code,
)

SUB = "6f1c2b9e-1111-4a5b-9c3d-000000000001"


def _app_token(
    audience: str = "karn_jupyter", auth_time: datetime | None = None
) -> tuple[str, datetime]:
    return create_app_session_token(
        sub=SUB,
        role="ml_developer",
        token_version=3,
        audience=audience,
        auth_time=auth_time or datetime.now(UTC),
    )


class TestAppSessionToken:
    def test_round_trip(self):
        auth_time = datetime.now(UTC).replace(microsecond=0)
        token, _ = _app_token(auth_time=auth_time)

        data = decode_app_session_token(token, audiences=["karn_jupyter"])

        assert data.sub == SUB
        assert data.role.value == "ml_developer"
        assert data.token_version == 3
        assert data.audience == "karn_jupyter"
        assert data.auth_time == auth_time

    def test_claims_shape(self):
        token, _ = _app_token()
        payload = jwt.decode(token, options={"verify_signature": False})

        assert payload["type"] == "app_session"
        assert payload["account_type"] == "user"
        assert payload["aud"] == "karn_jupyter"
        assert "email" not in payload
        assert jwt.get_unverified_header(token)["kid"] == settings.base.jwt_kid

    def test_expiry_is_absolute_from_auth_time(self):
        auth_time = datetime.now(UTC).replace(microsecond=0) - timedelta(days=1)
        _, expires_at = _app_token(auth_time=auth_time)

        assert expires_at == auth_time + timedelta(
            days=settings.base.refresh_token_expire_days
        )

    def test_accepts_any_listed_audience(self):
        token, _ = _app_token(audience="karn_jupyter")
        data = decode_app_session_token(token, audiences=["other_app", "karn_jupyter"])
        assert data.audience == "karn_jupyter"

    def test_other_audience_raises_invalid_audience(self):
        token, _ = _app_token(audience="karn_jupyter")
        with pytest.raises(jwt.InvalidAudienceError):
            decode_app_session_token(token, audiences=["other_app"])

    def test_expired_session_rejected(self):
        long_ago = datetime.now(UTC) - timedelta(
            days=settings.base.refresh_token_expire_days + 1
        )
        token, _ = _app_token(auth_time=long_ago)
        with pytest.raises(jwt.ExpiredSignatureError):
            decode_app_session_token(token, audiences=["karn_jupyter"])

    def test_user_access_token_is_not_an_app_session(self):
        access = create_access_token(
            {"sub": SUB, "role": "admin", "email": "a@b.test", "tkv": 0}
        )
        with pytest.raises(jwt.PyJWTError):
            decode_app_session_token(access, audiences=["karn_jupyter"])

    def test_user_refresh_token_is_not_an_app_session(self):
        refresh = create_refresh_token(
            {"sub": SUB, "role": "admin", "email": "a@b.test", "tkv": 0}
        )
        with pytest.raises(jwt.PyJWTError):
            decode_app_session_token(refresh, audiences=["karn_jupyter"])

    def test_app_session_rejected_as_access_token(self):
        token, _ = _app_token()
        with pytest.raises(jwt.PyJWTError):
            decode_access_token(token)

    def test_app_session_rejected_as_refresh_token(self):
        token, _ = _app_token()
        with pytest.raises(jwt.PyJWTError):
            decode_refresh_token(token)

    def test_tampered_token_rejected(self):
        token, _ = _app_token()
        header, payload, signature = token.split(".")
        tampered = f"{header}.{payload}.{signature[:-4]}AAAA"
        with pytest.raises(jwt.PyJWTError):
            decode_app_session_token(tampered, audiences=["karn_jupyter"])

    def test_alg_none_rejected(self):
        forged = jwt.encode(
            {
                "sub": SUB,
                "role": "admin",
                "tkv": 0,
                "aud": "karn_jupyter",
                "type": "app_session",
                "account_type": "user",
                "auth_time": int(datetime.now(UTC).timestamp()),
                "iat": datetime.now(UTC),
                "exp": datetime.now(UTC) + timedelta(hours=1),
            },
            key=None,
            algorithm="none",
        )
        with pytest.raises(jwt.PyJWTError):
            decode_app_session_token(forged, audiences=["karn_jupyter"])


class TestSsoCode:
    def test_codes_are_unique_and_long(self):
        codes = {generate_sso_code() for _ in range(50)}
        assert len(codes) == 50
        assert all(len(code) >= 43 for code in codes)

    def test_hash_is_stable_and_not_the_code(self):
        code = generate_sso_code()
        assert hash_sso_code(code) == hash_sso_code(code)
        assert hash_sso_code(code) != code
        assert len(hash_sso_code(code)) == 64
