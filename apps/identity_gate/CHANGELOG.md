# Changelog

Format: Keep a Changelog + Semantic Versioning — see the Changelog
section of the docs site for details.

## [2.1.0] - 2026-12-21

### Added

- Initial service (T9, ADR-21): a generic gate putting the Goblin Guide
  SSO handoff in front of an application proxied by nginx
  (`auth_request`). Routes `/_gate/verify`, `/_gate/login`,
  `/_gate/callback`, `/_gate/logout`, `/_gate/health`. Verifies app session
  tokens locally with `identity_client` (`aud` = `APPLICATION_KEY`),
  renews them through identity every `RECHECK_SECONDS` so revocation and
  role changes apply, fails closed when identity is unreachable.
  `__Host-` prefixed cookies, `state` checked against login CSRF, `next`
  limited to same-origin paths. First consumer: `karn_jupyter`.
