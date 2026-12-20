"""Tests for the Goblin Guide SSO handoff routes (ADR-21).

Covers the negative cases of T9's acceptance plan (A-3 handoff hardening,
A-4 token isolation, B revocation) so the manual run is not their only
guard. Concurrent double redemption (A-3.8) is guaranteed by the
conditional UPDATE in `services/sso.py::exchange`; the shared test
connection can't issue truly parallel requests, so it is covered here as
a sequential replay and checked for real during the manual run.
"""

from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.config import settings
from app.core.security import (
    create_access_token,
    create_app_session_token,
    create_refresh_token,
    create_service_token,
    generate_sso_code,
    hash_password,
    hash_sso_code,
)
from app.models.application import Application, SsoMode
from app.models.service_account import ServiceAccount
from app.models.sso_handoff_code import SsoHandoffCode
from app.models.user import User, UserRole

AUTHORIZE_URL = "/api/v1/sso/authorize"
TOKEN_URL = "/api/v1/sso/token"
REFRESH_URL = "/api/v1/sso/refresh"
CALLBACK = "https://karn.test/_gate/callback"


# ---------------------------------------------------------------------------
# Helpers & fixtures
# ---------------------------------------------------------------------------


def _user_headers(user: User) -> dict[str, str]:
    token = create_access_token(
        {
            "sub": str(user.id),
            "role": user.role.value,
            "email": user.email,
            "tkv": user.token_version,
        }
    )
    return {"Authorization": f"Bearer {token}"}


def _service_headers(account: ServiceAccount) -> dict[str, str]:
    token = create_service_token(
        {
            "sub": account.client_id,
            "scopes": account.scopes,
            "tkv": account.token_version,
        }
    )
    return {"Authorization": f"Bearer {token}"}


