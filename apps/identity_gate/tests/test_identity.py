"""Unit tests for the identity gateway: service-token caching, the single
retry on a stale service token, and how identity's answers are mapped."""

import httpx
import pytest
import respx

from app.identity import (
    AccessDenied,
    GrantRejected,
    IdentityGateway,
    IdentityUnavailable,
)
from tests.conftest import IDENTITY

SESSION = {
    "session_token": "sess",
    "token_type": "app_session",
    "expires_at": "2026-12-12T12:00:00+00:00",
}


@pytest.fixture()
async def http():
    async with httpx.AsyncClient() as client:
        yield client


def _gateway(http: httpx.AsyncClient) -> IdentityGateway:
    return IdentityGateway(
        base_url=IDENTITY, client_id="sa_gate", client_secret="secret", http=http
    )


def _service_token(router: respx.MockRouter, *tokens: str, expires_in: int = 900):
    return router.post("/api/v1/service-token").mock(
        side_effect=[
            httpx.Response(200, json={"access_token": t, "expires_in": expires_in})
            for t in tokens
        ]
    )


@respx.mock(base_url=IDENTITY)
async def test_service_token_is_cached(respx_mock: respx.MockRouter, http):
    service = _service_token(respx_mock, "svc-1")
    respx_mock.post("/api/v1/sso/refresh").respond(200, json=SESSION)
    gateway = _gateway(http)

    await gateway.renew("a")
    await gateway.renew("b")

    assert service.call_count == 1
    sent = service.calls.last.request
    assert sent.content == b'{"client_id":"sa_gate","client_secret":"secret"}'


@respx.mock(base_url=IDENTITY)
async def test_service_token_near_expiry_is_refetched(
    respx_mock: respx.MockRouter, http
):
    service = _service_token(respx_mock, "svc-1", "svc-2", expires_in=30)
    respx_mock.post("/api/v1/sso/refresh").respond(200, json=SESSION)
    gateway = _gateway(http)

    await gateway.renew("a")
    await gateway.renew("b")

    assert service.call_count == 2


@respx.mock(base_url=IDENTITY)
async def test_stale_service_token_is_replaced_once(respx_mock: respx.MockRouter, http):
    _service_token(respx_mock, "stale", "fresh")
    exchange = respx_mock.post("/api/v1/sso/token").mock(
        side_effect=[httpx.Response(401), httpx.Response(200, json=SESSION)]
    )

    session = await _gateway(http).exchange("code")

    assert session.token == "sess"
    assert [c.request.headers["authorization"] for c in exchange.calls] == [
        "Bearer stale",
        "Bearer fresh",
    ]


@respx.mock(base_url=IDENTITY)
async def test_persistent_401_is_a_rejected_grant(respx_mock: respx.MockRouter, http):
    _service_token(respx_mock, "svc-1", "svc-2")
    exchange = respx_mock.post("/api/v1/sso/token").respond(401)

    with pytest.raises(GrantRejected):
        await _gateway(http).exchange("code")
    assert exchange.call_count == 2


@respx.mock(base_url=IDENTITY)
async def test_403_is_access_denied(respx_mock: respx.MockRouter, http):
    _service_token(respx_mock, "svc-1")
    respx_mock.post("/api/v1/sso/refresh").respond(403)

    with pytest.raises(AccessDenied):
        await _gateway(http).renew("t")


@pytest.mark.parametrize(
    "service_answer",
    [
        httpx.Response(401),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"unexpected": True}),
    ],
    ids=["refused", "not-json", "wrong-shape"],
)
@respx.mock(base_url=IDENTITY)
async def test_bad_service_token_answer_is_unavailable(
    respx_mock: respx.MockRouter, http, service_answer
):
    respx_mock.post("/api/v1/service-token").mock(return_value=service_answer)

    with pytest.raises(IdentityUnavailable):
        await _gateway(http).exchange("code")


@respx.mock(base_url=IDENTITY)
async def test_unreachable_service_token_is_unavailable(
    respx_mock: respx.MockRouter, http
):
    respx_mock.post("/api/v1/service-token").mock(
        side_effect=httpx.ConnectError("down")
    )

    with pytest.raises(IdentityUnavailable):
        await _gateway(http).exchange("code")


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(502),
        httpx.Response(200, json={"nope": 1}),
        httpx.Response(200, text="x"),
    ],
    ids=["5xx", "wrong-shape", "not-json"],
)
@respx.mock(base_url=IDENTITY)
async def test_unexpected_sso_answer_is_unavailable(
    respx_mock: respx.MockRouter, http, answer
):
    _service_token(respx_mock, "svc-1")
    respx_mock.post("/api/v1/sso/token").mock(return_value=answer)

    with pytest.raises(IdentityUnavailable):
        await _gateway(http).exchange("code")


@respx.mock(base_url=IDENTITY)
async def test_unreachable_sso_route_is_unavailable(respx_mock: respx.MockRouter, http):
    _service_token(respx_mock, "svc-1")
    respx_mock.post("/api/v1/sso/token").mock(side_effect=httpx.ReadTimeout("slow"))

    with pytest.raises(IdentityUnavailable):
        await _gateway(http).exchange("code")
