# Infrastructure Decision Records

Technical decisions for `ops/my-server/`, recorded in the format
Constitution §16.3 requires: Context, Alternatives, Trade-offs, Decision,
Consequences. Both decisions below were escalated to the user rather than
chosen silently, per §16.2 ("Never guess requirements... changing
deployment architecture" is explicitly listed as requiring validation).

## ADR-1: Secrets must never be committed, even encrypted

**Context.** `ops/my-server/` deploys a backend `.env` file
(`DATABASE_URL`, `SECRET_KEY`, SMTP credentials, ...) to the server on
every run. That file has to come from somewhere the playbook can read it.
An earlier iteration of this setup committed the file to git, encrypted
with `ansible-vault`, on the reasoning that ciphertext-at-rest is a
widely-accepted practice and the vault password (the actual secret) never
left the operator's machine.

**Alternatives considered.**

1. Commit the `.env`, `ansible-vault`-encrypted, to the repository.
2. Never commit the `.env` at all — local-only, git-ignored file per
   operator, per environment.
3. Store secrets in a dedicated external secrets manager (e.g. HashiCorp
   Vault, a cloud provider's secret store) and have the playbook fetch
   them at deploy time.

**Trade-offs.**

- Option 1 is convenient (one `git clone` gets everything, secrets travel
  with the repo, easy to review "what changed") but is, under a strict
  reading of Constitution §34 ("Secrets must never be stored... inside
  repositories"), still storing the secret inside the repository — the
  encryption changes the risk profile (a leaked repo doesn't immediately
  leak secrets) but doesn't change the fact of storage. It also means the
  secret's exposure window is git's entire history: rotating a value
  doesn't remove the old one from history, and the vault password becomes
  a single point of failure whose compromise retroactively exposes every
  vaulted secret ever committed.
- Option 3 is the most robust against exactly this failure mode
  (secrets never touch any repository, ever, and rotation/revocation is
  centralized) but is real infrastructure this project doesn't have and a
  single-VPS, single-operator setup doesn't currently justify standing up.
- Option 2 has no git-history exposure at all (nothing to leak from a repo
  breach) and is a small operational cost: each operator maintains their
  own local copy, and a fresh checkout deploys with no `.env` until
  someone creates one (the playbook detects this and skips the step with
  a clear message rather than failing the whole run — see
  `roles/fastapi_backend/README.md`'s "if available" behavior).

**Decision.** Option 2. `secrets/**/*.env` is git-ignored
(`ops/my-server/.gitignore`); only `*.env.example` templates are tracked.
`scripts/check_no_secrets_committed.sh` guards against ever staging one by
mistake. `ansible-vault` remains available (optional, not required) for
operators who want at-rest encryption on their own disk, but that's a
local choice, orthogonal to whether the file is ever committed — it never
is.

**Consequences.**

- No secret has ever been committed to this repository, and none can be
  without the guard script catching it first (assuming it's run — it's
  not currently wired as an enforced hook, see the open item in
  [`../security/secrets.md`](../security/secrets.md)).
- A fresh checkout, a new operator, or a CI runner has zero backend
  secrets by default. Deploys from such a machine silently skip the
  `.env` step (server keeps whatever `.env` it already had) rather than
  fail — intentional (§34 spirit: don't punish "no secret available",
  since that's the safe default), but means "the deploy succeeded" is not
  proof "the `.env` is current."
- Operators must share real values with each other out of band (a
  password manager, not git, not chat) and keep their local copies in
  sync by hand. This does not scale past a small team; if the team grows,
  revisit option 3.

## ADR-2: Production deploys only from GitHub release tags

**Context.** Constitution §§25, 27.1 and 31.1 require production
deployments to originate from released versions, never from untagged
commits or development branches. The Ansible roles that clone application
repositories (`fastapi_backend`, `react_frontend`) originally always
deployed a branch (`main` in production, `develop` in staging) via `git`
module's `version:` parameter.

**Alternatives considered.**

1. Keep deploying `main`/`develop` branches directly (status quo, not
   compliant with §§25/27/31).
2. Require a human to always pass an explicit release tag
   (`-e fastapi_backend_release_tag=vX.Y.Z`) on every production deploy.
3. Auto-resolve the latest GitHub release tag by default, still allow
   pinning an explicit tag for rollback or a deliberate re-deploy of an
   older version.

**Trade-offs.**

- Option 1 is simplest but doesn't satisfy the Constitution and removes
  the safety property the release policy exists for: a bad commit merged
  to `main` would deploy to production on the very next run, with no
  human decision point.
- Option 2 maximizes intentionality (every production deploy names an
  exact version) but adds friction to the common case ("deploy whatever
  was just released") and is easy to get wrong under time pressure (typo
  a tag, or forget to update it and silently redeploy an old one).
- Option 3 keeps the common case ("ship the latest release") as simple as
  running the playbook with no extra flags, while still making rollback
  and deliberate version-pinning a first-class, explicit action rather
  than an afterthought. Staging is deliberately excluded from this
  requirement — it exists specifically to preview code before it's
  released, so it keeps deploying a branch.

**Decision.** Option 3.
`fastapi_backend_use_release_tag`/`react_frontend_use_release_tag`
default to `false`; every playbook here sets them to
`deploy_env == 'production'`. When `true`, the role resolves
`fastapi_backend_release_tag`/`react_frontend_release_tag` if set,
else calls `GET /repos/{repo}/releases/latest` on the GitHub API and
deploys that tag. If the repo has no release yet, the role fails with a
message telling the operator to cut one — it never silently falls back to
a branch in production.

**Consequences.**

- `barrins_api`, `tamiyo_scroll`, and `tolaria_news` must each have at
  least one GitHub Release before their first production deploy under
  this scheme. None of these repos currently has an automated release/tag
  cutting process — that's a real gap this decision creates, tracked as
  an open item (someone still has to manually create a GitHub Release,
  today via the GitHub UI/API, before every production deploy).
- Rollback becomes a one-line command
  (`-e fastapi_backend_release_tag=<previous tag>`) instead of a manual
  git checkout on the server — see
  [`../deployment/rollback.md`](../deployment/rollback.md).
- The GitHub API call needs network egress from the control machine and a
  token with read access to Releases (the same `repo`-scoped PAT already
  used for cloning covers this).
- Database migrations are still never automated (a separate, pre-existing
  gap — see Constitution §31.3 and `ops/my-server/README.md`'s "Multiple
  frontends sharing one backend" section) — rolling back the *code* to an
  older release tag does not roll back the *database*. This is spelled
  out explicitly in the rollback runbook so it's never assumed away.

## ADR-3: Production email uses a transactional provider, not self-hosted

**Context.** `barrins_api` already implements signup email verification
(see [Signup & Email Verification][signup-email-verification]): a
`EmailSender` abstraction with a stdlib-`smtplib`-based
`SMTPEmailSender` for prod/staging. Production currently has no relay
configured (`SMTP_*` blank in
`ops/my-server/secrets/barrins_api/production.env`); the only relay used
so far is a temporary personal Gmail account
(`barrins-identity@gmail.com`), adopted under time pressure before
Tamiyo Scroll's launch. The domain `barrins-codex.org` is available to
send from a proper address (e.g. `identity@barrins-codex.org`), which
raised the question of whether to run a full mail server on the VPS
instead.

**Alternatives considered.**

1. Self-host a full mail server (Postfix, optionally Dovecot) on the VPS,
   managing `identity@barrins-codex.org` entirely in-house.
2. Keep the personal Gmail relay as the long-term production setup.
3. Use a dedicated transactional email provider (e.g. Brevo, Mailgun,
   SES, Postmark) as the SMTP relay, with `identity@barrins-codex.org`
   verified as the sending domain.

**Trade-offs.**

- Option 1 gives full control and no per-provider volume caps, but has
  real hidden costs for a one-VPS setup: outbound port 25 is blocked by
  default on most VPS providers and must be requested unblocked; a fresh
  VPS IP has no sending reputation, so mail lands in spam even with
  correct SPF/DKIM/DMARC/PTR until the IP "warms up" over weeks; and it
  requires indefinite maintenance (spam filtering, security patching,
  monitoring) for a purely outbound, low-volume use case (signup codes,
  future password resets). This cost is only justified if a real inbox
  (receiving mail at `identity@barrins-codex.org`) is ever required — not
  the case today.
- Option 2 (current temporary state, see signup_email_verification.md's
  "Gmail specifics" and "Temporary workaround" sections) requires an app
  password, ties the `From` header to the authenticated Gmail account,
  and caps at ~500 emails/day. Acceptable as a stop-gap, not as the
  long-term production identity: no `identity@barrins-codex.org` address,
  and it depends on a personal account rather than the project's own
  domain.
- Option 3 keeps `identity@barrins-codex.org` as the visible sender,
  delegates deliverability and IP reputation to the provider, costs €0 at
  signup/reset volumes (free tiers: Brevo 300/day, SES ≈$0.10/1000
  emails), and needs **no backend code change** — `SMTPEmailSender`
  already speaks generic SMTP, so switching relay is purely a
  configuration change (`SMTP_HOST`/`SMTP_USERNAME`/`SMTP_PASSWORD`/
  `SMTP_FROM_ADDRESS` in the production secrets file). It does require
  provisioning DNS records (SPF, DKIM, optionally DMARC) for
  `barrins-codex.org` with the chosen provider.

**Decision.** Option 3. Production email sending for
`identity@barrins-codex.org` goes through a transactional provider's SMTP
relay, never a self-hosted MTA, as long as the need stays one-directional
(sending only). Provider selection (Brevo vs Mailgun vs SES vs Postmark)
is not yet settled.

**Consequences.**

- No new dependency or code change: `get_email_sender()`
  (`app/services/email/__init__.py`) already selects `SMTPEmailSender`
  whenever `smtp_host` is set, regardless of which relay sits behind it.
- Before go-live: verify `barrins-codex.org` with the chosen provider
  (DNS records for SPF/DKIM/DMARC), fill `SMTP_*` in
  `ops/my-server/secrets/barrins_api/production.env` (currently blank),
  and flip `REQUIRE_EMAIL_VERIFICATION` back to `true` once confirmed
  working end-to-end.
- Self-hosting a full mail server is not ruled out permanently — it
  becomes worth revisiting only if `identity@barrins-codex.org` needs to
  *receive* mail as a real inbox, not just send it.

**Update (2026-08-29):** provider settled — **Brevo**. Identity email
ownership moves to `barrins_identity` (ADR-16): production runs with
`REQUIRE_EMAIL_VERIFICATION=true`, `SMTP_FROM_ADDRESS=identity@barrins-codex.org`
via Brevo's SMTP relay, `barrins-codex.org` authenticated (SPF/DKIM/DMARC)
in the OVH DNS zone. The full step-by-step — Brevo domain auth, the OVH
records, an OVH redirection for receiving, the SMTP key, and the staging
end-to-end check — is in
[Identity Deployment](../deployment/identity.md#email-verification-mandatory-production-setup-brevo).
"No self-hosted MTA / no mailbox to maintain" is unchanged — the OVH
entry is a redirection, not an inbox.

[signup-email-verification]: ../../back/barrins_api/signup_email_verification.md

## ADR-4: First production release — backup gating, monitoring, Moxfield

**Context.** v1.0.0 is the first-ever production release of this monorepo:
no application code, no production database, and no production VPS
monitoring existed before it. Three cross-cutting decisions had to be made
before it could ship, each falling under Constitution §16.2's "never
guess" list (changing deployment architecture, introducing a dependency,
handling secrets): whether the documented backup gap should block the
release, how the production VPS should be monitored, and how the Moxfield
import feature's required credential should be handled.

**Alternatives considered.**

1. **Backup gating** (Constitution §36):
   1. Ship v1.0.0 first; add the `postgres_backup` role as a fast-follow.
   2. Treat the undocumented, never-tested backup/restore process as a
      release blocker — no production migration runs before it exists.
2. **Monitoring** (Constitution §31.2, §30):
   1. No monitoring for v1.0.0; add it later.
   2. Self-hosted Uptime Kuma (Docker, alongside the existing pgAdmin
      container).
   3. An external free uptime-checker service polling `/health` plus
      certificate-expiry alerting.
3. **Moxfield credential handling** (Constitution §34):
   1. Let the frontend hold the Moxfield User-Agent value and call the
      Moxfield API directly.
   2. Treat it as a backend-only secret, handled exactly like
      `SECRET_KEY`/`SMTP_PASSWORD`.

**Trade-offs.**

- Backup: option 1 ships sooner but means the first-ever production
  migration would run with zero verified recovery path — directly against
  §36's "a backup that has never been tested is not considered reliable,"
  and there is no worse time to discover a broken restore than after real
  user data already exists. Option 2 delays go-live until a role and a
  verified restore drill exist, but a first release is the cheapest point
  to require this (no production data is at risk yet if staging testing
  surfaces a problem).
- Monitoring: option 1 is fastest but leaves any production outage
  undetected until a user reports it. Option 2 stays in-repo/on-VPS but
  can't detect a full VPS outage — it's hosted on the same machine it
  watches — and adds another service to maintain. Option 3 detects
  total-VPS-down failures from an external vantage point at zero/near-zero
  cost, at the price of a third-party account and, on the chosen free
  tier, a 2-tracker cap that leaves `tamiyo_scroll` unmonitored on its own.
- Moxfield: option 1 is simpler to wire but permanently exposes a
  credential to every browser session, an outright §34 violation. Option 2
  keeps the credential server-side only and pushes the 1 req/s rate limit
  into the backend's responsibility, in exchange for the credential never
  reaching a client — confirmed in UAT via network-tab inspection during
  a real import.

**Decision.**

1. Backup: option 2. `postgres_backup` (B1) must exist, be active, and
   have a verified restore drill on staging before the first production
   deploy (B6) applies any migration — B6 depends on B1 for exactly this
   reason.
2. Monitoring: option 3, provider **HetrixTools** — chosen over
   self-hosted Uptime Kuma specifically because it can observe a total
   VPS failure from outside, and over no monitoring because §31.2/§30
   require it. Selection criteria: free tier, private status page by
   default, minimal signup PII.
3. Moxfield: option 2. `MOXFIELD_USER_AGENT` is a `SecretStr` backend
   setting (`app/config/base.py`), never included in any API response and
   never reachable from `apps/tamiyo_scroll` — the import flow is
   backend-only per §4.1.

**Consequences.**

- Backup and monitoring are both host/VPS-level concerns rather than
  per-application ones, reinforcing the "one application, one playbook"
  boundary (§26.1): `postgres_backup` is wired into
  `postgresql_pgadmin.yml`, not into `barrins_api.yml`, and a future
  application added to this VPS inherits the same timer without new
  backup wiring of its own (only a new `pg_dump` target if the schema
  convention changes).
- HetrixTools' 2-tracker free-tier cap means a `tamiyo_scroll`-only
  outage (backend healthy, static frontend down) isn't independently
  detected — accepted because both frontends share one backend, so most
  real outages are still caught. Revisit if a paid tier, or a
  frontend-specific check, becomes worth it.
- The Moxfield rate limiter (`asyncio.Lock`, module-level) is
  process-local — correct only for the current single-worker deployment.
  If `barrins_api` ever scales to multiple workers, the 1 req/s cap needs
  a shared (Redis/Postgres-backed) limiter instead — not needed today
  per §39, but tracked here so it isn't assumed away.

## ADR-5: Barrin's Scripture — repo, database access, archive storage

**Context.** v2.0.0 introduces Barrin's Scripture, the scraped-tournament
data domain the request describes as "under `apps/barrins_scripture`."
Real scraping code already exists today, but as a separate, standalone
public repository (`barrins-project/mtg_scraper`), with its own CI, its
own JSON-archive submodule (`mtg_decklist_cache`), and its own versioning
(`0.2.0`). Three related questions had to be resolved before T1–T3 could
start: where the code ends up living, whether it gets its own database
credential, and what happens to the existing JSON archive.

**Alternatives considered.**

1. **Repo location** (`v2.0.0-bump/index.md` §1.1):
   1. Merge `mtg_scraper` into the monorepo at `apps/barrins_scripture`
      (history-preserving `git subtree`/`filter-repo`), retire the
      standalone repo.
   2. Keep `mtg_scraper` as its own repository (renamed), monorepo only
      references it via a deployment playbook — no `apps/barrins_scripture`
      folder at all.
   3. Treat `apps/barrins_scripture` as a **new** implementation that
      supersedes `mtg_scraper` (a rewrite, not a migration), archiving
      `mtg_scraper` once feature parity is reached.
2. **Database access** (§1.2):
   1. Barrin's Scripture holds its own `DATABASE_URL`, writes directly to
      `bs_*` tables it also owns/migrates.
   2. Barrin's Scripture never touches Postgres — it scrapes, writes the
      JSON archive, and calls a private, backend-only ingestion route on
      `barrins_api` (`POST /internal/scripture/ingest`) that performs the
      actual insert/upsert; `barrins_api` remains the sole schema/migration
      owner.
   3. Barrin's Scripture writes to a separate database/schema it owns,
      `barrins_api` reads from it via a replica/FDW/second `DATABASE_URL`.
3. **Archive storage** (§1.3): keep archiving scrapes as JSON outside the
   database (already `mtg_scraper`'s existing, production-proven
   behavior) — the only open question was *where* that archive lives,
   given it is already gigabytes in size and every new data-heavy domain
   this release adds compounds that: inline it into the monorepo's own
   history, or keep it in its own git repository so cloning the monorepo
   stays cheap regardless of archive size.

**Trade-offs.**

- Repo location: option 1 matches the literal "under
  `apps/barrins_scripture`" framing and the `tolaria_news` precedent, but
  is real history-rewrite migration work and loses `mtg_scraper`'s
  independent release cadence. Option 2 is the least work but contradicts
  that framing and keeps a second, differently-structured CI/release
  process alongside the monorepo's own. Option 3 avoids a risky
  history-rewrite but re-derives working, already-scheduled,
  already-tested (0.2.0, several bugfix releases) scraper logic from
  scratch.
- Database access: option 1 is the simplest data path (no extra HTTP hop)
  but duplicates schema ownership across two migration tools (a real
  §26.1 "one application, one playbook" violation applied to schema) and
  ships a second Postgres credential with production write access to a
  scheduled scraper — a wider secret-exposure surface than today's single
  `barrins_api` `.env` (ADR-1's model). Option 2 keeps exactly one thing
  (`barrins_api`) owning the schema and migrations, consistent with every
  other domain (`users`, `ts_*`), at the cost of one internal-only route
  and a service-to-service credential (same shape as the existing
  Moxfield-credential precedent: narrow-scope, backend-only, never
  reaching a browser). Option 3 avoids the HTTP coupling but introduces a
  second database/schema to operate, back up, and monitor (Constitution
  §36 already flags backups as a real operational cost) for a marginal
  benefit over option 2's single extra route.
- Archive storage: inlining into the monorepo's own history means clone
  cost grows unboundedly with scrape volume, forever. A dedicated archive
  repository (submodule) keeps the monorepo cheap to clone regardless of
  archive size, at the cost of one more repository to track.

**Decision.**

1. Repo location: option 3. `apps/barrins_scripture` is a new
   implementation that supersedes `mtg_scraper` — a rewrite, not a
   history-preserving migration. `mtg_scraper` is archived (GitHub repo
   archived, README redirected) once `apps/barrins_scripture` reaches
   feature parity: MTGO + MTGTop8 scraping, the same daily/biweekly-gap
   scheduling, the same JSON-archive output.
2. Database access: option 2. `barrins_api` remains the sole schema and
   migration owner. Barrin's Scripture scrapes, archives, and calls
   `POST /internal/scripture/ingest`, authenticated by a service
   credential, never exposed to any frontend. This route must also
   support a **maintenance-mode gate**: it rejects/queues upsert requests
   during maintenance windows rather than writing against a database
   mid-migration or failing opaquely — a narrow, route-scoped check (not
   a global maintenance page). The scraper keeps running on its own
   schedule regardless of the gate; a scrape taken during a maintenance
   window is simply retried against the ingestion route once the window
   closes, made safe by the JSON archive below.
3. Archive storage: the JSON archive keeps living in its own git
   repository (a submodule — either the existing `mtg_decklist_cache` or
   a renamed successor), never inlined into the monorepo's own history.
   T1 (repo migration) and T3 (ingestion pipeline) must design against
   this from the start.

**Consequences.**

- `mtg_scraper` and `mtg_decklist_cache` currently live in the
  `barrins-project` GitHub organization, which the user intends to delete
  once no longer needed — not on a deadline, but a given. Both
  repositories must be transferred (full history preserved, e.g.
  `git clone --mirror` + push) to a durable location (a different org, or
  under the `Spigushe` account — not yet specified) as part of T1's own
  migration work, whenever there is confidence to do so.
- `barrins_api` gains one new internal-only route and one new
  service-to-service credential to document (`security/secrets.md` /
  `ops/my-server/secrets/README.md` — tracked as D3), following the same
  "never in git" pattern as every other secret (ADR-1).
- Barrin's Scripture can be redeployed, rolled back, or reworked without
  ever needing a database migration of its own — it stays as replaceable
  and independently deployable as `tolaria_news` or `tamiyo_scroll` are
  today.
- Table naming for this domain uses the `bs_` prefix, matching the
  existing `ts_` (Tamiyo Scroll) two-letter-per-app convention — not
  `dl_`, which was inherited from a dead reference doc (see F7) and was
  never a real convention.
- The DB can be dropped and fully rebuilt at any time by replaying the
  JSON archive through the ingestion route (or a bulk-load script) — the
  archive is the durable source of truth, the database is a derived,
  rebuildable projection of it.

## ADR-6: Karn Tablets ships real, basic clustering functionality in v2.0.0

**Context.** The request describes Karn Tablets only as "the backend
service in charge of computing/providing ML and DL data," with no prior
planning anywhere in the repository or constitution. An initial
recommendation was to scope it out of v2.0.0 entirely (placeholder only),
on the grounds that a full ML/DL service is open-ended scope that risks
absorbing the whole release. The user overrode that recommendation.

**Alternatives considered.**

1. Placeholder only for v2.0.0: `apps/karn_tablets/README.md` + a docs
   stub, real implementation deferred to a future release.
2. Real, deliberately basic functionality in v2.0.0: metagame clustering
   over a defined time window, aggregated to visualize deck-type
   distribution, with "predictions" named as a future direction rather
   than separately scoped now.

**Trade-offs.** Option 1 avoids absorbing an open-ended ML scope (model
choice, training data volume, inference hosting, a fourth backend to
secure and monitor) into an already-heavy release, but ships a fourth
named application with zero real capability, deferring the actual value
the request asked for. Option 2 delivers something real and scoped
(clustering + aggregation only, no open-ended "predictions" deliverable
yet) but depends on data that doesn't exist yet (T2's schema, T3's
ingestion pipeline actually landing data), so its own critical path is
outside Karn Tablets' code entirely.

**Decision.** Option 2, per the user (2026-07-26). Scope for v2.0.0:

- **Clustering**: cluster the metagame (deck archetypes seen in scraped
  tournament results) over a defined time window. Two candidate windowing
  strategies are both viable, not yet narrowed to one — a rolling 30-day
  window, or a banlist-period window (non-overlapping periods aligned to
  Magic's Banned & Restricted announcement rhythm: last Tuesday of an
  odd-numbered month to the last Monday of the following odd-numbered
  month). *Clarified 2026-11-19:* the anchor is the last Monday (the
  banlist is announced at 20:00 Europe/Paris that day); a period starts
  the day after, which is not always a Tuesday in the odd month (see
  `libs/dc_calendar`'s CHANGELOG). Whether v2.0.0 needs both modes or
  just one default is a task for T6, not decided here.
- **Aggregation**: aggregate clustering output specifically to visualize
  deck-type distribution (archetype share of the metagame within the
  chosen window), not raw per-deck predictions.
- **"Predictions"** is named in scope but read as the natural next step
  once deck-type clusters exist (e.g. matchup/impact estimation per
  Constitution §45), not a separate, unscoped deliverable — exact
  prediction targets still need defining before implementation.
- **Tooling**: no ML library/framework is chosen here. Any new dependency
  follows the existing approval process (§4.7/§22 — problem, alternatives,
  maintenance impact, approval before adding). This work falls under
  Constitution §45 (already anticipating "macro archetype classification")
  and must follow §45.1 (ML stays isolated from frontend/auth/reports/core
  domain) and §45.2 (validated data, reproducible pipelines, documented
  datasets; every result carries source data/version/model info).

**Consequences.**

- Karn Tablets' real implementation depends on T2 (schema) and T3
  (ingestion pipeline) actually landing data, not just on this scope
  decision being confirmed.
- T6's page needs a full rewrite from a placeholder scaffold to a real,
  scoped deliverable; T8's deployment-playbook item is no longer
  deferrable alongside a placeholder — Karn Tablets is likely a third
  ops/my-server service *shape* (a periodic clustering job, possibly with
  a small results-serving API), distinct from the existing
  `fastapi_backend`/`react_frontend` roles (tracked as D1).
- No ML library/framework commitment exists yet — choosing one still
  requires its own §4.7/§22 approval record before implementation starts.

## ADR-7: Delay Barrin's Identity, keep identity on `barrins_api`

**Context.** Constitution §13.1 requires one account across every
application; `barrins_identity` is unmerged (README/CHANGELOG-only
placeholder). v2.0.0 adds two more applications that touch identity in
some way (Tolaria News frontend, Team accounts for Tamiyo Scroll, §1.6),
making this decision more schedule-critical than before — items T5, T7,
S2, and S1's "toggle to receive" extension all touch identity.

**Alternatives considered.**

1. Build `barrins_identity` now, before any v2.0.0 identity-touching
   feature starts, so every new feature is built against the final
   shared-identity service from day one.
2. Delay `barrins_identity` until a second real consumer with actual user
   management exists (today only `tamiyo_scroll` qualifies — Tolaria News
   is a public, read-only BFF with no accounts feature planned for
   v2.0.0), with every v2.0.0 identity-touching feature continuing to use
   `barrins_api`'s existing single `users` table and JWT auth directly.

**Trade-offs.** Option 1 avoids ever having to migrate an interim account
model, but means designing and building a standalone identity service
speculatively, before a second real consumer exists to design it against
— exactly the premature-abstraction risk Constitution §39/§48 warn about.
Option 2 defers that build-out, but only stays debt-free if every
identity-touching v2.0.0 feature strictly avoids inventing its own
per-app account model in the meantime (per Constitution §13.1, "do not
create application-specific user tables") — otherwise, delaying just
relocates the migration cost to later, multiplied by however many
divergent interim models were built.

**Decision.** Option 2, per the user (2026-07-25). `barrins_identity`'s
implementation is delayed until two front-end applications with real
user management have shipped. This generalizes the same v2/v3 split
confirmed for the admin metrics dashboard (ADR-9): don't build the
standalone identity service speculatively, wait until a second real
consumer exists to design against.

The condition attached to this delay, stated explicitly by the user: it
must not create technical debt. Every v2.0.0 feature that touches
identity (Tolaria News, if it ever gains accounts; Team membership, §1.6)
keeps using `barrins_api`'s existing single `users` table and JWT auth
directly, rather than inventing an interim account model per app that
would later need migrating onto `barrins_identity`.

**Consequences.**

- As long as the no-new-user-tables condition holds, delaying
  `barrins_identity` costs nothing extra later: there is only ever one
  `users` table to eventually move, not several divergent ones to
  reconcile.
- Team ownership (`ts_teams`/`ts_team_members`, ADR-8) is explicitly
  **interim**: `barrins_api` owns it for v2.0.0, ownership transfers to
  `barrins_identity`/Goblin Guide once released. A full generic "groups"
  subsystem superseding this interim schema is expected alongside
  `barrins_identity`'s own build-out — timing not yet decided.
- User roles remain owned by `barrins_api` until `barrins_identity` is
  implemented — not framed as already `barrins_identity`'s concept
  beforehand.
- This resolves I1 as "not blocking, with a condition," not "must be
  built before T5/S2 start."

**Update (2026-08-29):** the delay is lifted by
[ADR-16](#adr-16-adopt-barrins-identity-as-the-rs256-jwks-authority) —
T9's role-gated Jupyter workbench is the second real consumer this ADR
was waiting for, so `barrins_identity` is adopted now. The
no-interim-user-tables condition is unchanged and still holds.

## ADR-8: Team creation, joining, and ownership model for Tamiyo Scroll

**Context.** The request flags team creation as explicitly undecided
("Need to workout how the team is created"). No existing concept of a
group/team exists anywhere in the schema — `ts_*` tables are all
single-owner. A "Team Decks" selector and shared reporting both need a
real group identity to filter/gate on.

**Alternatives considered.**

1. Any authenticated user can create a team and becomes its first
   member/owner; others join via an invite code or a direct add by the
   owner.
2. Teams are admin-provisioned only, matching the existing admin/user
   role split.
3. Defer "team" as its own entity entirely; reuse the existing read-only
   sharing primitive (`ts_user_settings.data_shared`) extended to a set
   of viewers (a `ts_share_grants` table replacing today's single
   boolean) instead of a new `teams` table.

**Trade-offs.** Option 3 is the cheapest to build (extends an
already-tested mechanism) but doesn't give a "Team Decks" selector a real
group identity to filter on unless a lightweight `ts_teams`/
`ts_team_members` pair is added on top anyway — so a real team entity is
likely needed regardless of which creation semantics are chosen. Option 2
matches existing role-gating precedent but adds friction to a feature the
request doesn't describe as sensitive. Option 1 is the lowest-friction
default and matches how most collaborative products handle team creation.

**Decision.** Option 1, with a real `ts_teams`/`ts_team_members` entity,
per the user (2026-07-25). Full spec:

- **Creation**: any authenticated user can create a team and becomes its
  first member/owner. No admin gate for v2.0.0. A future gate restricting
  creation to the "Advanced User" tier (`role_c`, ordinal level 2 in
  `auth_roles.md`'s `UserRole` enum) is recorded as a later-release option
  only, so the schema doesn't need reshaping to add it — not built now,
  and not framed around any paywall/monetization reasoning.
- **Joining**: an 8-character invite code, generated per team, given out
  by existing members to anyone they want to invite.
- **Team page**: name, description, member list, and one dedicated
  chat-like discussion thread per deck under test (not one thread per
  team) — which decks get a thread is decided by the team admin
  (creator/owner).
- **Deck validation gate — deferred to v3.0.0 (2026-07-27)**: a deck
  shared into a team was originally scoped to have its name and cards
  validated against backend-held MTG data before being usable in that
  context, blocked on S8 (the MTGJSON pipeline). Deferred entirely out of
  v2.0.0, same treatment as S10: v2.0.0 accepts a team-shared deck the
  same way a personal deck is accepted today, unvalidated — no new
  inconsistency, since no deck anywhere in Tamiyo Scroll is validated
  against MTG data yet. Not a constitutional rule tied to teams
  specifically; backend validation of shared content stays a working
  direction pursued feature-by-feature in later Tamiyo Scroll releases,
  starting once S8 exists.
- **Reporting**: team members get access to the PDF report (S5) of each
  deck shared into the team.
- **Deletion isolation**: removing a deck from a team never affects that
  deck's owner's individual results on their own profile — team-level and
  personal-profile data are independent views over data the owner still
  owns.

**Ownership.** Teams are groups of persons, modeled once ecosystem-wide
(not Tamiyo-Scroll-specific). `barrins_api` is the interim owner for
v2.0.0 (see ADR-7); ownership transfers to `barrins_identity`/Goblin
Guide once released.

**Consequences.**

- New tables: `ts_teams`, `ts_team_members` (interim, `barrins_api`-owned
  per ADR-7); schema must not need reshaping when the future Advanced
  User creation gate is added later (an owner/creator role check on an
  existing table, not a new one).
- S2 (team sharing) builds on S1's existing sharing mechanism once teams
  exist, and no longer depends on S8 for v2.0.0 now that its
  deck-validation gate is deferred to v3.0.0. S4 still depends on S8
  (card images/sorting), which replaces the MTGJSON pipeline that turned
  out not to exist (F8).
- This resolves I5.

## ADR-9: Admin metrics dashboard — v2.0.0-embedded, v3.0.0-externalized

**Context.** An admin usage/metrics dashboard for Tamiyo Scroll must be
available starting v2.0.0, per the user, but the long-term shape
externalizes into its own standalone application covering every
publicly-deployed frontend, gated through Barrin's Identity/Goblin Guide
— both explicitly v3.0.0-scoped, not to be embarked before then. Two
separate questions needed resolving: what "métrique" concretely means,
and how to build the v2.0.0 version without forcing a rewrite at v3.0.0.

**Alternatives considered (what "métrique" means).**

1. Product/usage analytics: signups over time, active users, personal
   decks created, matches logged, card-tests submitted, sharing adoption
   — all derivable from existing `ts_*`/`users` tables with aggregate
   queries, no new data collection needed.
2. Operational/infrastructure metrics: request latency, error rates,
   endpoint call volume — overlaps with, and would likely duplicate, the
   existing HetrixTools setup (Constitution §4.2, "no duplicated business
   logic," generalized to "no duplicated monitoring surface").
3. Per-user moderation/support view (which accounts exist, last login) —
   touches account data more directly than options 1 or 2, with sharper
   privacy implications.

**Trade-offs.** Option 1 needs no new data collection and no new
constitution ground (the backend already holds this data for its normal
function), but the constitution has no privacy/data-retention/analytics
policy at all — a real, previously undocumented gap this feature makes
more visible than the data merely existing in the database already did.
Option 2 duplicates monitoring surface already covered by HetrixTools
(F1). Option 3 has real privacy implications with no policy to govern it.

**Decision.** Option 1, staged: ship the simplest signals first (account
count, decks created, matches recorded) to establish whether the app is
being adopted at all, before investing in anything deeper. Retention,
per-feature engagement, and sharing-adoption breakdowns are explicit
follow-on work, not v2.0.0 scope.

**v2.0.0 architecture.** Ships embedded: backend routes in `barrins_api`
(a new BFF sub-router, `app/api/tamiyo_scroll/admin.py`), UI in
`apps/tamiyo_scroll`, admin access gated by the existing `AdminUser`/
`require_role(UserRole.admin)` mechanism — no new auth system. No
`apps/`-level placeholder is created now for the future standalone
metrics app, Barrin's Identity, or Goblin Guide — all three are v3.0.0
work, out of scope for `proj/v2.0.0-bump` entirely.

**Forward-compatibility requirements** (Constitution §39 — anticipate
without prematurely implementing), so v3.0.0's externalization doesn't
force a rewrite:

1. Metrics computation lives in its own service module
   (`app/services/metrics/`), not inlined into
   `app/services/tamiyo_scroll/` — the module boundary is what gets
   lifted out wholesale later.
2. The aggregated data carries an app/source dimension from day one, even
   though v2.0.0 only ever populates it with one value (`tamiyo_scroll`)
   — retrofitting this column after other apps start feeding the rollup
   is avoidable rework. This does not mean building a multi-app
   aggregation pipeline now (YAGNI, §39/§48).
3. Metrics routes' authorization depends on `AdminUser` (fine for v2.0.0)
   rather than scattering direct `UserRole.admin` checks through route
   bodies — the v3.0.0 version authenticates admins via Barrin's
   Identity/Goblin Guide instead, a different provider, and the swap
   should only require changing the one dependency.

**Consequences.**

- A privacy/analytics policy gap in the constitution was confirmed real
  and blocking in practice by this decision, not just in theory — resolved
  via `consitution-amendment.md` Proposal 1, accepted by the user with one
  condition (any future GDPR alignment extends this policy, doesn't
  replace it). Applying that text to `docs/content/CLAUDE.md` is tracked
  via this same R5 effort, alongside every other accepted amendment.
- This resolves I6.

## ADR-10: Tolaria News' public BFF routes — rate-limited, not identity-gated

**Context.** T4 decided the Tolaria News BFF routes are public reads,
requiring no `CurrentUser` (unauthenticated tournament/metagame data, not
personal data). The user flagged that "public" shouldn't mean "open to
any caller" — these routes should be restricted to the Tolaria News
frontend specifically, "one way or the other." `apps/tolaria_news` is
planned as a static SPA calling `barrins_api`'s BFF cross-origin — a
secret embedded in a public static frontend's built JS bundle is readable
by anyone who opens devtools or downloads the bundle, so any option
assuming a hidden client-side credential only produces friction, not a
real boundary.

**Alternatives considered.**

1. CORS restriction only (§33): locks `Access-Control-Allow-Origin` to
   Tolaria News' origin. Stops other websites' JS, not direct scripts.
2. A shared "agent key" in the frontend build: extractable from the
   public bundle per the constraint above — friction, not a boundary, and
   cuts against §34 ("no secrets in the bundle").
3. Reverse-proxy-injected header: Tolaria News' own nginx vhost proxies
   `/api/*` to `barrins_api`, injecting a secret header the browser never
   sees — a real boundary, but flips the BFF call into a same-origin
   proxy, changing T5's calling pattern under §29/§26.1.
4. Accept CORS + rate-limiting as sufficient: "restricted to the Tolaria
   News app" as a soft goal, not a hard boundary, on the grounds that
   aggregated, already-public tournament results aren't sensitive enough
   to justify option 3's infrastructure.

**Trade-offs.** Options 1 and 2 raise friction, not a boundary, against a
determined caller. Option 3 is the only real access boundary, but changes
T5's calling pattern and adds an nginx-layer credential to document.
Option 4 is honest about the trade-off rather than shipping something
that looks like security but isn't — it does not, and does not claim to,
keep non-Tolaria callers out; it caps abuse volume instead. The two
realistic threats are (a) scraping-for-reuse and (b) load/cost from
abuse; only (b) is a harm independent of the data's already-public
nature, and rate-limiting addresses (b) directly. A true caller boundary
buys protection against (a) that the public nature of the data doesn't
justify paying for.

**Decision.** Option 4, per the user (2026-07-27). These routes stay open
public reads. The access posture is CORS (existing `ALLOWED_ORIGINS`) as
browser-only friction, plus inbound rate-limiting as the anti-abuse
control. "Restricted to the Tolaria News app" is explicitly recorded as a
soft goal, not a boundary.

**Consequences.**

- T4's done-statement ("no `CurrentUser` dependency") is preserved —
  rate-limiting adds no per-caller identity dependency to the route. T5's
  calling pattern is unchanged — no same-origin reverse-proxy flip.
- This is net-new work, not a config toggle: the only limiter in
  `barrins_api` today is the Moxfield importer's *outbound*
  per-process-only limiter; there is no inbound rate-limiting anywhere in
  the codebase. Inbound limiting on `POST /auth/token` is a separate,
  already-recommended-not-done open item (P-03).
- A naïve in-app limiter under multiple `barrins_api` workers multiplies
  the effective limit by the worker count (the same per-process caveat
  the Moxfield limiter carries). nginx already fronts every backend on
  `127.0.0.1:<port>` (§29) and is shared across all workers by
  construction, making it the lower-effort, on-pattern home for coarse
  per-IP limits on these routes, over a shared-state (Redis/DB) in-app
  limiter.
- The key, threshold, window, `429` response shape, and whether the limit
  is scoped to just the public BFF routes or applied globally are all
  still undefined — a follow-up before these routes ship, tracked on T4's
  page.
- A scraper pacing requests at a human-like rate is indistinguishable
  from a real reader and will not be blocked — the soft goal is genuinely
  soft, accepted rather than mitigated; the CORS entry must never later
  be read as access control against scripts.
- This resolves I7. `consitution-amendment.md` Proposal 6 records the
  durable rule this surfaces: `barrins_api` has no inbound rate-limiting
  anywhere today, a gap wider than just this one route.

## ADR-11: WeasyPrint for server-rendered training-session PDF reports

**Context.** S5 (PDF report of a training session) needs backend PDF
generation — no such capability exists anywhere in `barrins_api` today.
Constitution §4.1 argues for generating the PDF server-side from
already-computed stats rather than composing it client-side. Choosing a
library is itself "introducing a dependency" (§16.2), requiring
escalation rather than a silent pick. The user gave deciding criteria
rather than naming a library: **most stable, still being developed,
strong security, no data loss.**

**Alternatives considered** (researched 2026-07-27 against the stated
criteria).

1. **WeasyPrint** — pure-Python HTML/CSS-to-PDF renderer (CSS Paged Media
   spec). Releases roughly every 2–3 months. Two disclosed CVEs:
   CVE-2025-68616 (SSRF-protection bypass in `default_url_fetcher` via
   HTTP redirect, patched in 68.0) and CVE-2026-49452 (a CSS-properties
   vulnerability affecting `--presentational-hints` on untrusted HTML,
   patched in a later release). Both are scoped to untrusted HTML /
   external URL fetching.
2. **ReportLab** — mature canvas/Platypus-based PDF toolkit, ~3.5M
   monthly PyPI downloads, actively maintained (cadence less clearly
   evidenced than WeasyPrint's). Two disclosed CVEs, both RCE-class:
   CVE-2023-33733 (RCE via `rl_safe_eval`, exploitable through crafted
   markup, patched in 3.6.13) and CVE-2019-17626 (RCE via crafted XML in
   `paraparser`) — both stemming from expression-evaluation/
   markup-parsing features built into the library's own templating layer,
   a recurring design-level risk surface rather than a one-off bug.

**Trade-offs against the stated criteria.**

- **Security**: WeasyPrint's disclosed vulnerabilities require untrusted
  HTML or external URL fetching to trigger — neither applies to S5, since
  the report is rendered from backend-authored HTML/CSS built from
  already-computed, trusted stats. ReportLab's disclosed vulnerabilities
  are RCE-class, tied to a "safe eval"/markup-parsing feature that's part
  of the library's own internal templating rather than an opt-in feature
  a caller can simply avoid.
- **Actively developed**: WeasyPrint's 2–3 month release cadence is a
  clear, current signal; ReportLab's cadence was less clearly evidenced.
- **No data loss**: WeasyPrint's CSS-based layout is close to WYSIWYG —
  what's written in the HTML/CSS template is what renders. ReportLab
  requires explicitly placing every element via its canvas/flowable API —
  more room for a developer to silently omit or truncate content with no
  rendering-time signal, cutting against "no data loss" for a report
  meant to accurately reflect real stats.
- **Stability**: both are mature libraries; this criterion doesn't
  separate them.

**Decision.** WeasyPrint, on the stated criteria: actively developed,
disclosed vulnerabilities don't apply to this trusted, backend-authored
use case, and its CSS-based rendering model reduces the risk of
silently-missing content. Also reuses the team's existing HTML/CSS
skillset (the frontend is already Tailwind-based) rather than introducing
an unfamiliar drawing/flowable API.

**Consequences.**

- `weasyprint` becomes a new backend dependency (§22 — this research is
  the required escalation record).
- Must pin to the latest release at implementation time, confirmed to
  include fixes for both CVE-2025-68616 (≥68.0) and CVE-2026-49452 (exact
  version to verify then, not asserted here).
- Report templates are authored as HTML/CSS (e.g. Jinja2-rendered HTML
  fed to WeasyPrint), consuming the same `stats`/`decklist_coloring`
  services already used elsewhere (§4.1/§4.2 — no duplicated
  calculation).
- Implementation safeguard: the generated HTML must never include a
  user-controlled or externally-fetched URL (e.g. no remote images from
  arbitrary sources) — only backend-controlled, fixed assets — since
  that's the exact scenario CVE-2025-68616 concerned, even though it's
  patched.
- This resolves I8.
- Sources: [Python PDF library comparison (2026)][pdf-lib-comparison],
  [CVE-2025-68616][cve-2025-68616], [CVE-2026-49452 advisory][cve-2026-49452],
  [CVE-2023-33733][cve-2023-33733], [ReportLab CVE history][reportlab-cves].

[pdf-lib-comparison]: https://www.nutrient.io/blog/best-python-pdf-libraries/
[cve-2025-68616]: https://www.sentinelone.com/vulnerability-database/cve-2025-68616/
[cve-2026-49452]: https://advisories.gitlab.com/pkg/pypi/weasyprint/CVE-2025-68616/
[cve-2023-33733]: https://arcticwolf.com/resources/blog/cve-2023-33733-rce-vulnerability-in-reportlab-pdf-toolkit/
[reportlab-cves]: https://www.cvedetails.com/vulnerability-list/vendor_id-22377/product_id-76137/Reportlab-Reportlab.html

## ADR-12: Barrin's Scripture scheduling moves from VPS systemd back to GitHub Actions

**Context.** `docs/content/service/barrins_scripture/incidents/
2026-08-10-mtgo-network-block.md` documents a confirmed, IP-specific
network block: mtgo.com silently drops every connection from the VPS's
static outbound IP (`146.59.146.57`) — a `curl -4` straight to mtgo.com's
own IP hangs ~130s and returns nothing, while control domains
(`example.com`, `github.com`) over the same path succeed instantly, and
`mtr` shows 100% packet loss only on hops at/after mtgo.com's own
network. The same unmodified scraper code, run from a personal laptop and
from GitHub Actions runner IPs, reaches mtgo.com fine — ruling out a
blanket datacenter-IP policy and pointing at this one VPS IP specifically
(plausibly its own prior scraping volume/pattern). This is not fixable in
application code: no amount of timeout tuning or retry logic can complete
a TCP connection the destination silently drops.

This also revisits ADR-5/T1's 2026-07-29 decision, which had moved
scheduling *off* `mtg_scraper`'s GitHub Actions cron onto VPS systemd
(`ops/my-server/roles/scripture_scraper/`), for consistency with the
`postgres_backup` `.service`/`.timer` pattern — a decision this ADR
partially reverses, for a different, now-confirmed reason.

**Alternatives considered.**

1. **Request a new IP from the VPS provider (OVH).** Smallest change —
   architecture stays exactly as-is. Risk: if the block really is
   volume/pattern-triggered (the working theory), a new static IP can
   accumulate the same history and get flagged again later — this
   doesn't remove the failure mode, only resets its clock, and each
   recurrence costs a fresh round of network-level investigation to
   re-diagnose.
2. **Move only the MTGO leg to GitHub Actions**, keep MTGTop8 + the
   sweep/ingestion tick on the VPS. Exploits the confirmed evidence
   directly. Rejected: for one logical scraper, running two scheduling
   mechanisms (VPS systemd + GitHub Actions) is more operationally
   expensive than one — duplicated secrets, two places to monitor — for
   no benefit once MTGTop8 isn't the thing that's blocked.
3. **Move the whole scraper (MTGO + MTGTop8 + sweep) to GitHub Actions.**
   Same proven-safe path as option 2, applied to the whole pipeline
   instead of splitting it. Reverts more of T1's scheduling decision, but
   is the cheaper shape operationally — one scheduling mechanism, one set
   of secrets, one place to look when something fails.
4. **Route MTGO traffic through a proxy**, keep VPS scheduling unchanged.
   A new external dependency (§22 approval process), ongoing
   cost/maintenance, and doesn't remove the single-point-of-failure
   concern the IP-specific block already demonstrated.

**Trade-offs.**

- GitHub Actions runner IPs are drawn from a large, rotating pool —
  structurally resistant to the "one IP accumulates enough history to get
  individually flagged" failure mode a static VPS IP is exposed to,
  regardless of how that IP was obtained.
- The repo is public, so GitHub Actions minutes are free — no cost
  difference between options 2/3.
- Losing `Persistent=true`'s missed-run catch-up: GitHub Actions
  `schedule` triggers are best-effort, with no equivalent guarantee. In
  practice this is close to moot here — `scrape`'s MTGO default window
  is "5 days ago to today" and the sweep's default lookback is 7 days,
  so a single missed scheduled run is picked up whole by the next one.
- Gaining back email-on-failure notification: the VPS migration
  (T1/T8) explicitly dropped `mtg_scraper`'s
  `dawidd6/action-send-mail` step as a known, accepted trade-off, pending
  a generic scheduled-job notification mechanism (D2/F1). GitHub already
  emails the repo owner by default when a scheduled workflow run fails,
  so moving back to Actions recovers equivalent behavior without
  reintroducing that dependency.
- Secrets duplication: `ARCHIVE_PUSH_TOKEN` and `SCRIPTURE_INGEST_TOKEN`
  now also need to exist as GitHub Actions repository secrets, alongside
  their existing local, git-ignored `ops/my-server/secrets/` copies —
  one more place a rotated value needs updating.

**Decision.** Option 3 — move MTGO + MTGTop8 scraping and the sweep/
ingestion tick to a single new workflow,
`.github/workflows/scripture-scrape.yml`, scheduled daily at the same
22:00 UTC the VPS timer used, plus `workflow_dispatch` for manual/backfill
runs. `ops/my-server/roles/scripture_scraper/` is not deleted: its
`.service`/`.timer` units, wrapper scripts, and the (now-redundant) local
archive clone and app checkout are torn down on the VPS via a new
`scripture_scraper_teardown` role var, but the role's deploy logic stays
in the repo unchanged behind that same var — a rollback is "redeploy with
the var unset," not "resurrect the role from git history."

**Consequences.**

- `barrins_api`'s ingestion endpoint (`POST /internal/scripture/ingest`,
  ADR-5) and its idempotent-upsert contract are unaffected — the sweep
  still calls the same route, just from a different runner.
- The JSON archive (`Spigushe/mtg_decklist_cache`) is now committed to
  directly from GitHub Actions instead of via the VPS's local clone +
  sweep-timer push — same repository, same commit identity
  (`Barrin's Scripture` / `scripture@barrins-codex.org`), same
  idempotent "only commit if `git status --porcelain` is non-empty"
  guard.
- If mtgo.com ever also blocks GitHub Actions' IP ranges (a broader,
  differently-shaped block than what's confirmed today), this decision
  would need revisiting — nothing here rules that out, it's just not
  what the evidence in the 2026-08-10 incident shows.
- This resolves the 2026-08-10 incident.
- **Rollout note (2026-09-18):** `scripture_scraper_teardown: true` had been
  set in `barrins_scripture.yml` since this ADR was written, but the
  playbook was not actually run against the production host until
  2026-09-18. In the interim the VPS's `barrins_scripture` and
  `barrins_scripture_sweep` timers kept running a full duplicate
  scrape+push alongside GitHub Actions, against the same archive branch
  (one manual merge commit resulted on 2026-08-23). The teardown was
  applied that day and verified directly on the host. Lesson: a decision
  recorded as "torn down" in config is not the same as torn down on the
  host — verify the live state (`systemctl list-unit-files | grep
  barrins_scripture`) when closing out a rollout. See
  `docs/content/service/barrins_scripture/incidents/2026-09-18-mtgtop8-explain-deck-500.md`.

## ADR-13: Karn Tablets output — data flow, scope, and consumption surface

**Context.** T4 v1 shipped Tolaria News' tournament/deck/standings routes
without the archetype-shaped ones (`/metagame`, `/archetypes`, `/trends`)
— those depend on Karn Tablets (T6), which ADR-6 scoped but which hadn't
started (`apps/karn_tablets` didn't exist) and left two sub-decisions open
(windowing default, consumption surface). T6's own plan additionally
defaulted the consumption surface to the S6 admin dashboard only, not
Tolaria News — the opposite of what a "full Tolaria News BFF" needs.
Planning this iteration (2026-08-11) required resolving all of this
together, since they're interdependent: the consumption surface decides
who needs the data, which decides how it should reach them.

**Alternatives considered — data flow.**

1. **Live synchronous API.** Karn Tablets self-schedules its own
   retraining internally and exposes a small read API; `barrins_api`'s
   Tolaria News BFF and the S6 dashboard call it live, per request.
2. **Push-based.** Karn Tablets self-schedules retraining the same way,
   but pushes its results to a new `barrins_api`-owned internal route
   after each run (mirrors `POST /internal/scripture/ingest`, ADR-5's
   "one schema owner" pattern); `barrins_api` stores them in its own
   tables, and every consumer reads Postgres directly.

**Trade-offs.** Option 1 keeps Karn Tablets fully decoupled from
`barrins_api`'s schema, but makes the public Tolaria News BFF's read path
depend on Karn Tablets' uptime and latency at request time — a dependency
none of v1's routes have today (they're Postgres-only). Since clustering
is inherently periodic, not real-time, that live coupling buys nothing.
Option 2 costs `barrins_api` a small amount of schema it doesn't compute
itself (the same trade ADR-5 already accepted for Barrin's Scripture,
for the same reason: one schema owner, zero new runtime dependency on the
public read path) but keeps Tolaria News exactly as available as it is
today regardless of Karn Tablets' own uptime, and lets Karn Tablets itself
collapse to a plain scheduled job (no inbound API to serve, so no
persistent process, no internal scheduler library) rather than the
"scheduled job plus narrow API" hybrid service shape ADR-6 anticipated as
a possible third `ops/my-server` shape.

**Decision.** Option 2 (push-based), per the user, 2026-08-11.

**Alternatives considered — scope and windowing.**

- **Consumption surface**: T6's plan defaulted to S6 (admin dashboard)
  only. **Amended to Tolaria News + S6, both** — the whole point of this
  iteration is exposing the data publicly; S6 keeps showing the same
  numbers for admin oversight, reading the same tables (Phase 5 of the
  implementation plan), so there's no drift between the two views.
- **Windowing**: T6 left rolling-30-day vs. banlist-period undecided.
  **Both, selectable** — v1 of Karn Tablets implements both modes rather
  than picking a single default.
- **Format scope**: `bs_tournaments.format` covers every format
  `barrins_scripture` scrapes (MTGO and MTGTop8 both cover multiple
  formats), but `apps/tolaria_news/README.md` names the app a "Duel
  Commander tournament aggregator." Karn Tablets' v1 clustering input is
  therefore filtered to `format == "Duel Commander"` only, matching the
  same string check `services/tolaria_news/decks.py` already uses for
  commander derivation. No `format` query parameter is added to the new
  BFF routes for v1 — there is exactly one consumer and it only ever
  wants one format; adding the parameter now would be an unused
  abstraction (Constitution §48).

**Consequences.**

- T6's page is amended: consumption surface (Tolaria News + S6), both
  windowing modes, Duel-Commander-only input, push-based (not live-API)
  output.
- T8's page is amended: Karn Tablets' deployment shape is a scheduled job
  (systemd timer, matching `scripture_scraper`'s `.service`/`.timer`
  pattern), not a new hybrid role — it reuses the existing scheduled-job
  precedent directly. It needs no inbound network exposure at all (only
  outbound, to Postgres and to `barrins_api`'s ingestion route), which
  also resolves what would otherwise have been an open Agent-3
  network-exposure question under the live-API alternative.
- `barrins_api` gains a new owned schema (`kt_*` tables, mirroring the
  `bs_*` naming convention already used for Barrin's Scripture's tables)
  and a new internal ingestion route (`POST /internal/karn/ingest`),
  authenticated by a static shared secret (`KARN_INGEST_TOKEN`) the same
  way `SCRIPTURE_INGEST_TOKEN` gates `POST /internal/scripture/ingest`.
- A later expansion — feeding Tamiyo Scroll's own results (`ts_*`) into
  Karn Tablets alongside scraped tournament data — is anticipated but not
  built now (Constitution §39): Karn Tablets' data-access layer should
  keep its "read decks to cluster" step behind a per-source boundary
  (today: one reader, Duel-Commander-only `bs_*`) rather than hardcoding
  a single-source assumption, and its archetype labels should be chosen
  without colliding with Tamiyo Scroll's existing `ArchetypeCategory`
  enum (S11's personal-deck macrotype) later.
- The clustering algorithm/library itself is still not chosen — that
  still requires its own §4.7/§22 approval record before implementation
  starts on Karn Tablets' pipeline.
- See `docs/project/v2.0.0-bump/t4-tolaria-news-bff/index.md`,
  `t6-karn-tablets-scaffold/index.md`, and
  `t8-scripture-karn-playbooks/index.md` for the full implementation
  breakdown.

**Amendment (2026-08-27).** The "no `format` query parameter is added to
the new BFF routes for v1" point above is superseded by the user: the
`/metagame`, `/archetypes`, `/trends`, and the S6
`/admin/metrics/karn-tablets` routes all take an optional `format` query
param from v1 (defaulting to `"Duel Commander"`, the only populated value
today). Rationale: the param will be needed as soon as Karn Tablets
clusters more than one format, and retrofitting a parameter onto an
already-public contract is worse than carrying it from the start. Nothing
else changes — the pipeline still pushes Duel-Commander-only data with no
`format` field, the ingest route's body still has no required `format`,
and the ingester stamps `"Duel Commander"` (`INGEST_DEFAULT_FORMAT`). The
`kt_*` schema, the ingester's archetype matching, and both read surfaces
are scoped by `(format, window_kind)` so a multi-format pipeline later
needs no schema or contract change.

## ADR-14: Tamiyo Scroll pagination — dedicated `Paginated[T]`, not `Envelope`

**Context.** The user wants pagination on Tamiyo Scroll's two largest
list endpoints — `GET /matches` (the "Journal") and `GET /card-tests`
— with a page size the user selects from {10, 25, 50}. Tolaria News
already has a pagination-shaped response wrapper, `Envelope[T]` /
`Meta` / `Page` (`{data, meta, page?}`, `responses_tolaria_news.py`),
raising the question of whether Tamiyo Scroll should adopt the same
wrapper for consistency (Constitution §4.3) rather than invent a
second pattern.

**Alternatives considered.**

1. **Adopt Tolaria News' `Envelope[T]`** wholesale, wrapping `Paginated`
   Tamiyo Scroll responses the same way.
2. **New dedicated `Paginated[T]`** (`items`, `total`, `page`,
   `per_page`), added to the shared `responses_base.py`, applied only
   to the two affected endpoints.

**Trade-offs.** `Envelope`'s `Page` is cursor pagination
(`next_cursor`, `limit`) — built for infinite-scroll over Tolaria
News' public, staleness-sensitive tournament data. A page-size
selector (10/25/50) is page-number pagination: the user expects a
total count and the ability to jump between pages, neither of which a
cursor token supports. `Envelope`'s `Meta` (`generated_at`,
`source_synced_at`) also has no Tamiyo Scroll equivalent — matches and
card tests are the user's own live-written data, not scraped data with
a sync lag; forcing it in would mean dummy fields with no meaning.
Beyond the shape mismatch, treating `Envelope` as *the* Tamiyo Scroll
convention would, for consistency, eventually pull in all of Tamiyo
Scroll's ~117 route handlers and every test asserting on a bare
response body — a large, unscoped migration in service of two
endpoints whose pagination need doesn't fit the wrapper being adopted.
Separately, `GET /matches` builds its result via
`services/tamiyo_scroll/sharing_merge.py`'s `build_merged_view`, which
merges the owner's own rows with name-matched shared rows **in
Python**, not SQL — there is no query to attach `LIMIT`/`OFFSET` to.
This affects the implementation (pagination is a slice of the
already-sorted merged list, acceptable at personal-tracker scale) but
not the choice between the two wrapper shapes above.

**Decision.** Option 2, per the user. `Paginated[T]` is added to
`app/schemas/responses_base.py` and used only by `GET /matches` and
`GET /card-tests`. `Envelope` remains Tolaria-News-specific, per its
original divergence rationale already documented in
`responses_tolaria_news.py`'s module docstring — this ADR reaffirms
rather than revisits that boundary.

Page size is **not** a per-request query parameter or a
`localStorage`-only client preference: it is persisted server-side as
a `ts_user_settings` field, one independent setting per list ("Journal
page size" and "Card Tests page size" are separate, per the user —
changing one never affects the other), editable only from the Account
Settings popup (`AccountSettingsDialog.tsx`), the same place
`data_shared` / `receive_shared_data` / `active_personal_deck_id`
already live. This is consistent with Option D of
`docs/content/back/barrins_api/bff/tamiyo_scroll.md` ("dedicated
`ts_user_settings` table for the BFF domain, `users` stays a pure
identity model") — page size is exactly this kind of Tamiyo-Scroll-only
preference, not a Barrin-wide concept.

**Consequences.**

- `ts_user_settings` gains two new columns (working names:
  `journal_page_size`, `card_tests_page_size`), each constrained to
  {10, 25, 50}, with a default — needs a migration.
- `ResponseUserSettings` / `UserSettingsUpdate`
  (`schemas/responses_tamiyo_scroll.py` / `schemas/tamiyo_scroll.py`)
  and `PATCH /me/settings` (`api/tamiyo_scroll/settings.py`) gain the
  two fields, validated against the allowed set the same way
  `receive_shared_data` is validated against `data_shared`.
- `GET /matches` and `GET /card-tests` gain a `page` (page number)
  query param only — `per_page` is read server-side from the caller's
  stored setting, never accepted as a request override, since the
  settings popup is the only place page size changes.
- `AccountSettingsDialog.tsx` gains two page-size selectors (one per
  list) alongside the existing sharing toggles and display-preference
  switches.
- Not yet implemented — this ADR precedes the implementation. Once
  shipped, `docs/content/back/barrins_api/bff/tamiyo_scroll.md`'s
  route map (already flagged in its own 2026-08-02 gap note as
  out of date past v1) and `responses_base.py` should reflect
  `Paginated[T]` alongside `BaseResponse`.

## ADR-15: Karn Tablets observability — job health and Jupyter Lab

**Context.** ADR-13 settled Karn Tablets as a push-based scheduled job
(systemd timer mirroring `scripture_scraper`, no inbound API, no
persistent process). That leaves two related but unresolved day-2
operability questions, neither part of the pipeline's core scope
(ADR-6): how anyone knows whether a given clustering run succeeded, and
how anyone explores the underlying data/clustering output interactively,
beyond the fixed views the Tolaria News BFF and S6 admin dashboard
surface (ADR-13).

**Alternatives considered — run-health monitoring.**

1. Add a HetrixTools tracker for Karn Tablets, matching the uptime
   monitoring already used for `barrins_api` (ADR-4).
2. Have Karn Tablets expose a small inbound HTTP status/health endpoint
   for something else to poll.
3. Scheduled-job health only: state is checked the same way
   `scripture_scraper`'s already is today (`systemctl status`/
   `journalctl` on the VPS) — no new tracker, no new endpoint.

**Trade-offs.** Option 1 would consume a HetrixTools slot on a free tier
already fully used by `barrins_api` prod+staging (ADR-4) — a paid tier or
dropping an existing tracker, for a periodic batch job with no
user-facing uptime property to begin with (HetrixTools checks HTTP
uptime; a scheduled job's failure mode is "did the run exit 0", not "is
it up right now" — the same mismatch D2/F1 already noted for
`scripture_scraper`). Option 2 reintroduces exactly the inbound network
exposure ADR-13 deliberately eliminated ("needs no inbound network
exposure at all"), for a monitoring shape that still wouldn't fit a
periodic job well. Option 3 adds nothing new architecturally and matches
existing precedent exactly, but inherits the same known gap already
tracked for `scripture_scraper`: no automated failure notification yet,
manual inspection only.

**Decision.** Option 3. Karn Tablets' scheduled-job health is checked the
same way `scripture_scraper`'s is today — manual `systemctl status`/
`journalctl` on the VPS. This folds Karn Tablets into the same,
already-open D2/F1 backlog item (automated scheduled-job failure
notification) rather than solving it separately per job. No HetrixTools
tracker is added for Karn Tablets; no inbound status endpoint is built.

**Alternatives considered — Jupyter Lab's purpose and scope.**

1. Jupyter Lab is part of the production pipeline: notebooks are how
   clustering actually runs, or how it's monitored, in production.
2. Jupyter Lab is an ops/dev exploration tool only: a workbench,
   restricted to `admin` and `ml_developer` account holders, for
   interactively poking at `bs_*`/`kt_*` data and clustering behavior.
   The pipeline itself stays exactly what T6 scaffolded — a CLI batch job
   (`uv run karn-tablets ...`), no notebooks anywhere in the execution
   path.

**Trade-offs.** Option 1 would put an interactive, hand-run artifact
inside the actual clustering execution path, cutting against Constitution
§45.2 (reproducible pipelines, every result carries source
data/version/model info) — a notebook run by hand doesn't reproduce the
same way a scheduled CLI job does. Option 2 keeps §45.2 fully intact
(the pipeline `apps/karn_tablets` already scaffolds is untouched) and
scopes Jupyter to what it's actually good at: ad-hoc exploration of data
already produced by the real pipeline.

**Decision.** Option 2. Jupyter Lab, reachable at
`karn-jupyter.barrins-codex.org`, is an interactive exploration tool over
Karn Tablets' data, restricted to `admin` and `ml_developer` account
holders — never part of the scheduled clustering job itself, which
remains the CLI pipeline `apps/karn_tablets` already scaffolds.

The authorization boundary reuses `auth_roles.md`'s existing role
hierarchy rather than inventing a new one: `ml_developer` (level 3) and
`admin` (level 4) are already-defined roles, and `MlDeveloperUser`
already exists as a dependency alias covering exactly this pair (`admin
⊃ ml_developer` in the hierarchy, so gating at the `ml_developer` level
already admits admins too). No new role is created for Jupyter access.

The *technical* enforcement mechanism is deliberately left open here
rather than prescribed: the closest existing infra precedent is pgAdmin
(`ops/my-server`) — Docker, bound to `127.0.0.1` only, its own nginx
vhost with a dedicated cert, and the tool's own login as the sole access
gate, no separate allowlist layer. Whether Jupyter follows that same
shape (its own login, credentials handed out only to `admin`/
`ml_developer` account holders, same as pgAdmin's credential-sharing
model) or something that actively validates a `barrins_api` JWT/role
(an auth-checking reverse-proxy layer, heavier to build) is not decided
here — no ops role for Jupyter exists yet, and picking the concrete
shape is deferred to the T8-style implementation task that actually
builds it, the same way ADR-13 deferred Karn Tablets' own deployment
shape until it was concretely needed.

**Consequences.**

- No new HetrixTools tracker, no new inbound endpoint on Karn Tablets;
  Karn Tablets' run-health is added to D2/F1's existing scope
  (automated scheduled-job failure notification, still open) rather than
  given its own bespoke solution.
- `apps/karn_tablets`' pipeline code and its §45.2 reproducibility
  properties are unaffected by this decision — Jupyter is additive
  tooling on top, not a second execution path.
- A new subdomain, `karn-jupyter.barrins-codex.org`, needs a
  `register_ssl` entry and a new `ops/my-server` role plus nginx vhost
  before it can go live — not yet built. Until that implementation task
  picks and builds an enforcement mechanism, "`admin`/`ml_developer`
  only" is a stated requirement, not yet an enforced access boundary.
  That implementation task is tracked as **T9**
  (`docs/project/v2.0.0-bump/t9-karn-jupyter-workbench/`), split out of
  T8 on 2026-08-28 — T8 shipped the scheduled clustering job only. T9's
  page carries the auth-mechanism fork and the other sub-decisions
  deferred here.
- Follows the same pattern as ADR-1/ADR-5/ADR-13's `KARN_INGEST_TOKEN`,
  `SCRIPTURE_INGEST_TOKEN`, etc.: whatever auth Jupyter ends up using
  (its own token/password, per the pgAdmin precedent) is a secret,
  handled per ADR-1 — never committed, documented in
  `ops/my-server/secrets/README.md` once it exists.

*Superseded 2026-12-05 (enforcement mechanism only):* the open
"technical enforcement mechanism" above is settled by
[ADR-21](#adr-21-goblin-guide-sso-code-handoff-session-return-for-spas)
— a Goblin Guide code handoff to an `identity_gate` in front of
JupyterLab, with the `ml_developer`-and-above rule kept only in
identity's `applications` row. The purpose/scope decision above is
unchanged. The "not yet built" consequence stands until T9 ships.

*Built 2026-12-06:* the "not yet built" consequence above is closed.
`ops/my-server/karn_jupyter.yml` deploys the workbench
(`roles/karn_jupyter`: `register_ssl`, nginx vhost, systemd-confined
JupyterLab) behind its identity gate, and `roles/karn_notebooks_sync`
pushes the notebooks every hour. Access is enforced by `barrins_identity`
through the gate, no longer only stated. It runs on staging identity
until T9's acceptance plan passes; see
[Gated Applications](../security/gated-apps.md). The auth secrets are
handled per ADR-1 and documented in `ops/my-server/secrets/README.md`, as
the last consequence above required.

## ADR-16: Adopt Barrin's Identity as the RS256 JWKS authority

**Context.** ADR-7 (2026-07-25) delayed `barrins_identity` until a second
real consumer with user management exists — until then it stayed a
README/CHANGELOG placeholder while every identity-touching feature used
`barrins_api`'s single `users` table directly. That condition is now met.
**T9** (the Karn Tablets Jupyter Lab workbench,
`karn-jupyter.barrins-codex.org`) must restrict access to
`admin`/`ml_developer` account holders with a live role check, and its
sub-decision 1 (`docs/project/v2.0.0-bump/t9-karn-jupyter-workbench/`)
resolves to option (b): a check against `barrins_identity` rather than a
shared pgAdmin-style password. Option (a) was explicitly the fallback
"unless Jupyter is the second consumer that finally justifies
`barrins_identity`"; a `barrins_api`-JWT variant was built and reverted on
2026-08-15 as incorrect cross-app coupling. Separately, a full service
(RS256 + JWKS, service accounts, and the account-lifecycle surface a login
UI needs) is already implemented on `feat/barrins-identity` and
`claude/barrins-identity-lifecycle-settings-4g2lyh` (~296 tests).

**Alternatives considered.**

1. Keep waiting — gate T9 with option (a) so no second consumer is
   declared, and revisit `barrins_identity` later.
2. Recognize T9 as ADR-7's trigger and adopt the already-built service as
   the ecosystem's RS256 + JWKS identity and service-account authority,
   with the `barrins_api` cutover as a separate, later, gated phase.
3. Extract `barrins_api`'s HS256 auth into a shared library instead of a
   standalone service.

**Trade-offs.** Option 1 leaves a shared-password gate on production
tooling indefinitely and defers the identity work with no new information
gained — the "wait for a real consumer to design against" rationale no
longer applies once T9 is that consumer. Option 3 is the
forge-vs-verify anti-pattern ADR-7's own reasoning and
`auth_roles.md`'s backlog already call out — any holder of a shared HS256
secret can mint tokens, and rotation needs a lockstep redeploy of every
service. Option 2 is what ADR-7 itself prescribed once the delay
condition held; the only genuinely risky part, migrating
`barrins_api`'s live `users` table, is independently deferrable and
stays gated on a user-confirmed maintenance window.

**Decision.** Option 2, per the user (2026-08-29). `barrins_identity` is
adopted now as the shared RS256 + JWKS identity and service-account
authority, and is a prerequisite for T9. It signs with an RSA private key
and serves the public key at `/.well-known/jwks.json`; every consumer
verifies locally against a cached key — no shared secret, no per-request
introspection. It is **not** a full OAuth 2.0 / OIDC provider (no
authorization-code flow, no third-party client registration), which is
why the "Future Architecture Proposal" previously on
`docs/content/back/barrins_identity/platform.md` is superseded rather than
implemented. `barrins_api` keeps its own local auth until the Phase-9
cutover ([platform.md §10](../../back/barrins_identity/platform.md#10-cutover)),
run only in a user-confirmed maintenance window. ADR-7's
"no interim per-app user tables" condition still holds and is now easier
to satisfy — there is still only one `users` table to move.

**Consequences.**

- ADR-7's delay is lifted (its trigger fired); its
  no-divergent-tables principle stands, and ADR-7 carries an Update note
  pointing here.
- `ts_teams`/`ts_team_members` (ADR-8) stay interim in `barrins_api`,
  with the same eventual transfer target; user roles become
  `barrins_identity`'s concept only once the cutover lands, not before.
- Executes [ADR-3](#adr-3-production-email-uses-a-transactional-provider-not-self-hosted)
  for `barrins_identity`: production email verification is mandatory
  (`REQUIRE_EMAIL_VERIFICATION=true`) via Brevo's SMTP relay with
  `barrins-codex.org` domain authentication and an OVH redirection for
  `identity@barrins-codex.org` — step-by-step in
  [Identity Deployment](../deployment/identity.md#email-verification-mandatory-production-setup-brevo).
- Documentation lands ahead of the merge: the rewritten
  `back/barrins_identity/{platform,integration,tests}.md`, the new
  `front/goblin_guide/` pages, and `ops/deployment/identity.md` each
  carry a status marker saying they describe a service built on feature
  branches, not yet on the `proj/v2.0.0-bump` release line.
- T9's sub-decision 1 (its auth-enforcement fork) is settled to option
  (b) — a live role check against `barrins_identity` — and recorded in
  the T9 tracker (2026-08-29). This ADR records the dependency; the
  proxy mechanism (nginx `auth_request` vs. sidecar) stays a T9 build
  detail.

**Update (T10, 2026-08-29).** The **service implementation** landed on
`proj/v2.0.0-bump`: `apps/barrins_identity/` and the shared
`libs/identity_client/` verifier were copied over from the two feature
branches (not cherry-picked), reconciled with current monorepo
conventions, and extended with the `username` handle (`Q-03`). Tracked as
`docs/project/v2.0.0-bump/t10-barrins-identity/`. The three phases this
ADR called separable — the `barrins_api` cutover
([platform.md §10](../../back/barrins_identity/platform.md#10-cutover)),
the `ops/my-server/barrins_identity.yml` playbook, and Goblin Guide —
are not built yet, each still gated as described above.

## ADR-17: Shared code lives in a top-level libs/ directory

**Context.** ADR-16 adopts `barrins_identity` so that every other app
stops re-implementing authentication, which surfaces two more pieces of
shared client-side code: `identity_client` (a Python token-verification
helper — fetch + cache JWKS, a FastAPI dependency validating a token's
`type`/`account_type`/scope) on every backend consumer, and Goblin Guide
(the login / account-management UI) on every frontend. The earlier
`barrins_identity` plan proposed *copying* `identity_client` into each app
directory, and left Goblin Guide's shape open.

This is not the first shared package. **`dc_calendar`** (banlist-period /
rolling-window date logic) is already imported by both `apps/barrins_api`
and `apps/karn_tablets` via `[tool.uv.sources]` path dependencies — but it
lives under `apps/`, next to deployable applications, even though it is
neither deployed nor an application. There is no established home for a
shared library, so each new one improvises.

**Alternatives considered.**

1. Keep improvising — `dc_calendar` stays under `apps/`, `identity_client`
   is copied per consumer, Goblin Guide is a standalone-only app (or a
   copy-pasted widget).
2. Establish a top-level `libs/` directory for shared, non-deployable
   packages. `apps/dc_calendar/` moves to `libs/dc_calendar/`;
   `identity_client` is created as `libs/identity_client/`; Goblin Guide
   ships as a shared frontend library each frontend mounts, plus a thin
   standalone shell for `goblin.barrins-codex.org` and the T9 proxy login
   page.
3. A hybrid — `libs/` for the frontend library, but copy-per-app for
   `identity_client` because backends deploy independently.

**Trade-offs.** Option 1's duplication is exactly what adopting
`barrins_identity` exists to remove — a token-format fix would have to be
applied N times, and drift is silent until a consumer breaks — and it
leaves `dc_calendar` in the wrong place, so `apps/` no longer means "a
deployable application." The independent-deploy argument for copy-per-app
(option 3) does not bite: Constitution §26.1 independence is about
playbooks and services not restarting each other, not about pinning a
shared helper to an old version — and every consumer *should* run the same
token-verification logic. A shared verification helper does not
reintroduce a shared *secret*; RS256/JWKS trust is unchanged. The shared
frontend library needs one boundary: routing and the query client stay
the host app's, provided as peer dependencies.

**Decision.** Option 2, per the user (2026-08-29). A top-level `libs/`
directory holds shared packages that are imported, never deployed:

- **`libs/dc_calendar/`** — moved from `apps/dc_calendar/`. The package
  name is unchanged, so no import changes; the `[tool.uv.sources]` path
  in `apps/barrins_api/pyproject.toml` and `apps/karn_tablets/pyproject.toml`
  (`../dc_calendar` → `../../libs/dc_calendar`), their `[tool.ty]`
  `extra-paths`, both `uv.lock` files, and the `apps/dc_calendar/**` CI
  path filter update with it. Its own commit, with both consumer test
  suites re-run.
- **`libs/identity_client/`** — created by the `barrins_api` cutover
  ([platform.md §10](../../back/barrins_identity/platform.md#10-cutover)),
  under `libs/`, not `apps/barrins_api/identity_client/`.
- **Goblin Guide** — a shared frontend library (React 19 + TS + Tailwind +
  shadcn/ui, Vite library mode; React Router + TanStack Query as peer
  deps) consumed by `tamiyo_scroll`, `tolaria_news` and future frontends,
  plus a thin standalone shell app.

`apps/` from now on means "a deployable application (or its playbook's
target)"; `libs/` means "a package other things import."

**Consequences.**

- Closes `barrins_identity` platform.md `Q-01` (packaging) and the Goblin
  Guide bootstrap `G-01`/`G-02`/`G-04` shape questions.
- `dc_calendar` moves to `libs/dc_calendar/` as a standalone follow-up
  commit — mechanical (path strings + lock files + CI filter), but it
  changes build config for two apps so it is verified on its own, not
  folded into a docs change.
- `docs/hooks/sync_readmes.py` globs `apps/*` for README→docs sync;
  `libs/*` packages get a docs page only if one is wanted (none today —
  `dc_calendar` has no docs page).
- `apps/goblin_guide/` becomes (or contains) the shared library plus the
  shell; its docs describe that shape.
- `username` is added to the `User` model to match Constitution §13.2
  (email-only was a gap, not a decision). **Done on T10**: `VARCHAR(64)`
  UNIQUE NOT NULL INDEX (migration `f6a7b8c9d0e1`), required in
  `UserSignup` / `UserCreate`, echoed in `UserRead`, anonymized on
  soft-delete. Whether login accepts the handle as well as the email
  stays open (platform.md `Q-05`) — T10 kept `email` as the sole
  credential.
- **T10 (2026-08-29)**: `libs/identity_client/` is built (per the "created
  by the cutover" note above, brought forward so the package is testable
  now) — `JWKSCache` + `verify_token` + `make_verify_dependency`, 100%
  covered, not yet consumed. `dc_calendar` had already moved to
  `libs/dc_calendar/` (commit `19086dff`).
- **T11 (2026-08-29)**: the Goblin Guide shape lands — `libs/goblin_guide/`
  (`@barrins/goblin-guide`, Vite library mode: ES + `.d.ts`, `react` /
  `react-dom` / `@tanstack/react-query` externalized as peers) and
  `apps/goblin_guide/` (the standalone shell, consuming the library as a
  `file:../../libs/goblin_guide` path dependency). Only the login slice
  (bootstrap `G-03` step 1) is built. The shell's `vite.config.ts` needs
  `resolve.dedupe` for `react` & co. because the path dependency is
  symlinked with its own `node_modules`. A dedicated `goblin_guide` CI
  job (library then shell) is wired into `ci-required`.
- **T12 (2026-08-30)**: the signup + email-verification slice
  (bootstrap `G-03` step 2) lands in the same two packages —
  `SignupScreen` + `VerifyEmailScreen` and `useSignup` /
  `useVerifyEmail` / `useResendVerification` over `POST /auth/signup`,
  `/signup/verify`, `/signup/resend`, plus `/signup` + `/verify-email`
  routes in the shell. No CI or packaging change — the existing
  `goblin_guide` job and paths filter already cover it.
- **T13 (2026-08-30)**: the password-reset slice (bootstrap `G-03`
  step 3) lands in the same two packages — `ForgotPasswordScreen` +
  `ResetPasswordScreen` and `usePasswordResetRequest` /
  `usePasswordResetConfirm` over `POST /auth/password-reset/request`,
  `/password-reset/confirm`, plus `/forgot-password` + `/reset-password`
  routes in the shell. The password-rule checklist and the digit-masked
  code field were extracted into shared components (`PasswordRules`,
  `CodeField`) on their third use, and `SignupScreen` /
  `VerifyEmailScreen` refactored onto them. Still no CI or packaging
  change.
- **T14 (2026-08-30)**: the account-settings + delete slice (bootstrap
  `G-03` step 4) lands in the same two packages — `AccountScreen` and
  `useUpdateAccount` / `useVerifyEmailChange` / `useResendEmailChange` /
  `useDeleteAccount` over `PATCH /users/me`,
  `/users/me/email-change/verify` + `/resend`, `DELETE /users/me`. The
  shell mounts `AccountScreen` at `/` (replacing the read-only card) and
  adds a `/confirm-email-change` deep-link route behind `RequireAuth`
  (`RequireAuth` now carries a `?next=` return path). One new token,
  `--gg-danger`, plus `.gg-button-danger` — the only styling additions
  beyond the account-screen layout classes. Authenticated password
  change is out of scope: the identity service exposes no endpoint for
  it (integration.md §4.4); users go through the password-reset flow.
  Still no CI or packaging change.
- **T15 (2026-08-30)**: the admin service-account slice (bootstrap
  `G-03` step 5 / `G-04`) lands in the same two packages —
  `ServiceAccountsScreen` and `useServiceAccounts` /
  `useCreateServiceAccount` / `useRevokeServiceAccount` over
  `GET`/`POST /service-accounts` and `/service-accounts/{client_id}/revoke`
  (integration.md §4.6). The screen is a `useCurrentUser()` gate: an
  `admin` principal gets list + create + revoke; anyone else gets an
  access panel. The shell extracts the header/frame into `ShellFrame`
  (shared by the account and service-account routes, the latter carrying
  an admin-only nav toggle) and mounts the screen at `/service-accounts`
  behind `RequireAuth`. New styling: the tag-input, credential-field and
  service-account list/status classes — no new token. `POST
  /service-token` is deliberately not surfaced (machine-to-machine
  credential exchange, not an admin action). Still no CI or packaging
  change — this completes `G-03`.
- Still open: `apps/tolaria_news`' own scope and timeline (`Q-02`),
  blocked on its frontend spec, not on this decision.

## ADR-18: barrins_identity issues the refresh token as an HttpOnly cookie

**Context.** Goblin Guide (ADR-17) needs persistent sessions — a user who
closes the tab should stay logged in. The T11–T15 slices ship the SPA
holding both tokens in an in-memory store (`createMemoryTokenStore()`),
so today the user re-logs-in on every tab close. A refresh token in
`localStorage` would persist but is readable by any XSS. The 2026-08-30
rollout plan locked "a dedicated auth BFF app holding the refresh token
in an `HttpOnly` cookie; the SPA only handles short-lived access tokens."
On 2026-08-31, as that BFF (`apps/goblin_guide_bff`) came up for
implementation, the question was reopened: does the cookie logic need its
own deployable?

The BFF as specified is a ~3-endpoint FastAPI proxy (`/auth/token`,
`/auth/refresh`, `/auth/logout`) that forwards to `barrins_identity` and
translates the refresh token to and from a cookie. Every *other* Goblin
Guide flow — signup, email verification, password reset, account
settings, delete, service accounts — already calls `barrins_identity`
directly from the browser; identity is a first-party, browser-facing
service and its `ALLOWED_ORIGINS` already lists the SPA origin.

**Alternatives considered.**

1. In-memory only (status quo) — re-login on tab close. No new surface,
   but it does not meet the persistence requirement.
2. Refresh token in `localStorage` — persists, zero backend change, but
   readable by any injected script (XSS); rejected on §23.2 grounds.
3. Dedicated BFF app (`apps/goblin_guide_bff`) — the refresh token never
   reaches the browser, but it is a whole new deployable (systemd unit,
   playbook, CI job, `.env`, port) whose only job is a cookie translation
   in front of a service the SPA already talks to directly.
4. Identity-native cookie — `barrins_identity` sets and reads the
   `HttpOnly` refresh cookie itself on `/auth/token` / `/auth/refresh` /
   `/auth/logout`, opt-in per request so existing consumers are
   unaffected.

**Trade-offs.** Option 3's isolation benefit is thin here: the SPA is
already a first-party caller of identity for six other flows, so "don't
expose identity to the browser" is not a property this system has or
wants. The BFF adds a second network hop, a second thing to deploy and
keep in lockstep with identity's auth contract, and a second CI job —
real operational weight for a translation layer. Option 4 keeps the
refresh token equally out of JS (`HttpOnly` either way) with no new
deployable; the cost is that identity gains a browser-shaped concern
(cookies, CORS credentials) in its auth routes, and the SPA↔identity
calls are cross-site (SPA on `goblin{,-staging}.barrins-codex.org`,
identity on `identity{,-staging}.barrins-codex.org`), so the cookie must
be `SameSite=None; Secure` and identity must return
`Access-Control-Allow-Credentials: true` for the exact SPA origin (never
`*`, §33). `SameSite=None` is broadly supported and, combined with
`Secure` + `HttpOnly` + a strict origin allow-list, does not materially
widen CSRF exposure on an endpoint that already requires credentials.
Backward compatibility is preserved by making the cookie behavior
opt-in (a request header) so `barrins_api` and other token consumers keep
receiving the refresh token in the JSON body (§4.4).

The same-site alternative — serve the SPA under
`identity{,-staging}.barrins-codex.org/app` so the cookie can be
`SameSite=Lax` — was set aside: it couples the SPA's deployment to
identity's vhost, muddies "one app, one playbook" (§26.1), and
complicates independent frontend releases (§27.2).

**Decision.** Option 4, per the user (2026-08-31). This **supersedes the
2026-08-30 "dedicated auth BFF app" decision.** `barrins_identity` gains
an opt-in cookie mode:

- `POST /api/v1/auth/token`, `/auth/refresh`, `/auth/logout` accept an
  opt-in signal (an `X-Client: web` header — final form settled when the
  mode is built). With it:
  - `token` sets `refresh_token` as
    `HttpOnly; Secure; SameSite=None; Domain=<REFRESH_COOKIE_DOMAIN>;
    Path=/api/v1/auth` and omits `refresh_token` from the response body.
  - `refresh` reads the cookie, rotates it, returns a new access token.
  - `logout` clears the cookie.
- Without the opt-in signal the endpoints behave exactly as today
  (refresh token in the body).
- New config: `REFRESH_COOKIE_ENABLED` (default `false`),
  `REFRESH_COOKIE_DOMAIN`, `REFRESH_COOKIE_SAMESITE` (default `none`). The
  CORS side needs nothing new — `app/main.py` already wires
  `CORSMiddleware` with `allow_credentials=True` against the concrete
  `ALLOWED_ORIGINS`, so `Access-Control-Allow-Credentials: true` is
  already echoed for an allowed origin.
- No `apps/goblin_guide_bff`. No new CI job — the existing `identity` job
  covers it.

**Consequences.**

- Rollout runbook Phase 3 becomes "add cookie mode to `barrins_identity`",
  not "build a BFF"; Phase 5 deploys only the SPA
  (`ops/my-server/goblin_guide.yml` carries no backend role).
- `libs/goblin_guide` gains a "cookie mode": auth calls go to
  `VITE_IDENTITY_SERVICE_URL` with `credentials: 'include'` and the
  opt-in header, and no refresh-token store. `createMemoryTokenStore()`
  stays the default for hosts not in cookie mode.
- Operators set `REFRESH_COOKIE_*` in
  `secrets/barrins_identity/{staging,production}.env`, confirm the Goblin
  origin is in `ALLOWED_ORIGINS`, then redeploy identity via
  `barrins_identity.yml` — its own playbook (§26.1).
- Tamiyo Scroll and Tolaria News can opt into the same cookie mode later
  once their origin is allow-listed; no per-app BFF (rollout Phase 7).
- The token endpoints are now CORS-credentialed for browser origins; the
  allow-list must stay exact (§33) and is Agent 3's to verify per
  environment.

---

## ADR-19: barrins_identity owns the cross-app directory

**Context.** Goblin Guide gets a launcher screen listing the Barrin's
applications a user can reach — some public, some members-only, some
gated on role (Karn Tablets needs `ml_developer`+). "Which apps can this
user open" is an authorization decision, so by constitution §4.1 it
cannot live in the SPA. It needs a home.

**Alternatives.**

1. Hard-code the list + the access rules in each frontend. Rejected:
   duplicates an authorization rule across apps (§4.2), and every policy
   change is a redeploy of every SPA.
2. A static JSON asset served by the reverse proxy. Rejected: still no
   per-user `access` computation; drifts from the real role model.
3. A table in `barrins_api`. Rejected: `barrins_api` is not the identity
   authority (ADR-16) and Goblin Guide must not couple to a Tamiyo-Scroll
   BFF (rollout Phase 7 note).
4. **A table in `barrins_identity` + one endpoint that returns the list
   with a backend-computed `access` state per caller.** Chosen.

**Decision.**

- New table `applications` (`key`, `name`, `description`, `url`,
  `logo_svg`, `needs_authentication`, `is_role_restricted`, `min_role`,
  `sort_order`, `is_active`, timestamps). A CHECK enforces
  `is_role_restricted ⇒ min_role IS NOT NULL AND needs_authentication`.
  Seeded by the migration; no runtime write path yet (admins edit rows
  directly — a management UI is out of scope).
- `GET /api/v1/applications` — **optional** bearer. Returns every active
  app ordered by `sort_order`, each as
  `{ key, name, description, url, logo_svg, access, min_role }`. The
  backend computes `access ∈ {open, login_required, role_denied}`:
  public → always `open`; members-only → `open` if signed in else
  `login_required`; role-gated → `open` at/above `min_role`,
  `role_denied` below, `login_required` if anonymous. A supplied-but-
  invalid token still `401`s (lets the SPA silent-refresh); only a wholly
  absent credential is treated as anonymous.
- The endpoint does **not** drop the caller's current app — a host SPA
  filters its own `key` (`currentAppKey`), because "which app am I
  embedded in" is the only piece the backend can't know.
- **Logos live in the DB as inline SVG** (`logo_svg`), not duplicated
  frontend asset files (revises the 2026-08-31 "duplicate the logos"
  note). The SPA renders each as an `<img>` `data:` URI — an
  `<img>`-loaded SVG can't run scripts or fetch, so the markup can't XSS
  the launcher even though it bypasses React escaping. One source of
  truth, no cross-origin image fetch, no asset-pipeline coupling between
  apps.

**Consequences.**

- `libs/goblin_guide` gains `useApplications()` +
  `<ApplicationsScreen currentAppKey>` (groups by `access`, renders
  cards). The `goblin_guide` shell renders it as the **second column of
  the home page**, beside the account screen (user, 2026-08-31) — no
  separate route.
- Policy changes (add an app, raise a `min_role`) are a row edit +
  nothing else — no redeploy of any SPA.
- Ships with rollout Phase 4bis, before the Phase 5 deploy, so the
  directory lands in the same release as cookie mode.
- Seed list: `goblin_guide`, `tamiyo_scroll` (members), `tolaria_news`
  (public), `karn_jupyter` (`ml_developer`+). `docs` is deliberately not
  listed (user, 2026-08-31).

## ADR-20: `barrins_api` trusts `barrins_identity` JWKS, drops its `users` table

**Context.** ADR-16 adopted `barrins_identity` as the RS256 + JWKS
authority and named the `barrins_api` cutover as "a separate, later,
gated phase". ADR-7's placeholder era left `barrins_api` owning the
single `users` table every identity-touching feature read directly:
HS256 tokens minted in `app/core/security.py`, a `/auth` router doing
login / signup / email-verification, `ForeignKey("users.id")` on twelve
Tamiyo Scroll domain tables, and an admin "total accounts" metric.
`barrins_identity` has since run clean on staging (Phases 1–6), Goblin
Guide is mounted, and `libs/identity_client` (ADR-17) provides the shared
JWKS verifier. This ADR closes the cutover for `tamiyo_scroll` (rollout
Phases 7 and 8, merged — a Tamiyo access token is the `Bearer` on every
`barrins_api` data call, so the frontend swap and the backend cutover
cannot ship apart). `tolaria_news` is out of scope (it has no auth today
— `Q-02` stays open).

**Alternatives considered.**

1. Keep `barrins_api` issuing its own HS256 tokens and only *also*
   accept identity RS256 tokens (dual verify) indefinitely.
2. Keep the local `users` table as a read-through cache of identity,
   synced on login.
3. **Verify identity JWTs locally via `libs/identity_client`, delete the
   local `users` table, and treat every `user_id` / `owner_id` column as
   an opaque identity reference.** Chosen.

**Trade-offs.** Option 1 leaves two token formats, two secrets, and two
revocation models in one service forever, and never lets the `users`
table go. Option 2 reintroduces a sync path and a "user might not be
cached yet" failure mode — exactly the coupling ADR-16 set out to
remove. Option 3 needs a one-time data migration and a batch
label-lookup endpoint (team rosters still need *other* users' display
names, which the caller's own token does not carry), but afterwards
`barrins_api` holds no identity state at all.

**Decision.**

- `app/dependencies/auth.py` verifies the `Bearer` locally against
  identity's JWKS (`libs/identity_client`, one process-wide `JWKSCache`).
  `AuthenticatedUser {id: UUID, role: str, email: str | None}` is built
  from the verified claims — `.id` stays a `UUID` so the ~60 call sites
  are untouched. `service_auth.py`'s admin-JWT fallbacks verify the same
  way. Role ordering moves to `app/core/roles.py` (a plain `StrEnum`),
  renaming `placeholder` → `moderator` to match identity's `role` claim.
- The local auth surface is deleted: `app/api/general/auth.py`,
  `app/core/security.py`, `app/schemas/auth.py`, `app/models/user.py`,
  `app/models/email_verification.py`, `scripts/create_admin.py`.
- Alembic `d9e1a2c3b4f5` drops the twelve `ForeignKey("users.id")`
  constraints, `auth_email_verifications`, `users`, and the `userrole`
  enum. The `owner_id` / `user_id` / `author_id` / `flagged_by` columns
  stay as plain `UUID` — **FK-less opaque references** to identity user
  ids. `barrins_api` never enumerates, counts, or "checks existence" of
  users: `resolve_owner` treats `owner_id` purely as a key into
  `ts_user_settings` (unknown id ⇒ 403 "does not share", never 404).
- Other users' display labels come from a new identity endpoint
  `POST /api/v1/users/lookup` (service token, scope
  `identity:users:read`, returns `{id, username, display_name}` — no
  email), consumed by `app/services/identity_directory.py` with a
  service-token acquisition + a ~5-minute in-process TTL cache, degrading
  to a generic placeholder when no service-account credentials are
  configured. Team rosters drop the email column
  (`ResponseTeamMember.email` → `username`).
- The admin "total accounts" metric is removed from `barrins_api`
  aggregates + timeseries and from Tamiyo's `AdminMetricsPage` (its data
  source is gone). Restore later via a `barrins_identity` admin count
  endpoint — decks / matches / sessions metrics are unaffected.
- `scripts/migrate_users_to_identity.py` copies `users` rows into
  identity's database in one `target_engine.begin()` transaction,
  UUID-preserving; on an email already present in identity it inserts
  nothing and only raises that row's `role` to the higher of the two;
  it synthesises the required unique `username` from the email local
  part and writes every synthesised / suffixed handle to a `--report`
  file. CI-tested against two throwaway databases. The live production
  run is an operator step inside a maintenance window
  ([identity-cutover runbook](../deployment/identity-cutover.md)).

**Consequences.**

- `barrins_api` authenticates purely via identity JWKS; one token
  format, one authority, one revocation model in the ecosystem.
- `pyproject.toml` drops `python-jose` + `argon2-cffi`, adds `pyjwt`,
  `respx` (test), and the `identity-client` path dep. `config/base.py`
  drops `secret_key` / `algorithm` / token-TTL fields and adds
  `identity_service_url`, `identity_jwks_cache_ttl_seconds`,
  `identity_service_client_id` / `_secret`. Deploy config swaps
  `SECRET_KEY` → `IDENTITY_SERVICE_URL` (+ the service-account pair).
- A stateless verifier does not re-check `tkv`; revocation bites at the
  access-token TTL (10 min), matching every other JWKS consumer
  (integration.md §3). Acceptable for `barrins_api`'s data routes.
- `tolaria_news` still runs unauthenticated; when it grows auth it
  becomes the second JWKS consumer with no further `barrins_api` change.

## ADR-21: Goblin Guide SSO (code handoff, session return for SPAs)

**Context.** T9 (`docs/project/v2.0.0-bump/t9-karn-jupyter-workbench/`)
resolved on 2026-08-29 that the Karn Tablets JupyterLab workbench at
`karn-jupyter.barrins-codex.org` is gated by a live role check against
`barrins_identity`, applied by a reverse proxy in front of an app with no
auth of its own (`back/barrins_identity/integration.md` §8.8).
§8.8 assumes "the proxy holds the user's token (from a Goblin Guide
login)" but never says how the token gets there, and today it can't:

- the user **access** token lives only in the Goblin Guide SPA's memory;
- the **refresh** token is an `HttpOnly` cookie that is host-only to
  `identity[-staging].barrins-codex.org` and path-scoped to
  `/api/v1/auth` (`apps/barrins_identity/app/core/cookies.py`, ADR-18).

So a browser sends nothing a proxy on `karn-jupyter.barrins-codex.org`
could verify. Meanwhile the *access rule* already exists, once, in
identity: the `applications` row `karn_jupyter`
(`is_role_restricted=True`, `min_role=ml_developer`, seeded by migration
`a7b8c9d0e1f2`, ADR-19), evaluated by
`app/services/applications.py::compute_access` — the same function that
drives the Goblin Guide launcher's `open` / `role_denied` /
`login_required` card states. Access is confirmed as
`ml_developer` (level 3) and above (2026-12-05), matching ADR-15.

**Alternatives considered — how the token reaches the gated subdomain.**

1. **The gate shows its own login form**, posts the credentials to
   identity's `POST /auth/token` server-side, and keeps the resulting
   tokens in its own host-only cookie.
2. **Widen identity's refresh cookie** to `Domain=.barrins-codex.org`
   (and a path every subdomain receives), so the gate can read it.
3. **One-time-code handoff via Goblin Guide**: the gate sends the
   browser to Goblin Guide, which (after its normal login) asks identity
   for a short-lived, single-use code bound to the application, and
   identity redirects back to that application's pre-registered callback,
   where the gate redeems the code server-to-server. **Chosen.**
4. **pgAdmin model**: Jupyter's own shared token, handed out
   out-of-band. Already rejected by T9 sub-decision 1 (2026-08-29).
5. **A full OAuth 2.0 / OIDC provider** inside identity, built on a
   third-party library.

**Alternatives considered — where the per-request role rule is
enforced.**

- (a) The gate receives an ordinary user access token and compares
  `role >= ml_developer` itself.
- (b) **Identity issues a token scoped to the application (`aud=<app
  key>`) only while `compute_access(app, user) == open`, and re-checks
  that on every renewal; the gate only verifies signature, type and
  audience.** Chosen.

**Trade-offs.** Option 1 duplicates the login form (and password
handling) on a second domain — the exact thing identity / Goblin Guide
exist to centralize (§13.1, ADR-16), and a phishing-shaped pattern to
teach users. Option 2 changes the security properties of the refresh
cookie (a 7-day credential sent to *every* subdomain, including any
future app compromised or misconfigured); per §10.6 that needs Agent 3 +
Agent 0 sign-off and it was refused outright by the user. Option 4 was
already refused. Option 5 is the textbook answer but adds a dependency
(§22) and a generic surface (client registration, consent, scopes,
proof-key binding, discovery) far beyond one first-party consumer
(§39/§48). Option 3
is a narrow subset of the OAuth authorization-code flow with exactly one
login UI, no new dependency, and a strictly additive identity contract
(§4.4) — at the cost of building and testing that subset ourselves.

For the rule: (a) copies `min_role` into the gate's configuration — two
places to change, the §4.2 duplication the constitution forbids. (b)
keeps the rule only in the `applications` row; changing who may open
the workbench is a data change in identity, with no redeploy of the
gate. (b) costs one new token type in identity and an optional audience
parameter in `libs/identity_client`.

**Decision.** Option 3 with rule placement (b).

*`barrins_identity` (Agent 6):*

- `applications` gains `sso_redirect_uri` (nullable `String(255)`).
  Only an application with it set can use the handoff; the redirect is
  built by identity from this column, never from a client-supplied URL
  (exact match, no open redirect). Data migration sets `karn_jupyter`'s
  to `https://karn-jupyter.barrins-codex.org/_gate/callback`.
- New table `sso_handoff_codes`: `id`, `code_hash` (SHA-256 of a random
  32-byte value from Python's `secrets` module — the raw code is never stored),
  `user_id` → `users.id`, `application_id` → `applications.id`,
  `expires_at` (issue + 60 s), `consumed_at` (nullable), `created_at`.
- `POST /api/v1/sso/authorize` — user `Bearer` access token. Body
  `{application_key, state}`. `404` if the app is unknown, inactive or
  has no `sso_redirect_uri`; `403` if `compute_access` is not `open`.
  Otherwise stores a code and returns `{redirect_url}` =
  `sso_redirect_uri?code=…&state=…` (`state` echoed verbatim, opaque to
  identity).
- `POST /api/v1/sso/token` — **service** token carrying the scope
  `identity:sso:exchange:<application_key>`. Body `{code}`. Consumes the
  code atomically (`UPDATE … SET consumed_at = now() WHERE code_hash = …
  AND consumed_at IS NULL AND expires_at > now() RETURNING …`), checks
  that the code's application matches the caller's scope, re-runs
  `compute_access` on the user's *current* row (and `is_active`), then
  returns an **app session token**. Any failure is a uniform `401`
  (no oracle on why a code is bad); a scope/application mismatch is `403`.
- App session token: RS256, same JWKS key as every other token, claims
  `sub`, `role`, `tkv`, `aud=<application_key>`, `type="app_session"`,
  `account_type="user"`, `auth_time` (time of the Goblin Guide hop,
  carried unchanged across renewals), `iat`, `exp`. Absolute lifetime:
  `auth_time + REFRESH_TOKEN_EXPIRE_DAYS` — past that a new handoff is
  required (silent if the Goblin Guide session is still alive).
- `POST /api/v1/sso/refresh` — same service scope. Body
  `{session_token}`. Verifies it, then re-checks `tkv ==
  user.token_version`, `is_active`, and `compute_access == open`;
  returns a rotated token (new `iat`, same `auth_time`) or `401` / `403`.
- Existing user tokens, routes and cookies are unchanged.

*`libs/identity_client` (Agent 6):*

- `verify_token` gains `expected_audience: str | None = None`, passed to
  `jwt.decode(audience=…)`. Default behavior is unchanged. Existing
  consumers (`barrins_api`) reject an app session token twice over:
  `type` mismatch, and PyJWT refusing a token that carries `aud` when no
  audience is expected.

*Goblin Guide (Agent 2):*

- New route `/sso?app=<key>&state=<state>`. Unauthenticated visitors go
  through the existing `/login?next=…` path first. It calls
  `/sso/authorize` and does `window.location.assign(redirect_url)` with
  the URL identity returned — it never assembles a redirect itself. A
  `403` renders a "your account can't open this application" screen. No credential
  form other than Goblin Guide's own. The same route serves phase 2's
  session-return mode (below); which mode applies is decided by
  identity's response, not by Goblin Guide.

*`apps/identity_gate` (new, Agent 6)* — a small, generic FastAPI service
configured per instance by `APPLICATION_KEY`, reusable by any future
app gated per §8.8. It holds the service-account credentials and one
cookie, `gate_session` (the app session token): `HttpOnly`, `Secure`,
`SameSite=Lax`, host-only (no `Domain`), `Path=/`.

- `GET /_gate/login?next=…` — sets a 10-minute `gate_state` cookie
  (random `state` + a same-origin-path-only `next`) and redirects to
  Goblin Guide `/sso`.
- `GET /_gate/callback?code&state` — checks `state` against
  `gate_state`, redeems the code via `/sso/token`, sets `gate_session`,
  clears `gate_state`, redirects to `next` (the code leaves the URL bar).
- `GET /_gate/verify` — nginx `auth_request` target. Verifies
  `gate_session` locally (`expected_token_type="app_session"`,
  `expected_audience=APPLICATION_KEY`). If `now - iat >
  GATE_RECHECK_SECONDS` (default 600, aligned on the 10-minute access
  TTL) it renews through `/sso/refresh` and returns the rotated cookie
  in `Set-Cookie`, which nginx forwards (`auth_request_set` +
  `add_header … always`). Returns `200`, `401` (no/expired/revoked
  session → nginx sends the browser to `/_gate/login`) or `403`
  (role no longer sufficient → static denial page).
- `GET /_gate/logout` — clears `gate_session`, redirects to Goblin Guide.

Implementation notes (2026-12-05, `apps/identity_gate` built; the decision
above is unchanged): the cookies are named `__Host-gate_session` and
`__Host-gate_state` (the `__Host-` prefix stops a sibling
`*.barrins-codex.org` site from planting them; dropped only with
`COOKIE_SECURE=false` for local http); the recheck interval is the
environment variable `RECHECK_SECONDS`; `/_gate/verify` allows with `204`
and answers `503` (nginx: `500`) when identity or its JWKS is unreachable;
nginx's `@login` location proxies to `/_gate/login` with the original path
in `X-Original-URI`, since nginx cannot URL-encode `$request_uri` into
`?next=`. See `apps/identity_gate/README.md`.

*`ops/my-server` (Agent 3)* — `karn_jupyter.yml` + role `karn_jupyter`:
`register_ssl`; JupyterLab in Docker bound to `127.0.0.1`; the gate as a
systemd service bound to `127.0.0.1`; an nginx vhost with `auth_request`
on everything except `/_gate/`, `limit_req` on `/_gate/` (§23.4 — the
login/callback routes are unauthenticated), WebSocket upgrade headers,
and Jupyter's own token injected by nginx as `Authorization: token …`
so Jupyter stays locked even if reached without the gate. The gate's
service account (scope `identity:sso:exchange:karn_jupyter`) is created
through identity's existing service-account admin route.

Superseded 2026-12-05 (runtime shape, user decision while building the
role): JupyterLab does **not** run in Docker. The project ships no
Docker image; every app is synced from GitHub by its playbook and
installed with `uv`. `karn_jupyter` therefore exports `apps/karn_tablets`
and `libs/dc_calendar` from the gate's checkout (same commit, no `.git`)
into `/opt/karn_jupyter`, installs `uv sync --group jupyter` there
(root-owned, read-only for the service) and runs `jupyter lab` as a
`karn_jupyter.service` systemd unit on `127.0.0.1:8888`, under a
dedicated system user, confined by systemd (`ProtectSystem=strict`,
`ProtectHome=yes`, only `/var/lib/karn_jupyter` writable, no
capabilities). Working notebooks live in
`/var/lib/karn_jupyter/notebooks` instead of a bind-mounted directory.
Postgres is reached over `127.0.0.1`, with a `pg_hba.conf` block limiting
`karn_jupyter_ro` to its one database. Accepted consequence: notebooks
can reach the host's other loopback services (they hold no credential
for them). See `ops/my-server/roles/karn_jupyter/README.md`.

*Notebook retrieval (decided 2026-12-05):*

- Working notebooks live in a **host directory bind-mounted** into the
  container (`/home/<user>/karn_jupyter/notebooks`), not a named Docker
  volume, so the host can read them without entering the container.
- A host-side `karn_notebooks_sync` systemd service (`Type=oneshot`)
  copies the `*.ipynb` / `*.py` / `*.md` files into a separate git
  checkout, **clears every cell output and execution count in the copy**
  (a short standard-library Python script, no extra package —
  §22), commits only when something changed, and pushes to a dedicated
  private repository (`Spigushe/karn-notebooks`, §26.5). The notebooks
  on the server keep their outputs; only the pushed copy is stripped.
  Data files and `.ipynb_checkpoints` are never synced.
- A `.timer` runs it **every hour**. It can also be run on demand:
  `sudo systemctl start karn_notebooks_sync.service` on the host, or
  `ansible-playbook karn_jupyter.yml --tags notebooks-sync`. And
  `karn_jupyter.yml` runs it as its **first task, before touching the
  container**, so every version bump or redeploy is preceded by a
  sync.
- Push uses a **deploy key scoped to that one repository**, stored on
  the host outside the bind-mounted directory, never visible from the
  container (the container is shared by every authorized user). It is a
  secret per ADR-1.
- The sync is **one-way** (server → repository). Bringing a notebook
  back to the server goes through JupyterLab's upload. A rejected push
  fails the unit, visible in `systemctl status` / `journalctl`, like
  the other scheduled jobs (ADR-15).

*Phase 2 — Tamiyo Scroll moves its login to Goblin Guide (requested and
accepted 2026-12-05; its own `proj/tamiyo-sso` branch after T9 ships).*
Tamiyo Scroll is a browser SPA that already holds a normal user access
token (it is the `Bearer` on every `barrins_api` call, ADR-20) and
already restores its session from identity's refresh cookie in cookie
mode (`IDENTITY_COOKIE_MODE = true`, ADR-18). That cookie lives on the
identity host, so a login performed in Goblin Guide is already visible
to Tamiyo's bootstrap refresh — `tamiyo` and `identity` are same-site
subdomains of `barrins-codex.org`. What is *not* single-sign-on today is
the UI: Tamiyo renders the shared `<LoginScreen>` on its own origin and
keeps its own signup / forgot-password / reset / verify-email routes.
Phase 2 therefore needs **no code handoff and no app session token**:

- `/sso/authorize` gains a second, *session-return* mode for an
  application whose row has `sso_redirect_uri` unset and a new
  `sso_mode = "session"` (column added with phase 2, not now): it only
  checks `compute_access` and returns `{redirect_url}` = the app's
  registered `url` + an optional same-origin `next` path. No code is
  stored.
- Tamiyo's `/login`, `/signup`, `/forgot-password`, `/reset-password`,
  `/verify-email` become redirects to Goblin Guide
  `/sso?app=tamiyo_scroll&next=<path>` (kept as redirects, not deleted,
  so existing e-mail links and bookmarks keep working — §4.4). On return
  Tamiyo's existing cookie-mode bootstrap restores the session. Tamiyo
  stops importing `<LoginScreen>` and the other auth screens.
- Tamiyo's "Try the demo" entry point (S7) leaves the login page — where
  it goes is an Agent 4 (UX) decision taken in phase 2.
- Identity's `ALLOWED_ORIGINS` must list Tamiyo's origins (already
  required by the ADR-20 cutover — verified, not added, in phase 2).

Phase 2 as built (2026-12-08, `proj/tamiyo-sso`; the decision above is
unchanged):

- `applications.sso_mode` (migration `c9d0e1f2a3b4`): nullable
  `String(16)`, `code` or `session`; null = not reachable through SSO.
  Two CHECK constraints keep it valid and keep `sso_redirect_uri` set
  exactly when the mode is `code`. The migration sets `karn_jupyter` to
  `code` and `tamiyo_scroll` to `session`; it does not touch `url`.
- `url` is per-environment data: the seed carries production origins, so
  staging identity's `tamiyo_scroll` row is set by hand to
  `https://tamiyo-staging.barrins-codex.org` (user decision, 2026-12-08),
  otherwise the session return would send staging users to production.
- `/sso/authorize` takes an optional `next`, and `state` is required only
  in `code` mode (`422` without it). Identity re-validates `next` (same
  rule as the gate's `safe_next`) and falls back to the application's
  root.
- Goblin Guide passes `state` and `next` on as received; a `422` shows
  the incomplete-link screen.
- Tamiyo: "Try the demo" stays where it was, on Tamiyo's own pre-sign-in
  screen at `/`, whose "Log in" now leaves for Goblin Guide (the UX point
  left open above, user decision 2026-12-08). The redirect is silent.
  Logging out returns to `/`, not `/login`. `/verify-email` and
  `/reset-password` forward to Goblin Guide's routes of the same name with
  their query, not to `/sso`, so e-mailed codes still reach a form that
  uses them.

Phase 2's alternatives: keep the embedded
shared `<LoginScreen>` (status quo — no duplicated code but the form
lives on several domains); the session-return redirect above
(chosen 2026-12-05); or the full code handoff with a proof-key binding
(unneeded — Tamiyo can
already talk to identity directly and needs a general user token, not an
app-scoped one).

T9's remaining sub-decisions, confirmed 2026-12-05 on the precedents:
Docker on `127.0.0.1` (pgAdmin); a dedicated `karn_jupyter_ro` Postgres
role with `SELECT` on `bs_*` / `mj_*` / `kt_*`; a `jupyter` dependency
group in `apps/karn_tablets` (no change to the pipeline's runtime
dependencies, ADR-15), with `apps/karn_tablets/notebooks/` holding
only notebooks deliberately curated into the monorepo, while work in
progress lives in `karn-notebooks` (above); a single
instance, validated against identity-staging and then switched to
production identity (T9 acceptance plan).

**Consequences.**

- One login UI for the whole ecosystem stays true; the gated app never
  sees a password or a general-purpose user token.
- Who may open the workbench is changed in one place — the
  `applications` row — and takes effect within `GATE_RECHECK_SECONDS`
  for open sessions, with no gate redeploy. Same ≤10-minute revocation
  latency as every other JWKS consumer (integration.md §3).
- The identity contract grows by three routes, one table, one column and
  one token type, all additive (§4.4). `barrins_api` needs no change.
  `integration.md` §8.8 is rewritten around this flow when the identity
  part ships.
- An already-open Jupyter WebSocket (kernel channel) is authorized at
  its handshake only and survives a revocation until it closes —
  accepted, documented in the T9 acceptance plan.
- The one-time code appears once in the nginx access log of the
  callback; it is single-use and already consumed by then. Tokens never
  appear in URLs or logs.
- Notebooks are backed up off the server at most an hour behind, and
  before every redeploy. Cell outputs are not: rerun a notebook to see
  its results again.
- After phase 2, Goblin Guide is the only origin that renders a
  credential form for first-party apps; `@barrins/goblin-guide`'s auth
  screens stay exported for Goblin Guide itself.
- **Not decided here:** a generic OAuth/OIDC server, third-party
  clients, a consent screen, or Tolaria News (no auth today, `Q-02`;
  when it grows auth it follows phase 2's session-return mode). Phase 2's
  exact UX (demo entry point, wording of the redirect) is left to its own
  branch. No purge job is
  introduced for `sso_handoff_codes` rows; that falls under §51's
  still-open retention question. Gate-side global logout (bumping
  `tkv`) is not added — Goblin Guide's existing logout and identity's
  revocation model apply.
- Supersedes ADR-15's open "technical enforcement mechanism" and its
  "not yet built" consequence once T9 ships.
