"""Gate configuration, read from the environment (constitution §24).

One gate instance serves one application (`APPLICATION_KEY`). Who may open
that application is **not** configured here: identity decides it from the
application's `applications` row and only ever issues tokens accordingly
(ADR-21). The gate verifies signature, type and audience, nothing more.
"""

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _http_base_url(value: str) -> str:
    value = value.strip().rstrip("/")
    if not value.startswith(("https://", "http://")):
        raise ValueError("must be an http(s) URL")
    return value


class GateSettings(BaseSettings):
    """Environment-driven settings; see `.env.example`."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    application_key: str = Field(
        pattern=r"^[a-z0-9_]{1,64}$",
        description="Key of the protected application in identity's directory.",
    )
    identity_service_url: str = Field(
        description="Base URL of Barrin's Identity (JWKS + /api/v1/sso/*)."
    )
    goblin_guide_url: str = Field(
        description="Base URL of Goblin Guide, which hosts the /sso route."
    )
    service_client_id: str = Field(
        min_length=1,
        description="Service account holding identity:sso:exchange:<key>.",
    )
    service_client_secret: SecretStr = Field(min_length=1)
    recheck_seconds: int = Field(
        default=600,
        ge=30,
        le=3600,
        description="Age after which a session is renewed (and re-checked) "
        "through identity; bounds how long a revocation takes to apply.",
    )
    jwks_cache_ttl_seconds: int = Field(default=3600, ge=60)
    http_timeout_seconds: float = Field(default=5.0, gt=0, le=30)
    cookie_secure: bool = Field(
        default=True,
        description="Secure cookies with the __Host- prefix. Only ever false "
        "for local development over plain http.",
    )

    @field_validator("identity_service_url", "goblin_guide_url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        return _http_base_url(value)