async def _make_user(db_session, role: UserRole, *, active: bool = True) -> User:
    user = User(
        email=f"{role.value}-{active}-sso@example.com",
        username=f"{role.value}_{int(active)}_sso",
        hashed_password=hash_password("User#Pass1word"),
        role=role,
        is_active=active,
        is_verified=True,
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    return user


async def _make_gate(db_session, client_id: str, scopes: list[str]) -> ServiceAccount:
    account = ServiceAccount(
        client_id=client_id,
        hashed_client_secret=hash_password("secret-value"),
        scopes=scopes,
        is_active=True,
    )
    db_session.add(account)
    await db_session.commit()
    await db_session.refresh(account)
    return account


@pytest.fixture()
async def apps(db_session) -> dict[str, Application]:
    karn = Application(
        key="karn_jupyter",
        name="Karn Tablets",
        description="ML.",
        url="https://karn.test",
        logo_svg="<svg/>",
        needs_authentication=True,
        is_role_restricted=True,
        min_role=UserRole.ml_developer,
        sso_redirect_uri=CALLBACK,
        sso_mode=SsoMode.code,
        sort_order=30,
    )
    other = Application(
        key="other_gated",
        name="Other gated app",
        description="Other.",
        url="https://other.test",
        logo_svg="<svg/>",
        needs_authentication=True,
        sso_redirect_uri="https://other.test/_gate/callback?tenant=x",
        sso_mode=SsoMode.code,
        sort_order=40,
    )
    session = Application(
        key="tamiyo_scroll",
        name="Tamiyo Scroll",
        description="Decks.",
        url="https://tamiyo.test/",
        logo_svg="<svg/>",
        needs_authentication=True,
        sso_mode=SsoMode.session,
        sort_order=10,
    )
    no_sso = Application(
        key="tolaria_news",
        name="Tolaria News",
        description="News.",
        url="https://tolaria.test",
        logo_svg="<svg/>",
        needs_authentication=False,
        sort_order=20,
    )
    inactive = Application(
        key="retired_app",
        name="Retired",
        description="Gone.",
        url="https://retired.test",
        logo_svg="<svg/>",
        needs_authentication=True,
        sso_redirect_uri="https://retired.test/_gate/callback",
        sso_mode=SsoMode.code,
        is_active=False,
        sort_order=50,
    )
    db_session.add_all([karn, other, session, no_sso, inactive])
    await db_session.commit()
    return {
        "karn": karn,
        "other": other,
        "session": session,
        "no_sso": no_sso,
        "inactive": inactive,
    }


@pytest.fixture()
async def karn_gate(db_session) -> ServiceAccount:
    return await _make_gate(
        db_session, "sa_karn_gate", ["identity:sso:exchange:karn_jupyter"]
    )


@pytest.fixture()
async def other_gate(db_session) -> ServiceAccount:
    return await _make_gate(
        db_session, "sa_other_gate", ["identity:sso:exchange:other_gated"]
    )


@pytest.fixture()
async def ml_user(db_session) -> User:
    return await _make_user(db_session, UserRole.ml_developer)


async def _authorize(
    client: AsyncClient, user: User, app_key: str = "karn_jupyter"
) -> str:
    resp = await client.post(
        AUTHORIZE_URL,
        json={"application_key": app_key, "state": "st-123"},
        headers=_user_headers(user),
    )
    assert resp.status_code == 200, resp.text
    return parse_qs(urlsplit(resp.json()["redirect_url"]).query)["code"][0]


async def _redeem(client: AsyncClient, gate: ServiceAccount, code: str):
    return await client.post(
        TOKEN_URL, json={"code": code}, headers=_service_headers(gate)
    )


# ---------------------------------------------------------------------------
# POST /sso/authorize
# ---------------------------------------------------------------------------


class TestAuthorize:
    async def test_requires_user_token(self, client: AsyncClient, apps):
        resp = await client.post(
            AUTHORIZE_URL, json={"application_key": "karn_jupyter", "state": "s"}
        )
        assert resp.status_code == 401

    async def test_service_token_rejected(self, client: AsyncClient, apps, karn_gate):
        resp = await client.post(
            AUTHORIZE_URL,
            json={"application_key": "karn_jupyter", "state": "s"},
            headers=_service_headers(karn_gate),
        )
        assert resp.status_code == 401

    @pytest.mark.parametrize("app_key", ["unknown_app", "tolaria_news", "retired_app"])
    async def test_unknown_inactive_or_no_sso_mode_is_404(
        self, client: AsyncClient, apps, ml_user, app_key
    ):
        resp = await client.post(
            AUTHORIZE_URL,
            json={"application_key": app_key, "state": "s"},
            headers=_user_headers(ml_user),
        )
        assert resp.status_code == 404

    @pytest.mark.parametrize("role", [UserRole.user, UserRole.moderator])
    async def test_role_below_min_role_is_403_and_issues_no_code(
        self, client: AsyncClient, db_session, apps, role
    ):
        user = await _make_user(db_session, role)
        resp = await client.post(
            AUTHORIZE_URL,
            json={"application_key": "karn_jupyter", "state": "s"},
            headers=_user_headers(user),
        )
        assert resp.status_code == 403
        rows = (await db_session.execute(select(SsoHandoffCode))).scalars().all()
        assert rows == []

    @pytest.mark.parametrize("role", [UserRole.ml_developer, UserRole.admin])
    async def test_allowed_roles_get_redirect_to_registered_callback(
        self, client: AsyncClient, db_session, apps, role
    ):
        user = await _make_user(db_session, role)
        resp = await client.post(
            AUTHORIZE_URL,
            json={"application_key": "karn_jupyter", "state": "a b&c=d"},
            headers=_user_headers(user),
        )
        assert resp.status_code == 200
        url = urlsplit(resp.json()["redirect_url"])
        assert f"{url.scheme}://{url.netloc}{url.path}" == CALLBACK
        query = parse_qs(url.query)
        assert query["state"] == ["a b&c=d"]
        code = query["code"][0]

        row = (await db_session.execute(select(SsoHandoffCode))).scalar_one()
        assert row.code_hash == hash_sso_code(code)
        assert row.code_hash != code
        assert row.user_id == user.id
        assert row.consumed_at is None
        remaining = row.expires_at - datetime.now(UTC)
        assert timedelta(seconds=50) < remaining <= timedelta(seconds=60)

    async def test_existing_callback_query_is_kept(
        self, client: AsyncClient, apps, ml_user
    ):
        resp = await client.post(
            AUTHORIZE_URL,
            json={"application_key": "other_gated", "state": "s"},
            headers=_user_headers(ml_user),
        )
        assert resp.status_code == 200
        query = parse_qs(urlsplit(resp.json()["redirect_url"]).query)
        assert query["tenant"] == ["x"]
        assert "code" in query

    @pytest.mark.parametrize("body", [{"state": ""}, {}, {"state": None}])
    async def test_state_is_required_in_code_mode(
        self, client: AsyncClient, db_session, apps, ml_user, body
    ):
        resp = await client.post(
            AUTHORIZE_URL,
            json={"application_key": "karn_jupyter", **body},
            headers=_user_headers(ml_user),
        )
        assert resp.status_code == 422
        rows = (await db_session.execute(select(SsoHandoffCode))).scalars().all()
        assert rows == []


# ---------------------------------------------------------------------------
# POST /sso/authorize, session mode (ADR-21 phase 2)
# ---------------------------------------------------------------------------


class TestAuthorizeSessionMode:
    async def _authorize(
        self, client: AsyncClient, user: User, **body: str | None
    ) -> httpx.Response:
        return await client.post(
            AUTHORIZE_URL,
            json={"application_key": "tamiyo_scroll", **body},
            headers=_user_headers(user),
        )

    @pytest.mark.parametrize(
        "role", [UserRole.user, UserRole.moderator, UserRole.ml_developer]
    )
    async def test_returns_app_url_without_code(
        self, client: AsyncClient, db_session, apps, role
    ):
        user = await _make_user(db_session, role)
        resp = await self._authorize(client, user)
        assert resp.status_code == 200
        assert resp.json() == {"redirect_url": "https://tamiyo.test/"}
        rows = (await db_session.execute(select(SsoHandoffCode))).scalars().all()
        assert rows == []

    async def test_state_is_optional_and_ignored(
        self, client: AsyncClient, apps, ml_user
    ):
        resp = await self._authorize(client, ml_user, state="st-123")
        assert resp.status_code == 200
        assert resp.json()["redirect_url"] == "https://tamiyo.test/"

    @pytest.mark.parametrize(
        "next_path",
        ["/tracker", "/team/ABC?tab=decks", "/decklist#mainboard", "/@evil.test"],
    )
    async def test_same_origin_next_is_kept(
        self, client: AsyncClient, apps, ml_user, next_path
    ):
        resp = await self._authorize(client, ml_user, next=next_path)
        assert resp.status_code == 200
        assert resp.json()["redirect_url"] == f"https://tamiyo.test{next_path}"

    @pytest.mark.parametrize(
        "next_path",
        [
            "https://evil.test/",
            "//evil.test/",
            "/\\evil.test/",
            "evil.test",
            "javascript:alert(1)",
            "/tracker\r\nSet-Cookie: x=1",
            "",
        ],
    )
    async def test_other_next_falls_back_to_root(
        self, client: AsyncClient, apps, ml_user, next_path
    ):
        resp = await self._authorize(client, ml_user, next=next_path)
        assert resp.status_code == 200
        assert resp.json()["redirect_url"] == "https://tamiyo.test/"

    async def test_next_too_long_is_422(self, client: AsyncClient, apps, ml_user):
        resp = await self._authorize(client, ml_user, next="/" + "a" * 2048)
        assert resp.status_code == 422

    async def test_requires_user_token(self, client: AsyncClient, apps):
        resp = await client.post(
            AUTHORIZE_URL, json={"application_key": "tamiyo_scroll"}
        )
        assert resp.status_code == 401

    async def test_inactive_application_is_404(
        self, client: AsyncClient, db_session, apps, ml_user
    ):
        apps["session"].is_active = False
        await db_session.commit()
        resp = await self._authorize(client, ml_user)
        assert resp.status_code == 404

    async def test_role_restriction_still_applies(
        self, client: AsyncClient, db_session, apps
    ):
        apps["session"].is_role_restricted = True
        apps["session"].min_role = UserRole.moderator
        await db_session.commit()
        user = await _make_user(db_session, UserRole.user)
        resp = await self._authorize(client, user)
        assert resp.status_code == 403


# ---------------------------------------------------------------------------
# POST /sso/token
# ---------------------------------------------------------------------------


class TestExchange:
    async def test_happy_path_returns_app_scoped_session(
        self, client: AsyncClient, apps, ml_user, karn_gate
    ):
        code = await _authorize(client, ml_user)
        resp = await _redeem(client, karn_gate, code)

        assert resp.status_code == 200
        body = resp.json()
        assert body["token_type"] == "app_session"
        payload = jwt.decode(body["session_token"], options={"verify_signature": False})
        assert payload["aud"] == "karn_jupyter"
        assert payload["type"] == "app_session"
        assert payload["sub"] == str(ml_user.id)
        assert payload["tkv"] == ml_user.token_version
        assert "email" not in payload

    async def test_requires_service_token(self, client: AsyncClient, apps, ml_user):
        resp = await client.post(TOKEN_URL, json={"code": "x"})
        assert resp.status_code == 401
        resp = await client.post(
            TOKEN_URL, json={"code": "x"}, headers=_user_headers(ml_user)
        )
        assert resp.status_code == 401

    async def test_service_account_without_sso_scope_is_403(
        self, client: AsyncClient, db_session, apps
    ):
        reader = await _make_gate(db_session, "sa_reader", ["identity:users:read"])
        resp = await _redeem(client, reader, "anything")
        assert resp.status_code == 403

    async def test_bare_prefix_scope_does_not_count(
        self, client: AsyncClient, db_session, apps
    ):
        odd = await _make_gate(db_session, "sa_odd", ["identity:sso:exchange:"])
        resp = await _redeem(client, odd, "anything")
        assert resp.status_code == 403

    async def test_code_is_single_use(
        self, client: AsyncClient, apps, ml_user, karn_gate
    ):
        code = await _authorize(client, ml_user)
        assert (await _redeem(client, karn_gate, code)).status_code == 200
        assert (await _redeem(client, karn_gate, code)).status_code == 401

    async def test_expired_code_rejected(
        self, client: AsyncClient, db_session, apps, ml_user, karn_gate
    ):
        code = generate_sso_code()
        db_session.add(
            SsoHandoffCode(
                code_hash=hash_sso_code(code),
                user_id=ml_user.id,
                application_id=apps["karn"].id,
                expires_at=datetime.now(UTC) - timedelta(seconds=1),
            )
        )
        await db_session.commit()
        assert (await _redeem(client, karn_gate, code)).status_code == 401

    async def test_failures_share_one_answer(
        self, client: AsyncClient, db_session, apps, ml_user, karn_gate
    ):
        unknown = await _redeem(client, karn_gate, "never-issued")

        expired_code = generate_sso_code()
        db_session.add(
            SsoHandoffCode(
                code_hash=hash_sso_code(expired_code),
                user_id=ml_user.id,
                application_id=apps["karn"].id,
                expires_at=datetime.now(UTC) - timedelta(seconds=1),
            )
        )
        await db_session.commit()
        expired = await _redeem(client, karn_gate, expired_code)

        used_code = await _authorize(client, ml_user)
        await _redeem(client, karn_gate, used_code)
        consumed = await _redeem(client, karn_gate, used_code)

        statuses = {r.status_code for r in (unknown, expired, consumed)}
        # Compare code + message only: every error body also carries its own
        # timestamp and request id.
        details = {
            (r.json()["error"]["code"], r.json()["error"]["message"])
            for r in (unknown, expired, consumed)
        }
        assert statuses == {401}
        assert len(details) == 1

    async def test_gate_of_another_app_is_403_and_code_survives(
        self, client: AsyncClient, apps, ml_user, karn_gate, other_gate
    ):
        code = await _authorize(client, ml_user)
        assert (await _redeem(client, other_gate, code)).status_code == 403
        assert (await _redeem(client, karn_gate, code)).status_code == 200

    async def test_role_lowered_after_authorize_is_403(
        self, client: AsyncClient, db_session, apps, ml_user, karn_gate
    ):
        code = await _authorize(client, ml_user)
        ml_user.role = UserRole.user
        await db_session.commit()
        assert (await _redeem(client, karn_gate, code)).status_code == 403

    async def test_deactivated_after_authorize_is_401(
        self, client: AsyncClient, db_session, apps, ml_user, karn_gate
    ):
        code = await _authorize(client, ml_user)
        ml_user.is_active = False
        await db_session.commit()
        assert (await _redeem(client, karn_gate, code)).status_code == 401


# ---------------------------------------------------------------------------
# POST /sso/refresh
# ---------------------------------------------------------------------------


async def _session_token(client: AsyncClient, user: User, gate: ServiceAccount) -> str:
    code = await _authorize(client, user)
    resp = await _redeem(client, gate, code)
    assert resp.status_code == 200, resp.text
    return resp.json()["session_token"]


async def _refresh(client: AsyncClient, gate: ServiceAccount, token: str):
    return await client.post(
        REFRESH_URL, json={"session_token": token}, headers=_service_headers(gate)
    )


class TestRefresh:
    async def test_rotates_and_keeps_auth_time(
        self, client: AsyncClient, apps, ml_user, karn_gate
    ):
        token = await _session_token(client, ml_user, karn_gate)
        resp = await _refresh(client, karn_gate, token)

        assert resp.status_code == 200
        old = jwt.decode(token, options={"verify_signature": False})
        new = jwt.decode(
            resp.json()["session_token"], options={"verify_signature": False}
        )
        assert new["auth_time"] == old["auth_time"]
        assert new["exp"] == old["exp"]
        assert new["aud"] == "karn_jupyter"

    async def test_revoked_token_version_is_401(
        self, client: AsyncClient, db_session, apps, ml_user, karn_gate
    ):
        token = await _session_token(client, ml_user, karn_gate)
        ml_user.token_version += 1
        await db_session.commit()
        assert (await _refresh(client, karn_gate, token)).status_code == 401

    async def test_demoted_user_is_403(
        self, client: AsyncClient, db_session, apps, ml_user, karn_gate
    ):
        token = await _session_token(client, ml_user, karn_gate)
        ml_user.role = UserRole.user
        await db_session.commit()
        assert (await _refresh(client, karn_gate, token)).status_code == 403

    async def test_min_role_raised_on_the_application_is_403(
        self, client: AsyncClient, db_session, apps, ml_user, karn_gate
    ):
        token = await _session_token(client, ml_user, karn_gate)
        apps["karn"].min_role = UserRole.admin
        await db_session.commit()
        assert (await _refresh(client, karn_gate, token)).status_code == 403

    async def test_deactivated_user_is_401(
        self, client: AsyncClient, db_session, apps, ml_user, karn_gate
    ):
        token = await _session_token(client, ml_user, karn_gate)
        ml_user.is_active = False
        await db_session.commit()
        assert (await _refresh(client, karn_gate, token)).status_code == 401

    async def test_deactivated_application_is_401(
        self, client: AsyncClient, db_session, apps, ml_user, karn_gate
    ):
        token = await _session_token(client, ml_user, karn_gate)
        apps["karn"].is_active = False
        await db_session.commit()
        assert (await _refresh(client, karn_gate, token)).status_code == 401

    async def test_gate_of_another_app_is_403(
        self, client: AsyncClient, apps, ml_user, karn_gate, other_gate
    ):
        token = await _session_token(client, ml_user, karn_gate)
        assert (await _refresh(client, other_gate, token)).status_code == 403

    async def test_expired_session_is_401(
        self, client: AsyncClient, apps, ml_user, karn_gate
    ):
        long_ago = datetime.now(UTC) - timedelta(
            days=settings.base.refresh_token_expire_days + 1
        )
        token, _ = create_app_session_token(
            sub=str(ml_user.id),
            role=ml_user.role.value,
            token_version=ml_user.token_version,
            audience="karn_jupyter",
            auth_time=long_ago,
        )
        assert (await _refresh(client, karn_gate, token)).status_code == 401

    async def test_user_refresh_token_is_401(
        self, client: AsyncClient, apps, ml_user, karn_gate
    ):
        user_refresh = create_refresh_token(
            {
                "sub": str(ml_user.id),
                "role": ml_user.role.value,
                "email": ml_user.email,
                "tkv": ml_user.token_version,
            }
        )
        assert (await _refresh(client, karn_gate, user_refresh)).status_code == 401

    async def test_garbage_is_401(self, client: AsyncClient, apps, karn_gate):
        assert (await _refresh(client, karn_gate, "not-a-jwt")).status_code == 401

    async def test_unknown_user_is_401(self, client: AsyncClient, apps, karn_gate):
        token, _ = create_app_session_token(
            sub="00000000-0000-4000-8000-000000000000",
            role="admin",
            token_version=0,
            audience="karn_jupyter",
            auth_time=datetime.now(UTC),
        )
        assert (await _refresh(client, karn_gate, token)).status_code == 401

    async def test_non_uuid_subject_is_401(self, client: AsyncClient, apps, karn_gate):
        token, _ = create_app_session_token(
            sub="not-a-uuid",
            role="admin",
            token_version=0,
            audience="karn_jupyter",
            auth_time=datetime.now(UTC),
        )
        assert (await _refresh(client, karn_gate, token)).status_code == 401


# ---------------------------------------------------------------------------
# Token isolation (A-4)
# ---------------------------------------------------------------------------


class TestIsolation:
    async def test_app_session_is_not_a_user_bearer(
        self, client: AsyncClient, apps, ml_user, karn_gate
    ):
        token = await _session_token(client, ml_user, karn_gate)
        resp = await client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}
        )
        assert resp.status_code == 401

    async def test_user_access_token_cannot_be_renewed_as_session(
        self, client: AsyncClient, apps, ml_user, karn_gate
    ):
        access = _user_headers(ml_user)["Authorization"].removeprefix("Bearer ")
        assert (await _refresh(client, karn_gate, access)).status_code == 401
