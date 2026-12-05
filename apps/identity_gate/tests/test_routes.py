"""End-to-end tests of the gate's routes against a mocked identity.

Maps to T9's acceptance plan: A-1 (redirect to sign-in), A-3.1/A-3.3/A-3.4
(callback hardening), A-4 (token isolation), B (revocation through
renewal), C-1 (cookie attributes), D-4 (fail closed), D-9 (no open redirect).
"""

from datetime import timedelta
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
import respx
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey

from app.cookies import decode_handoff
from app.main import create_app
from tests.conftest import (
    APP_KEY,
    GATE,
    GOBLIN,
    app_session_token,
    session_body,
    settings,
)

SESSION = "__Host-gate_session"
STATE = "__Host-gate_state"


def _cookies(response: httpx.Response) -> dict[str, SimpleCookie]:
    """Parse every Set-Cookie header, keyed by cookie name."""
    parsed: dict[str, SimpleCookie] = {}
    for header in response.headers.get_list("set-cookie"):
        jar = SimpleCookie()
        jar.load(header)
        for name in jar:
            parsed[name] = jar
    return parsed


def _attrs(response: httpx.Response, name: str) -> dict[str, str]:
    morsel = _cookies(response)[name][name]
    header = next(
        h for h in response.headers.get_list("set-cookie") if h.startswith(f"{name}=")
    )
    flags = {part.strip().lower() for part in header.split(";")}
    return {
        "value": morsel.value,
        "max-age": morsel["max-age"],
        "path": morsel["path"],
        "domain": morsel["domain"],
        "samesite": morsel["samesite"].lower(),
        "secure": "secure" in flags,
        "httponly": "httponly" in flags,
    }


async def _get(
    client: httpx.AsyncClient, path: str, cookies: dict[str, str] | None = None
):
    client.cookies.clear()
    headers = {}
    if cookies:
        headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
    return await client.get(path, headers=headers)


async def _start(client: httpx.AsyncClient, next_path: str = "/lab") -> tuple[str, str]:
    """Run /_gate/login; return (state, raw state cookie)."""
    response = await _get(client, f"/_gate/login?next={next_path}")
    state = parse_qs(urlsplit(response.headers["location"]).query)["state"][0]
    return state, _attrs(response, STATE)["value"]


def test_health_needs_no_identity():
    async def run():
        async with httpx.AsyncClient() as outbound:
            app = create_app(settings(), http_client=outbound)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=GATE
            ) as client:
                return await client.get("/_gate/health")

    import asyncio

    assert asyncio.run(run()).json() == {"status": "ok"}


class TestLogin:
    async def test_redirects_to_goblin_guide_with_app_and_state(self, gate):
        response = await _get(gate, "/_gate/login?next=/lab")

        assert response.status_code == 302
        location = urlsplit(response.headers["location"])
        assert (
            f"{location.scheme}://{location.netloc}{location.path}" == f"{GOBLIN}/sso"
        )
        query = parse_qs(location.query)
        assert query["app"] == [APP_KEY]
        assert len(query["state"][0]) >= 43
        assert response.headers["cache-control"] == "no-store"

    async def test_state_cookie_attributes(self, gate):
        response = await _get(gate, "/_gate/login?next=/lab")
        attrs = _attrs(response, STATE)

        assert attrs["secure"] and attrs["httponly"]
        assert attrs["path"] == "/"
        assert attrs["domain"] == ""
        assert attrs["samesite"] == "lax"
        assert attrs["max-age"] == "600"

    @pytest.mark.parametrize(
        ("header", "expected"),
        [("/lab/tree/a.ipynb?x=1&y=2", "/lab/tree/a.ipynb?x=1&y=2"), ("//evil", "/")],
        ids=["kept", "sanitised"],
    )
    async def test_next_from_nginx_header(
        self,
        gate,
        identity: respx.MockRouter,
        private_key: RSAPrivateKey,
        header: str,
        expected: str,
    ):
        identity.post("/api/v1/sso/token").respond(
            200, json=session_body(app_session_token(private_key))
        )
        gate.cookies.clear()
        start = await gate.get("/_gate/login", headers={"X-Original-URI": header})
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]

        response = await _get(
            gate,
            f"/_gate/callback?code=c&state={state}",
            {STATE: _attrs(start, STATE)["value"]},
        )
        assert response.headers["location"] == expected

    async def test_query_next_wins_over_header(self, gate):
        gate.cookies.clear()
        start = await gate.get(
            "/_gate/login?next=/from-query", headers={"X-Original-URI": "/from-header"}
        )
        handoff = decode_handoff(_attrs(start, STATE)["value"])
        assert handoff is not None and handoff.next_path == "/from-query"

    async def test_each_login_gets_a_new_state(self, gate):
        first, _ = await _start(gate)
        second, _ = await _start(gate)
        assert first != second


