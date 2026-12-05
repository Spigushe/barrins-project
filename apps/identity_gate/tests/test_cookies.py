"""Unit tests for `next` sanitisation and the state cookie (open-redirect /
login-CSRF guards, acceptance plan D-9 and A-3.3/A-3.4)."""

import pytest

from app.cookies import (
    PendingHandoff,
    cookie_names,
    decode_handoff,
    encode_handoff,
    new_handoff,
    safe_next,
)


class TestSafeNext:
    @pytest.mark.parametrize(
        "candidate",
        ["/", "/lab", "/lab/tree/notebooks/x.ipynb?reset=1", "/lab#top"],
    )
    def test_keeps_same_origin_paths(self, candidate: str):
        assert safe_next(candidate) == candidate

    @pytest.mark.parametrize(
        "candidate",
        [
            None,
            "",
            "lab",
            "https://evil.example/",
            "//evil.example",
            "/\\evil.example",
            "/lab\r\nSet-Cookie: x=y",
            "/lab\x00",
            "/_gate",
            "/_gate/login",
            "/_gate/callback?code=x",
            "/" + "a" * 2048,
        ],
    )
    def test_falls_back_to_root(self, candidate: str | None):
        assert safe_next(candidate) == "/"


class TestHandoff:
    def test_round_trip(self):
        handoff = new_handoff("/lab/tree/x.ipynb")
        decoded = decode_handoff(encode_handoff(handoff))
        assert decoded == handoff

    def test_state_is_random_and_long(self):
        states = {new_handoff("/").state for _ in range(20)}
        assert len(states) == 20
        assert all(len(state) >= 43 for state in states)

    def test_unsafe_next_is_neutralised_on_creation(self):
        assert new_handoff("//evil.example").next_path == "/"

    def test_tampered_next_is_neutralised_on_decode(self):
        forged = encode_handoff(PendingHandoff(state="s", next_path="//evil.example"))
        decoded = decode_handoff(forged)
        assert decoded is not None
        assert decoded.next_path == "/"

    @pytest.mark.parametrize("raw", [None, "", "nodot", ".bm9zdGF0ZQ==", "s.!!!"])
    def test_malformed_cookie_is_none(self, raw: str | None):
        assert decode_handoff(raw) is None

    def test_matches_is_exact(self):
        handoff = PendingHandoff(state="abc", next_path="/")
        assert handoff.matches("abc")
        assert not handoff.matches("abd")
        assert not handoff.matches("")


def test_cookie_names_use_host_prefix_only_when_secure():
    assert cookie_names(secure=True).session == "__Host-gate_session"
    assert cookie_names(secure=True).state == "__Host-gate_state"
    assert cookie_names(secure=False).session == "gate_session"
