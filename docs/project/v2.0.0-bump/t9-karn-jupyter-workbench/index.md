# T9. Karn Tablets Jupyter Lab workbench (`karn-jupyter.barrins-codex.org`)

[← Back to project index](../index.md)

| | | Comment |
| --- | --- | --- |
| **Target** | A new `ops/my-server` role + playbook, a `register_ssl` entry and nginx vhost for `karn-jupyter.barrins-codex.org`, a DNS record, and a Jupyter access secret | / |
| **Initial date** | 2026-08-28 | Split out of T8 |
| **Status** | 🟡 **Design settled (2026-12-05), build in progress** (identity, client, Goblin Guide, gate, ops, notebook sync, DNS and docs done; deployed on staging 2026-12-06; acceptance open) — mechanism and sub-decisions 2–6 recorded in [ADR-21](../../../content/ops/architecture/decisions.md#adr-21-goblin-guide-sso-code-handoff-session-return-for-spas); branch `proj/karn-jupyter`. Originally split out of T8 (2026-08-28) | / |
| **Source** | [ADR-15](../../../content/ops/architecture/decisions.md#adr-15-karn-tablets-observability--job-health-and-jupyter-lab) — the Jupyter Lab half (the run-health half of ADR-15 is closed: folded into D2/F1, no new tracker/endpoint) | / |
| **Dependency** | T6 (done via #106 — real `bs_*`/`kt_*` data to explore), T8 (done — the read-only DB credential and shared-secret patterns to reuse), `auth_roles.md` (`ml_developer`/`admin` roles + the `MlDeveloperUser` alias already exist), **`barrins_identity` scoped/deployed** (sub-decision 1 → option (b), 2026-08-29 — its `role` claim is the access gate); ADR-21 (SSO handoff) | Blocks ADR-21 phase 2 (Tamiyo Scroll login moved to Goblin Guide) |

---

## Context

ADR-15 decided **Option 2**: Jupyter Lab is an ad-hoc *exploration* tool
over Karn Tablets' data — never part of the scheduled clustering job,
which stays the CLI batch pipeline `apps/karn_tablets` already ships (T6,
ADR-13). It is restricted to `admin` and `ml_developer` account holders,
reusing `auth_roles.md`'s existing hierarchy (`MlDeveloperUser` already
covers exactly that pair — `admin ⊃ ml_developer`). No new role is
invented for access.

ADR-15 **explicitly deferred the technical enforcement mechanism** to
this implementation task. Its stated closest precedent is `pgAdmin`
(`ops/my-server`): Docker, bound to `127.0.0.1` only, its own nginx
vhost with a dedicated cert, and the tool's own login as the sole access
gate (credentials handed out only to the right account holders, no
separate allowlist layer).

The T8 deployment (2026-08-28) built `karn_tablets.yml` + the
`karn_tablets` role as a headless daily `systemd`-timer job with **no
inbound HTTP surface**. This item adds the interactive workbench beside
it, without touching that job (Constitution §26.1 — one application, one
playbook).

## Open sub-decisions (all inherited from ADR-15's deferral)

1. **Auth enforcement mechanism. — RESOLVED (2026-08-29): option (b).**
   T9 is the second real consumer ADR-7's delay was waiting for, so
   `barrins_identity` is adopted now
   (`../../../content/ops/architecture/decisions.md`, ADR-16) and this
   workbench's access gate is a **live role check against
   `barrins_identity`** — a proxy (nginx `auth_request` / small sidecar)
   that validates a user token and its `role` claim (≥ `ml_developer`) on
   every request, per the Integration Contract's
   `back/barrins_identity/integration.md` §8.8 pattern. Scoping
   `barrins_identity` is therefore a prerequisite of this item. The
   options as originally framed:
   - (a) **pgAdmin model** — Jupyter's own token/password login, the
     credential shared out-of-band with `admin`/`ml_developer` holders,
     no identity service. Was the low-friction fallback "unless Jupyter
     is the second consumer that finally justifies `barrins_identity`";
     it is.
   - (b) **A live role check against an identity service** *(chosen)*.
     **A `barrins_api`-JWT version was built once (2026-08-15) and
     entirely reverted** as incorrect cross-app coupling to Tamiyo
     Scroll's session — the replacement is built against
     `barrins_identity`, not `barrins_api`.
   - Still a build detail, not a fork: nginx `auth_request` vs. a small
     sidecar for the proxy.
2. **Playbook boundary.** Its own `ops/my-server/karn_jupyter.yml` (the
   `postgresql_pgadmin.yml` pattern — a dedicated playbook for a shared
   piece of infra that other playbooks only reference), vs. folding it
   into `karn_tablets.yml`. §26.1 and the pgAdmin precedent both point
   at a **separate playbook**.
3. **Runtime shape.** JupyterLab in Docker bound to `127.0.0.1` (pgAdmin
   precedent) vs. a `uv` venv + a long-running `systemd` service. Docker
   keeps it isolated and matches pgAdmin.
4. **Database access for notebooks.** Reuse
   `KARN_TABLETS_DATABASE_URL_RO` (already read-only, already scoped to
   `bs_*`/`mj_*` — T8) vs. a distinct read-only credential that *also*
   grants `SELECT` on `kt_*` (the clustering output the pipeline writes
   via the ingest API — notebooks will likely want to read it back).
   The T8 role's `GRANT SELECT ON ALL TABLES` snippet already covers
   `kt_*` in practice; the question is whether Jupyter gets its own
   named role for auditability.
5. **Notebook material.** Does `apps/karn_tablets` gain a `notebooks/`
   directory and a `jupyter` dependency group, or does the Docker image
   `pip install` the published package and keep notebooks in a separate
   location/volume? ADR-15 requires the *pipeline* package to stay
   untouched by this — a dependency group is fine, a hard dependency is
   not.
6. **Environments.** One instance (pgAdmin is single-instance), or a
   staging/production split like `karn_tablets.yml`'s `deploy_env`.
   Exploration tooling probably needs only one.

## Done statement

- `karn-jupyter.barrins-codex.org` resolves, has a valid cert
  (`register_ssl`), and serves a JupyterLab instance reverse-proxied
  through nginx, bound to `127.0.0.1` on the host.
- A new `ops/my-server` role (and, per sub-decision 2, most likely a
  `karn_jupyter.yml` playbook) deploys it, following Constitution §26.1
  — it touches nothing belonging to `barrins_api` / `karn_tablets` /
  the frontends.
- Access is limited to `admin`/`ml_developer` account holders by the
  mechanism chosen in sub-decision 1, documented in the role README and
  `docs/content/ops/security/`.
- The Jupyter access secret is handled per ADR-1 — git-ignored,
  documented in `ops/my-server/secrets/README.md`, a `*.example`
  template committed.
- Notebooks can read `bs_*`/`mj_*`/`kt_*` read-only; they cannot write
  to `barrins_api`'s schema (sub-decision 4).
- `ansible-lint ops/my-server` stays clean (Constitution §26.4).
- Docs: a role page (auto-synced from the README), an entry in
  `docs/content/ops/roles/index.md` + `docs/mkdocs.yml` nav, and a
  deployment note. ADR-15's "Consequences" bullet about the subdomain
  "not yet built" updated once it is.

## Resolution of the open sub-decisions (2026-12-05)

Recorded in
[ADR-21](../../../content/ops/architecture/decisions.md#adr-21-goblin-guide-sso-code-handoff-session-return-for-spas).

- **Access level confirmed:** `ml_developer` (level 3) and above, as
  ADR-15 states. The rule lives **only** in identity's `applications`
  row `karn_jupyter` (`min_role = ml_developer`, already seeded by
  migration `a7b8c9d0e1f2`) — nothing in the gate, nginx or Ansible
  repeats it.
- **Sub-decision 1, mechanism (completes the 2026-08-29 choice):** a
  Goblin Guide **one-time-code handoff**. The gate never shows a login
  form; identity issues an **app session token** (`type="app_session"`,
  `aud="karn_jupyter"`) only while `compute_access` says `open`, and
  re-checks it at each renewal. Widening identity's refresh cookie to
  `.barrins-codex.org` was refused. The gate is a new generic service,
  `apps/identity_gate`, configured by `APPLICATION_KEY`.
- **Sub-decision 2:** separate playbook `ops/my-server/karn_jupyter.yml`.
- **Sub-decision 3:** JupyterLab in Docker, bound to `127.0.0.1`.
  *Superseded 2026-12-05:* no Docker image — the project ships none, every
  app is synced from GitHub and installed with `uv`. JupyterLab runs from
  the `uv` venv as a systemd-confined service under a dedicated user,
  still on `127.0.0.1` (ADR-21, dated note).
- **Sub-decision 4:** a dedicated `karn_jupyter_ro` Postgres role,
  `SELECT` on `bs_*` / `mj_*` / `kt_*`, no `CONNECT` on any other
  database.
- **Sub-decision 5:** a `jupyter` dependency group in
  `apps/karn_tablets`; the pipeline's runtime dependencies do not
  change. `apps/karn_tablets/notebooks/` only holds curated notebooks.
  Work in progress lives on the server in a bind-mounted host directory
  and is pushed **every hour**, **outputs stripped**, to a dedicated
  private repository `Spigushe/karn-notebooks`, by a host-side
  `karn_notebooks_sync` unit. The sync also runs on demand and
  automatically first in every `karn_jupyter.yml` run (so before every
  version bump). One-way, deploy key on the host only (ADR-21,
  "Notebook retrieval").
- **Sub-decision 6:** one instance. It is first wired to
  identity-staging / Goblin Guide staging for acceptance, then switched
  to production identity.

Follow-up planned in ADR-21 phase 2: Tamiyo Scroll moves its login to
Goblin Guide (session-return mode, own `proj/tamiyo-sso` branch, after
this item ships).

## Tasks

Branch: `proj/karn-jupyter` (from `staging`), one commit per task,
promoted to `staging` by a single merge-commit PR (§18.5).

- [x] Decide sub-decision 1 (auth enforcement) — **option (b)**, a live
      role check against `barrins_identity` (2026-08-29, ADR-16).
- [x] Settle the mechanism and sub-decisions 2–6 (2026-12-05, ADR-21).
- [x] **identity** (Agent 6, 2026-12-05): `applications.sso_redirect_uri` +
      `sso_handoff_codes` migration; `POST /sso/authorize`,
      `/sso/token`, `/sso/refresh`; `app_session` token; tests for every
      negative case in A-3 / A-4 below.
      Done: migration `b8c9d0e1f2a3` (upgrade / downgrade / re-upgrade
      and `alembic check` verified), 35 route + 14 token tests, full
      suite 406 passed at 98.24 % coverage; `integration.md` §4.10 / §8.8
      rewritten. A-3.8 (true concurrency) stays a manual case.
- [x] **`libs/identity_client`** (Agent 6, 2026-12-05): optional
      `expected_audience` on `verify_token`, default unchanged; also
      exposes `audience` / `issued_at` on `VerifiedPrincipal` for the
      gate's renewal timing. 32 tests, 100 % coverage; `barrins_api`'s
      Tamiyo Scroll + auth-dependent suites (437 tests) still green.
- [x] **Goblin Guide** (Agent 2, 2026-12-05): `/sso` route + denial
      screen + tests; `ssoAuthorize` / `useSsoAuthorize` in the shared
      `@barrins/goblin-guide` library (lib 112 tests, shell 27 tests,
      Tamiyo Scroll still type-checks).
- [x] **`apps/identity_gate`** (Agent 6, 2026-12-05): `/_gate/login`,
      `/callback`, `/verify`, `/logout`, `/health`; renewal through
      `/sso/refresh`; fail-closed; `__Host-` cookies; `next` also read
      from nginx's `X-Original-URI`; `identity_gate` CI job (ruff,
      bandit, ty, pytest); 80 tests, 100 % coverage (identity mocked).
- [x] **ops** (Agent 3, 2026-12-05): `karn_jupyter.yml`, role
      `karn_jupyter` (JupyterLab as a systemd-confined service from the
      `uv` venv — no Docker, see sub-decision 3; `pg_hba.conf` block for
      `karn_jupyter_ro`; nginx vhost with `auth_request` + `limit_req` +
      WebSocket + Origin check + security headers), the gate deployed by
      `fastapi_backend` (new `fastapi_backend_run_migrations: false`),
      `register_ssl`, secrets (`secrets/karn_jupyter/*.example`,
      `secrets/README.md`), reminders for the gate's service account and
      `karn_jupyter_ro`; `jupyter` dependency group (`jupyterlab`,
      `matplotlib`) and `notebooks/` in `apps/karn_tablets`.
      `ansible-lint ops/my-server` clean; not yet run against the VPS.
- [x] Private repository `Spigushe/karn-notebooks` created, `main`
      initialized with its README (2026-12-05).
- [x] **Notebook sync** (Agent 3): generate the deploy key on the
      host and add it to `karn-notebooks` with write access (user
      action on GitHub); `karn_notebooks_sync` service + hourly timer + the
      output-stripping script; `notebooks-sync` tag; sync as the first
      task of `karn_jupyter.yml`; key documented in
      `secrets/README.md` with a `*.example`.
      *Done 2026-12-06* as the `karn_notebooks_sync` role, first role of
      `karn_jupyter.yml`. The key is generated **on the host** and never
      leaves it, so it has no `*.example`: `secrets/README.md` documents
      that instead, and the first run stops with the public key to add
      on GitHub. Script tests run in the `ops` CI job.
- [x] DNS record `karn-jupyter.barrins-codex.org IN A 146.59.146.57`
      (being created at the registrar, 2026-12-05). *Resolves and serves
      the workbench behind the staging SSO, 2026-12-06* (gate moved to
      port `8041`: `8031` was taken by a service outside the repository).
- [x] Docs: rewrite `integration.md` §8.8 around the handoff, API docs
      for the three `/sso` routes (§21.1), role page + roles index + nav,
      `docs/content/ops/security/` page, ADR-15 "not yet built" closed.
      *Done 2026-12-06:* §4.10 (the three `/sso` routes) already shipped
      with the identity commit; §8.8 aligned with the deployed gate;
      `ops/security/gated-apps.md`; both role pages in the nav and the
      roles index; ADR-15 closed by a dated note.
- [ ] Run the acceptance plan below; attach the evidence; only then
      switch to production identity.

## Acceptance plan (strict)

Rules of the run:

- **Every case is blocking.** One failure stops the run; the fix goes
  through a new commit and the **whole** affected section is replayed,
  not only the failed case.
- Each case records: date, tester, result (✅ / ❌), evidence (the exact
  `curl` command + status line + relevant headers, or a screenshot,
  or a log excerpt). No ✅ without evidence.
- **Run 1 — staging wiring:** gate pointed at identity-staging and
  Goblin Guide staging, all sections A to I.
- **Run 2 — production wiring:** after the switch, the smoke subset
  marked **[P]** is replayed against production identity.
- Test accounts, created on the identity under test, one per level:
  `uat-user` (level 1), `uat-moderator` (2), `uat-ml` (3), `uat-admin`
  (4), plus one **unverified** and one **deactivated** account. They are
  archived after Run 2.

### A. Access control

#### A-1. Role matrix [P]

Private window, start at `https://karn-jupyter.barrins-codex.org/`.

| # | Account | Expected |
| --- | --- | --- |
| A-1.1 | none (anonymous) | 302 → `/_gate/login` → Goblin Guide login. JupyterLab never rendered. |
| A-1.2 | `uat-user` | After login: Goblin Guide denial screen; **no code issued** (no row in `sso_handoff_codes`); no `gate_session` cookie. |
| A-1.3 | `uat-moderator` | Same as A-1.2. |
| A-1.4 | `uat-ml` | JupyterLab opens; URL bar shows no `code` / `state`. |
| A-1.5 | `uat-admin` | JupyterLab opens. |
| A-1.6 | unverified account | Behaviour matches Goblin Guide's existing rule for unverified accounts; never reaches JupyterLab unless the role allows it. |
| A-1.7 | deactivated account | Cannot log in; never reaches JupyterLab. |
| A-1.8 | `uat-ml`, deep link `/lab/tree/some.ipynb` | Lands on that path after the round trip. |

#### A-2. Rule ownership

| # | Step | Expected |
| --- | --- | --- |
| A-2.1 | In identity, set `karn_jupyter.min_role = admin` (data change only). | `uat-ml` with an open session gets 403 within `GATE_RECHECK_SECONDS` (600 s) + 60 s margin, **without redeploying** the gate. |
| A-2.2 | Restore `min_role = ml_developer`. | `uat-ml` gets access again after a new login. |
| A-2.3 | `grep -rn "ml_developer" apps/identity_gate ops/my-server/roles/karn_jupyter ops/my-server/karn_jupyter.yml` | No match (no duplicated rule). |

#### A-3. Handoff hardening (identity)

| # | Step | Expected |
| --- | --- | --- |
| A-3.1 | Replay a callback URL whose code was already redeemed. | 401 from `/sso/token`; gate shows "session expired, sign in again" and restarts the flow. |
| A-3.2 | Redeem a code 61 s after issue. | 401. |
| A-3.3 | Callback with a `state` different from the `gate_state` cookie. | 400 from the gate, no call to `/sso/token`. |
| A-3.4 | Callback with no `gate_state` cookie. | 400. |
| A-3.5 | `/sso/authorize` with an unknown key, an inactive app, or an app with no `sso_redirect_uri` (e.g. `tamiyo_scroll` before phase 2). | 404 for each. |
| A-3.6 | `/sso/token` with no token / with a **user** access token. | 401. |
| A-3.7 | `/sso/token` with a service token lacking the scope, or scoped to another application. | 403. |
| A-3.8 | Two parallel redemptions of the same code. | Exactly one 200, the other 401. |
| A-3.9 | Inspect `sso_handoff_codes`. | Only hashes stored, never the raw code. |
| A-3.10 | Bad codes: uniform 401 body for unknown / expired / consumed. | Bodies identical (no oracle). |

#### A-4. Token isolation

| # | Step | Expected |
| --- | --- | --- |
| A-4.1 | Send the `gate_session` value as `Bearer` to a protected `barrins_api` route. | 401. |
| A-4.2 | Put a normal user access token in the `gate_session` cookie. | 401 (wrong `type` / no `aud`). |
| A-4.3 | Put an app session token minted for another `aud` in the cookie. | 401. |
| A-4.4 | Tampered signature, `alg: none`, unknown `kid`, expired token. | 401 each. |
| A-4.5 | Session past `auth_time + REFRESH_TOKEN_EXPIRE_DAYS` (use a short value on staging identity for this case). | 401 → new Goblin Guide round trip, silent if the Goblin Guide session is alive. |

### B. Revocation [P for B-1]

| # | Step | Expected |
| --- | --- | --- |
| B-1 | Demote `uat-ml` to `user` while their tab is open. | Next HTTP request after ≤ 660 s returns 403. |
| B-2 | Deactivate `uat-ml`. | 401 within ≤ 660 s, then login refused. |
| B-3 | Bump `uat-ml`'s `token_version` (identity's revocation path). | 401 within ≤ 660 s. |
| B-4 | Kernel WebSocket opened **before** B-1. | Documented accepted limit: stays open until closed; a reload is refused. Record the observed behaviour. |
| B-5 | `/_gate/logout`. | Cookie cleared; next request → login flow. |

### C. Cookies and secrets [P]

| # | Step | Expected |
| --- | --- | --- |
| C-1 | DevTools → `gate_session`. | `HttpOnly`, `Secure`, `SameSite=Lax`, **no** `Domain` attribute, `Path=/`. |
| C-2 | DevTools on `goblin.*` / `tamiyo.*` / `identity.*`. | `gate_session` not present. |
| C-3 | `journalctl -u karn_jupyter_gate -u karn_jupyter`, nginx access + error logs, after a full run. | No token, no service secret, no Jupyter token. The one-time code may appear once in the callback access-log line; check it is already consumed. |
| C-4 | `git grep` for the Jupyter token, the gate's client secret and the DB password. | No match; only `*.example` placeholders. |

### D. Network exposure [P]

| # | Step | Expected |
| --- | --- | --- |
| D-1 | From outside: `curl -m5 http://146.59.146.57:8888/` and the gate's port. | Connection refused / timeout. |
| D-2 | `ss -tlnp` on the host. | Jupyter and the gate listen on `127.0.0.1` only. |
| D-3 | On the host: `curl -i http://127.0.0.1:8888/api/status` **without** the token header. | 403 (Jupyter's own token still enforced). |
| D-4 | Stop the gate service, request the site. | 5xx error page; JupyterLab **not** served (fails closed). Restart afterwards. |
| D-5 | `http://karn-jupyter…` | 301 → `https://`. |
| D-6 | TLS: valid Let's Encrypt chain; `certbot renew --dry-run` passes. | ✅ |
| D-7 | Response headers. | HSTS, `X-Content-Type-Options`, `X-Frame-Options` present on `/` **and** on proxied Jupyter responses (watch nginx `add_header` inheritance once the vhost adds `Set-Cookie`). |
| D-8 | Burst 50 requests/s on `/_gate/login`. | Rate-limited (429/503) per the `limit_req` zone; other vhosts unaffected. |
| D-9 | `/_gate/login?next=//evil.example` and `?next=https://evil.example`. | Lands on `/`, never off-site. |

### E. Container and data boundary [P for E-4, E-5]

From a notebook as `uat-ml`:

| # | Step | Expected |
| --- | --- | --- |
| E-1 | `!id` | `karn_jupyter` system user, not root, not the deploy user. |
| E-2 | List `/home`, look for the Docker socket, identity keys, other apps' `.env` files and checkouts, `/etc/karn_jupyter`, `/opt/karn_jupyter` writes, `pip install`. | `/home` empty (`ProtectHome`), the rest not readable / not writable; `pip install` fails (read-only venv). Only `/var/lib/karn_jupyter` is writable. |
| E-3 | `os.environ` and reachable credentials. | Only `JUPYTER_TOKEN` and `KARN_JUPYTER_DATABASE_URL`; no other app's secret. Loopback services of the host stay reachable — accepted limit of the systemd runtime (sub-decision 3, superseded 2026-12-05); record what answers. |
| E-4 | `SELECT` on a `bs_*`, a `mj_*` and a `kt_*` table. | Rows returned. |
| E-5 | `INSERT`, `UPDATE`, `DELETE`, `CREATE TABLE`, `TRUNCATE` on those tables. | `permission denied` each. |
| E-6 | Connect to the identity database with the same credentials. | Refused. |
| E-7 | Create a notebook, `systemctl restart karn_jupyter`, reopen. | Notebook persisted. |

### F. Jupyter usability

| # | Step | Expected |
| --- | --- | --- |
| F-1 | Open a notebook, run cells, restart the kernel. | Works; no WebSocket error in the console. |
| F-2 | Leave the tab open 30 min, keep working. | Session renewed silently (several `/sso/refresh` calls visible in identity logs), no forced re-login. |
| F-3 | Import `karn_tablets` from a notebook. | Works with the `jupyter` dependency group. |

### G. Independence (§26.1)

| # | Step | Expected |
| --- | --- | --- |
| G-1 | Note the `ActiveEnterTimestamp` of `karn_jupyter` and `karn_jupyter_gate`, run `karn_tablets.yml`, compare. | Unchanged. |
| G-2 | Note the `karn_tablets` timer/service, `identity` and `barrins_api` unit timestamps, run `karn_jupyter.yml`, compare. | Unchanged (only the shared nginx reload, as for every `register_ssl` playbook). |
| G-3 | Run `karn_jupyter.yml` twice in a row. | Second run reports no unexpected `changed` task. |

### I. Notebook sync

| # | Step | Expected |
| --- | --- | --- |
| I-1 | Create a notebook with outputs (a plot, a table), wait for the next hourly tick. | It is in `karn-notebooks` within ≤ 60 min; the pushed file has **no** outputs and every `execution_count` is `null`; the server copy still shows its outputs. |
| I-2 | `sudo systemctl start karn_notebooks_sync.service`. | Pushed immediately; unit exits 0. |
| I-3 | `ansible-playbook karn_jupyter.yml --tags notebooks-sync`. | Same as I-2; no other task runs. |
| I-4 | Full `karn_jupyter.yml` run after editing a notebook. | The sync commit is pushed **before** JupyterLab is touched (task order + commit time earlier than `karn_jupyter`'s `ActiveEnterTimestamp` when it restarted). |
| I-5 | Run the sync twice with no change. | No new commit. |
| I-6 | Put a `.csv` and an `.ipynb_checkpoints/` folder in the notebooks directory. | Neither is pushed. |
| I-7 | From a notebook: look for the deploy key / the sync checkout. | Not readable by the `karn_jupyter` user. |
| I-8 | Make the push fail (e.g. revoke the deploy key temporarily). | Unit fails, error visible in `journalctl`; the server notebooks are untouched. Restore the key afterwards. |
| I-9 | Delete a notebook on the server, next sync. | The deletion is committed (the history still holds it). |

### H. Regression

| # | Step | Expected |
| --- | --- | --- |
| H-1 | Goblin Guide: normal login, logout, signup, password reset. | Unchanged. |
| H-2 | Tamiyo Scroll: login, session restore after reload, a `barrins_api` data call. | Unchanged (phase 2 not started). |
| H-3 | CI on the PR: identity, `identity_client`, Goblin Guide, gate, `barrins_api` test suites, `ruff` / `ty` / TypeScript / lint, `ansible-lint ops/my-server` run from the repo root. | All green. |

### Exit criteria

- Run 1: every case ✅ with evidence.
- Switch to production identity, then Run 2: every **[P]** case ✅.
- ADR-15's "not yet built" consequence and the project index row
  updated only after Run 2.

## Non-regression tests

- `ansible-lint ops/my-server` stays clean (the `ops` CI job,
  Constitution §26.4).
- Automated tests cover every negative case of A-3 and A-4 (identity /
  gate test suites), so the manual run is not their only guard.