class TestCallback:
    async def test_happy_path_sets_session_and_returns_to_next(
        self, gate, identity: respx.MockRouter, private_key: RSAPrivateKey
    ):
        token = app_session_token(private_key)
        exchange = identity.post("/api/v1/sso/token").respond(
            200, json=session_body(token)
        )
        state, raw = await _start(gate, "/lab/tree/x.ipynb")

        response = await _get(
            gate, f"/_gate/callback?code=c0de&state={state}", {STATE: raw}
        )

        assert response.status_code == 302
        assert response.headers["location"] == "/lab/tree/x.ipynb"
        sent = exchange.calls.last.request
        assert sent.headers["authorization"] == "Bearer svc-1"
        assert sent.content == b'{"code":"c0de"}'
        session = _attrs(response, SESSION)
        assert session["value"] == token
        assert session["secure"] and session["httponly"]
        assert session["domain"] == "" and session["path"] == "/"
        assert session["samesite"] == "lax"
        assert int(session["max-age"]) > 6 * 24 * 3600
        assert _attrs(response, STATE)["max-age"] == "0"  # state cookie cleared

    async def test_unsafe_next_lands_on_root(
        self, gate, identity: respx.MockRouter, private_key: RSAPrivateKey
    ):
        identity.post("/api/v1/sso/token").respond(
            200, json=session_body(app_session_token(private_key))
        )
        state, raw = await _start(gate, "//evil.example")

        response = await _get(
            gate, f"/_gate/callback?code=c&state={state}", {STATE: raw}
        )
        assert response.headers["location"] == "/"

    async def test_mismatched_state_is_rejected_without_calling_identity(
        self, gate, identity: respx.MockRouter
    ):
        exchange = identity.post("/api/v1/sso/token").respond(500)
        _, raw = await _start(gate)

        response = await _get(gate, "/_gate/callback?code=c&state=forged", {STATE: raw})

        assert response.status_code == 400
        assert not exchange.called
        assert SESSION not in _cookies(response)

    async def test_missing_state_cookie_is_rejected(
        self, gate, identity: respx.MockRouter
    ):
        exchange = identity.post("/api/v1/sso/token").respond(500)
        state, _ = await _start(gate)

        response = await _get(gate, f"/_gate/callback?code=c&state={state}")

        assert response.status_code == 400
        assert not exchange.called

    async def test_missing_code_is_rejected(self, gate):
        state, raw = await _start(gate)
        response = await _get(gate, f"/_gate/callback?state={state}", {STATE: raw})
        assert response.status_code == 400

    async def test_used_or_expired_code_offers_a_new_sign_in(
        self, gate, identity: respx.MockRouter
    ):
        identity.post("/api/v1/sso/token").respond(401)
        state, raw = await _start(gate, "/lab")

        response = await _get(
            gate, f"/_gate/callback?code=old&state={state}", {STATE: raw}
        )

        assert response.status_code == 401
        assert "/_gate/login?next=%2Flab" in response.text
        assert SESSION not in _cookies(response)

    async def test_denied_account_sees_the_denial(
        self, gate, identity: respx.MockRouter
    ):
        identity.post("/api/v1/sso/token").respond(403)
        state, raw = await _start(gate)

        response = await _get(
            gate, f"/_gate/callback?code=c&state={state}", {STATE: raw}
        )

        assert response.status_code == 403
        assert "can&#x27;t open this application" in response.text
        assert SESSION not in _cookies(response)

    @pytest.mark.parametrize(
        "answer",
        [httpx.Response(500), httpx.ConnectError("down")],
        ids=["5xx", "unreachable"],
    )
    async def test_identity_trouble_is_a_503(
        self, gate, identity: respx.MockRouter, answer
    ):
        route = identity.post("/api/v1/sso/token")
        if isinstance(answer, Exception):
            route.mock(side_effect=answer)
        else:
            route.mock(return_value=answer)
        state, raw = await _start(gate)

        response = await _get(
            gate, f"/_gate/callback?code=c&state={state}", {STATE: raw}
        )

        assert response.status_code == 503
        assert SESSION not in _cookies(response)


