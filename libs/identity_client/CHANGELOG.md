# Changelog

Format: Keep a Changelog + Semantic Versioning — see the Changelog
section of the docs site for details.

## [2.1.0] - 2026-12-21

### Added

- Optional `expected_audience` on `verify_token` and
  `make_verify_dependency` (ADR-21): verifies the `aud` of app session
  tokens issued by identity's SSO handoff. `VerifiedPrincipal` gains
  `audience` and `issued_at` (both `None` by default). Default behaviour
  is unchanged; a token carrying `aud` is still rejected when no audience
  is expected.

## [2.0.0] "Morningtide" - 2026-09-06

### Added

- Initial package (T10): `JWKSCache` (fetch + monotonic-TTL cache +
  refresh-on-unknown-`kid`), the framework-free `verify_token` returning
  a `VerifiedPrincipal`, and `make_verify_dependency` for FastAPI
  consumers. Verifies the RS256 user/service token format issued by
  `apps/barrins_identity` (integration.md §2–§3). Not yet wired into any
  consumer — `apps/barrins_api` adopts it at the cutover
  (platform.md §10).
