# R4. Deploy from tag (production)

[← Back to project index](../index.md)

| | | Comment |
| --- | --- | --- |
| **Target** | Production VPS (`146.59.146.57`) | / |
| **Initial date** | 2026-12-21 | / |
| **Status** | ✅ Done 2026-12-21 — superseded by the `v2.1.0` tag deploy | See "How it actually shipped" |
| **Source** | Mirrors v1.0.0's B6 | / |
| **Dependency** | R3, D1/D2 (new services need their playbooks and monitoring *before* first deploy, same gating principle ADR-4 used for `postgres_backup`) | / |

---

## Context

v1.0.0's B6 depended on B1 (`postgres_backup`) for exactly this reason:
don't apply a first production migration/deploy without the operational
safety net already in place. The same principle applies here for Tolaria
News' first production deploy — it needs its playbook (T8) and monitoring
(D2) before that happens.

**Barrin's Scripture is a different case as of ADR-12** (2026-08-10,
`docs/content/ops/architecture/decisions.md`): its scrape+sweep scheduling
runs on GitHub Actions (`.github/workflows/scripture-scrape.yml`), not the
VPS — mtgo.com blocks the VPS's static outbound IP. There is no VPS
playbook-gated "first deploy" for it to wait on; `ops/my-server/roles/
scripture_scraper/` stays dormant, kept only as a rollback path. R4's
"Deploy/enable Barrin's Scripture" task below is satisfied by confirming
the GitHub Actions workflow's repository secrets are set for production
(`SCRIPTURE_INGEST_TOKEN`, `ARCHIVE_PUSH_TOKEN`), not by running any
playbook.

## How it actually shipped

Production never ran the `v2.0.0` tag as such. Between September and
December 2026 the applications were deployed to production one by one,
from `staging` commits rather than from a release tag: on 2026-12-21,
before this step, `barrins_api` ran `523a9b9` (`v2.0.0` + 89 commits,
two migrations ahead of the tag) and `barrins_identity` ran `v2.0.0`.

The production outage of 2026-12-20
(`docs/content/ops/incidents/2026-12-20-api-oom-staples.md`) forced a
release. A hotfix from the `v2.0.0` tag would have taken `barrins_api`
below the schema already applied in production. The decision was
therefore to promote all of `staging` to `main` (#193) and cut `v2.1.0`
there, then deploy every application from that tag. So R4 is done with
`v2.1.0` (a superset of `v2.0.0`), not with `v2.0.0` itself; the Done
statement below is read with that tag.

Deployed on 2026-12-21, after a fresh `postgres_backup` run, each by its
own playbook pinned to the tag (§26.1):

| Application | Playbook | Ref |
| --- | --- | --- |
| `barrins_identity` | `barrins_identity.yml -e fastapi_backend_release_tag=v2.1.0` | `v2.1.0` (SSO migration `b8c9d0e1f2a3` applied) |
| `barrins_api` | `barrins_api.yml -e fastapi_backend_release_tag=v2.1.0` | `v2.1.0` (no new migration) |
| Goblin Guide | `goblin_guide.yml -e react_frontend_release_tag=v2.1.0` | `v2.1.0` |
| Tamiyo Scroll | `tamiyo_scroll.yml -e react_frontend_release_tag=v2.1.0` | `v2.1.0` |
| Tolaria News | `tolaria_news.yml -e react_frontend_release_tag=v2.1.0` | `v2.1.0` |
| Docs site | `docs.yml -e docs_site_release_tag=v2.1.0` | `v2.1.0` |
| Karn Tablets | `karn_tablets.yml -e deploy_env=production` | `main` (= `v2.1.0`; this playbook deploys a branch, not a tag) |

Not deployed to production by this step: Karn Jupyter (still in its
staging mode; its production switch is T9's acceptance run 2) and
Barrin's Scripture (GitHub Actions, see Context).

## Done statement

- Every in-scope new service is deployed from the `v2.0.0` tag to
  production, each via its own playbook (Constitution §26.1), each with
  monitoring live before or immediately after first deploy.
- `barrins_api`/`tamiyo_scroll` are redeployed from the same tag
  (standard release cadence, not a new gate).

## Tasks

- [X] Deploy `barrins_api` from the tag (as in every prior release) —
      `v2.1.0`, 2026-12-21.
- [X] Deploy `tamiyo_scroll` from the tag — `v2.1.0`, 2026-12-21.
- [X] Deploy Tolaria News frontend via `tolaria_news.yml` — `v2.1.0`,
      2026-12-21. Its first production deploy had already happened
      earlier, from a `staging` commit (see "How it actually shipped").
- [X] Confirm Barrin's Scripture's GitHub Actions repository secrets
      (`SCRIPTURE_INGEST_TOKEN`, `ARCHIVE_PUSH_TOKEN`) are set for
      production — no playbook to run, see Context (ADR-12). Confirmed
      by the scheduled workflow feeding production; `ARCHIVE_PUSH_TOKEN`
      was rotated after its 2026-11-19 expiry
      (`docs/content/service/barrins_scripture/incidents/2026-11-19-archive-push-token-expiry.md`).
- [X] Immediately backport this item's "done" confirmation to `staging`
      once written on `main` (§3.1) — not needed: this confirmation is
      written on `staging` and reaches `main` with the next promotion.

## UAT (manual)

- [X] Exercise a real user flow through each deployed frontend (Tamiyo
      Scroll, Tolaria News, Goblin Guide), 2026-12-21.
- [X] Confirm HetrixTools (or successor) shows every expected tracker
      reporting `up`, 2026-12-21.
- [X] Post-deploy checks, 2026-12-21:
  - `api` and `identity` on `v2.1.0`;
  - `MemoryMax=` 3G on `api` and `api-staging`, 1G on `identity` and
    `identity-staging`;
  - `/openapi.json` answers `404` on both production APIs;
  - an unfiltered `GET /bff/tolaria-news/decks/staples` answers `200`
    in 4.2 s;
  - `/health` answers `{"status":"ok"}`.

## Non-regression tests

- N/A (deployment step) — covered by each item's own non-regression
  tests, already run before this point.