class TestVerify:
    async def test_no_cookie_is_401(self, gate):
        assert (await _get(gate, "/_gate/verify")).status_code == 401

    async def test_fresh_session_is_allowed_without_calling_identity(
        self, gate, identity: respx.MockRouter, private_key: RSAPrivateKey
    ):
        refresh = identity.post("/api/v1/sso/refresh").respond(500)
        response = await _get(
            gate, "/_gate/verify", {SESSION: app_session_token(private_key)}
        )

        assert response.status_code == 204
        assert not refresh.called
        assert "set-cookie" not in response.headers

    @pytest.mark.parametrize(
        "make_token",
        [
            lambda key: app_session_token(key, audience="other_app"),
            lambda key: app_session_token(key, token_type="access"),
            lambda key: app_session_token(key, expires_in=timedelta(seconds=-5)),
            lambda key: app_session_token(key)[:-6] + "AAAAAA",
            lambda key: "not-a-jwt",
        ],
        ids=["other-audience", "user-access-type", "expired", "tampered", "garbage"],
    )
    async def test_invalid_session_is_401_and_cleared(
        self, gate, private_key: RSAPrivateKey, make_token
    ):
        response = await _get(gate, "/_gate/verify", {SESSION: make_token(private_key)})

        assert response.status_code == 401
        assert _attrs(response, SESSION)["max-age"] == "0"

    async def test_old_session_is_renewed_and_rotated(
        self, gate, identity: respx.MockRouter, private_key: RSAPrivateKey
    ):
        old = app_session_token(private_key, issued_ago=700)
        new = app_session_token(private_key)
        refresh = identity.post("/api/v1/sso/refresh").respond(
            200, json=session_body(new)
        )

        response = await _get(gate, "/_gate/verify", {SESSION: old})

        assert response.status_code == 204
        assert refresh.calls.last.request.headers["authorization"] == "Bearer svc-1"
        assert _attrs(response, SESSION)["value"] == new

    @pytest.mark.parametrize(
        ("identity_status", "gate_status", "cleared"),
        [(401, 401, True), (403, 403, True), (500, 503, False)],
        ids=["revoked", "role-lowered", "identity-down"],
    )
    async def test_renewal_outcomes(
        self,
        gate,
        identity: respx.MockRouter,
        private_key: RSAPrivateKey,
        identity_status: int,
        gate_status: int,
        cleared: bool,
    ):
        identity.post("/api/v1/sso/refresh").respond(identity_status)
        old = app_session_token(private_key, issued_ago=700)

        response = await _get(gate, "/_gate/verify", {SESSION: old})

        assert response.status_code == gate_status
        assert (SESSION in _cookies(response)) is cleared

    async def test_jwks_unreachable_fails_closed(self, private_key: RSAPrivateKey):
        with respx.mock(base_url="https://identity.test") as router:
            router.get("/.well-known/jwks.json").mock(
                side_effect=httpx.ConnectError("down")
            )
            async with httpx.AsyncClient() as outbound:
                app = create_app(settings(), http_client=outbound)
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url=GATE
                ) as client:
                    response = await _get(
                        client,
                        "/_gate/verify",
                        {SESSION: app_session_token(private_key)},
                    )
        assert response.status_code == 503

    async def test_a_session_for_this_gate_is_not_a_user_bearer(
        self, private_key: RSAPrivateKey
    ):
        """The cookie value carries `aud`, so ordinary verifiers refuse it."""
        token = app_session_token(private_key)
        with pytest.raises(jwt.InvalidAudienceError):
            jwt.decode(token, private_key.public_key(), algorithms=["RS256"])


class TestLogout:
    async def test_clears_session_and_returns_to_goblin_guide(self, gate):
        response = await _get(gate, "/_gate/logout", {SESSION: "x"})

        assert response.status_code == 302
        assert response.headers["location"] == GOBLIN
        assert _attrs(response, SESSION)["max-age"] == "0"


class TestInsecureMode:
    async def test_plain_cookie_names_without_secure(self, identity: respx.MockRouter):
        async with httpx.AsyncClient() as outbound:
            app = create_app(settings(cookie_secure=False), http_client=outbound)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://localhost:8080"
            ) as client:
                response = await _get(client, "/_gate/login")

        header = response.headers["set-cookie"]
        assert header.startswith("gate_state=")
        assert "secure" not in header.lower()


async def test_lifespan_closes_only_the_client_it_created():
    owned = create_app(settings())
    async with owned.router.lifespan_context(owned):
        client = owned.state.gate.gateway._http
    assert client.is_closed

    async with httpx.AsyncClient() as outbound:
        lent = create_app(settings(), http_client=outbound)
        async with lent.router.lifespan_context(lent):
            pass
        assert not outbound.is_closed
