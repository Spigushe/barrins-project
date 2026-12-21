"""Settings validation — misconfiguration must fail at startup, not later."""

import pytest
from pydantic import ValidationError

from tests.conftest import settings


def test_urls_are_normalised():
    s = settings(identity_service_url=" https://identity.test/ ")
    assert s.identity_service_url == "https://identity.test"


@pytest.mark.parametrize(
    "override",
    [
        {"identity_service_url": "identity.test"},
        {"goblin_guide_url": "javascript:alert(1)"},
        {"application_key": "Karn-Jupyter"},
        {"application_key": ""},
        {"recheck_seconds": 5},
        {"service_client_secret": ""},
    ],
)
def test_invalid_settings_are_refused(override):
    with pytest.raises(ValidationError):
        settings(**override)


def test_secret_is_not_printed():
    assert "gate-secret" not in repr(settings())
