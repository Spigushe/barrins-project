# Changelog

Format: Keep a Changelog + Semantic Versioning — see the Changelog
section of the docs site for details.

## [Unreleased]

### Removed

- Two stale reminders printed by `barrins_api.yml`. The first said the
  playbook never runs Alembic, but `fastapi_backend` applies
  `alembic upgrade head` on every deploy. The second warned about the
  ADR-20 identity cutover, which reached production with v2.0.0. Also
  removed: the matching "barrins_api must be cut over too" line in
  `tamiyo_scroll.yml`'s identity reminder.

## [2.1.0] - 2026-12-21

### Added

- `roles/swap/` (2026-12-20 incident follow-up): a 2G `/swapfile`,
  enabled now and in `/etc/fstab`, with `vm.swappiness=10`. The host had
  no swap, so a full RAM froze it for ~9 minutes before the OOM killer
  acted. New "Provision swap" play in `setup.yml`, tagged `swap` so it
  runs alone on a live host (`ansible-playbook setup.yml --tags swap`)
  without the first play's full `apt upgrade`.
- `fastapi_backend_memory_max` (`roles/fastapi_backend/`, default `1G`):
  `MemoryMax=` on every FastAPI unit, so a runaway process is killed and
  restarted by systemd alone instead of exhausting the host. `barrins_api`
  gets `3G`: the daily MTGJSON import runs in-process, and production's
  measured `memory.peak` was 2.52 GB in normal operation.
- `ops/my-server/karn_jupyter.yml` + a new `roles/karn_jupyter/` role
  (T9, ADR-21): JupyterLab over Karn Tablets' data at
  `karn-jupyter.barrins-codex.org`, behind an `apps/identity_gate`
  instance (unit `karn_jupyter_gate` on `127.0.0.1:8041`, deployed by
  `fastapi_backend`).
  JupyterLab runs from the `uv` venv of `apps/karn_tablets`
  (`--group jupyter`) as a systemd-confined service under a dedicated
  `karn_jupyter` user, on `127.0.0.1` — no Docker image. nginx vhost with
  `auth_request`, `limit_req` on the gate routes, WebSocket, an Origin
  check, security headers and Jupyter's token injected; a `pg_hba.conf`
  block limits `karn_jupyter_ro` to its one database over localhost.
  Secrets under `secrets/karn_jupyter/` (`*.example` committed).
  `deploy_env` (default `staging`) picks the identity the gate trusts.
  The role ends with health checks: the gate's own `/_gate/health` and
  JupyterLab's `/api` must answer 200, so a unit that crash-loops fails
  the deploy instead of reporting `changed`. The first staging deploy
  (2026-12-06) hit exactly that: port `8031` was already held by a
  service outside this repository, the gate never bound, and nginx
  answered 500; the gate moved to `8041`. It also starts a test kernel
  and fails if it does not survive: on that same deploy, every kernel
  died at start because the unit's `RestrictAddressFamilies` lacked
  `AF_NETLINK` (ZeroMQ lists the interfaces with `getifaddrs()`); added.
- `roles/karn_notebooks_sync/` (T9, ADR-21 "Notebook retrieval"), first
  role of `karn_jupyter.yml`: pushes the workbench's notebooks, outputs
  and execution counts cleared, to the private repository
  `Spigushe/karn-notebooks` (`notebooks/` folder, deletions included).
  A standard-library script run by a `karn_notebooks_sync` oneshot unit
  (root with only `CAP_DAC_READ_SEARCH`, never follows links, reads only
  files owned by `karn_jupyter`), hourly timer, on demand with
  `--tags notebooks-sync`; a failed push stops the play before anything
  is deployed. The deploy key is generated on the host and never leaves
  it; GitHub's host keys are pinned from `api.github.com/meta`. The
  `karn_jupyter` unit cannot see `/var/lib/karn_notebooks_sync`. The
  script's tests run in the `ops` CI job.
- `fastapi_backend_run_migrations` (default `true`) on the
  `fastapi_backend` role: `false` skips `alembic upgrade head` for an app
  with no database (the identity gate).
- `ops/my-server/scripts/replay_scripture_sweep.sh`: replays Barrin's
  Scripture's sweep (archive to `POST /internal/scripture/ingest`) over
  the last `DAYS` days from any host with git + uv, typically the VPS.
  Fallback for when the `scripture-scrape` workflow cannot run the sweep
  itself. Sparse read-only clones in a temp dir, no GitHub token, token
  prompted without echo, idempotent. Does not scrape (mtgo.com blocks the
  VPS IP, ADR-12). See
  `docs/content/service/barrins_scripture/incidents/2026-11-19-archive-push-token-expiry.md`.

### Changed

- `roles/scripture_scraper/` (ADR-12): the teardown path
  (`scripture_scraper_teardown: true`, already set in
  `barrins_scripture.yml`) was applied to the production host on
  2026-09-18 via `ansible-playbook barrins_scripture.yml -e
  deploy_env=production`. The `barrins_scripture`/`barrins_scripture_sweep`
  timers, wrapper scripts, archive clone and app checkout are gone
  (verified on the host); scraping and the sweep now run only from
  `.github/workflows/scripture-scrape.yml`. Known quirk: `teardown.yml`
  is not idempotent against an already-torn-down host (the first
  stop/disable task fails on missing units) — documented in the role's
  README, not fixed.

## [2.0.0] "Morningtide" - 2026-09-06

### Added

- `ops/my-server/barrins_scripture.yml` + a new
  `ops/my-server/roles/scripture_scraper/` role (T1): a `systemd`
  `.service`/`.timer` pair (patterned on `roles/postgres_backup/`)
  running Barrin's Scripture's daily scrape and Sunday biweekly
  gap-check on the VPS, replacing `mtg_scraper`'s GitHub Actions cron.
  `ansible-lint` clean; not yet deployed to the real VPS.
- A new `proj-release-branch-protection` GitHub ruleset (F9), covering
  `proj/*` branches (e.g. `proj/v2.0.0-bump` and its sub-branches):
  mandatory PRs, no direct pushes — mirroring how `staging`/`main` are
  already protected. UAT-confirmed: a direct push to `proj/v2.0.0-bump`
  is rejected (`GH013`).
- `roles/scripture_ingest_token/` (T8, mirrors `github_token`'s pattern):
  reads `SCRIPTURE_INGEST_TOKEN` once per environment from
  `secrets/scripture/{staging,production}_ingest_token.txt` and injects
  it into both `barrins_api.yml`'s and `barrins_scripture.yml`'s deployed
  `.env` files, replacing the original per-app hand-synced-copy decision.
- `ops/my-server/karn_tablets.yml` + `roles/karn_tablets/` (T8): the Karn
  Tablets metagame-clustering pipeline (`apps/karn_tablets`) as a daily
  `systemd` `.service`/`.timer` job on the VPS — same application-level
  scheduled-job shape as `scripture_scraper`, minus the scraping /
  Chromium / JSON archive / sweep. Clones the monorepo, `uv sync`s
  `apps/karn_tablets`, and runs `karn-tablets --window both` at 03:00 UTC
  (`Persistent`, ±30 min jitter), which reads `bs_*`/`mj_*` over a
  read-only DB credential and pushes each window's result to
  `barrins_api`'s `POST /internal/karn/ingest`. `deploy_env`
  staging/production side-by-side, default staging. `ansible-lint` clean
  (production profile); not yet deployed to the real VPS.
- `roles/karn_ingest_token/` (T8, mirrors `scripture_ingest_token`):
  reads `KARN_INGEST_TOKEN` once per environment from
  `secrets/karn/{staging,production}_ingest_token.txt` and injects it
  into both `barrins_api.yml`'s (it validates `X-Karn-Token` on the
  ingest route) and `karn_tablets.yml`'s deployed `.env`.
- `secrets/karn_tablets/{staging,production}.env.example` +
  `secrets/karn/{staging,production}_ingest_token.txt.example`. The
  pipeline's `KARN_TABLETS_DATABASE_URL_RO` points at a read-only
  Postgres role created **by hand** (`CREATE ROLE karn_tablets_ro …
  GRANT SELECT …` — the snippet is in the `.env.example` and the
  playbook's post-run reminder), like the `postgres` superuser password.

### Changed

- `.github/workflows/CI.yml` (F9): added `"proj/**"` to both
  `pull_request` and `push` branch triggers. `proj/*` release-integration
  branches previously ran no CI at all — every `proj/v2.0.0-bump` PR
  merged before this was only conventionally reviewed, not gated by
  `ci-required`.
- `roles/scripture_scraper/` (T1): `scripture_scraper_output_dir` is now
  a real clone of `Spigushe/mtg_decklist_cache` (git submodule wiring),
  not a plain directory — the sweep wrapper script commits and pushes any
  pending archive changes at the start of every tick, before ingestion.
  `ansible-lint` clean; not yet exercised against real infra (the shared
  `github_token` PAT's push access to the archive repo is unverified).

## [1.0.0] "WorldWake" - 2026-07-24

### Added

- `.github/workflows/CI.yml`: path-filtered CI pipeline
  (`dorny/paths-filter`) that runs checks only for the parts of the
  monorepo a change actually touches — `back` (lint, security, types,
  tests via `uv run scripts/workflow_ci.py` for `barrins_api`/
  `barrins_identity`), `front` (`npm run lint`/`build`/`test` for
  `tamiyo_scroll`/`tolaria_news`), `ops` (`ansible-lint` for
  `ops/my-server`), and `docs` (markdownlint, cspell, `mkdocs build
  --strict`) — on every push/PR to `staging` and `main`. A
  `ci-required` job aggregates the per-job results into a single
  fail-closed status check, so branch protection has one check to
  depend on even though the individual jobs are conditionally skipped.
- `.github/dependabot.yml`: weekly dependency update PRs for
  `apps/barrins_api` (uv), `apps/tamiyo_scroll` (npm), `docs` (npm),
  and `.github/workflows` (github-actions), all targeting `staging` so
  updates go through the same CI gate as any other change before
  reaching `main`. Dependabot only ever opens pull requests — it never
  pushes commits directly to a branch.
- `.github/workflows/deploy-docs.yml`: manual (`workflow_dispatch`)
  MkDocs build-and-deploy workflow to GitHub Pages, intentionally kept
  out of the required CI checks. The hosting target (GitHub Pages +
  custom domain `docs.barrins-codex.org`) is a placeholder pending
  confirmation. **Superseded**: this workflow was never actually
  committed to the repo, and the hosting target is now decided —
  self-hosted via `docs.yml`/the `docs_site` role (see Added, below), not
  GitHub Pages (the account already hosts other, unrelated projects'
  Pages sites — see B2,
  `docs/project/v1.0.0-bump/b2-docs-deploy/index.md`).
- Ansible VPS deployment (`ops/my-server/`), moved in-repo from the
  previous separate `Spigushe/myserver` repository (now deprecated) so
  infrastructure changes land alongside the application changes that
  require them (Constitution §26.1). Playbooks: `initial.yml`,
  `setup.yml`, `barrins_api.yml`, `tamiyo_scroll.yml`,
  `tolaria_news.yml`; roles: `create_ssh_key`, `setup_base_user`,
  `setup_packages`, `register_ssl`, `backend_website`,
  `react_frontend`, `fastapi_backend`. `scripts/check_no_secrets_committed.sh`
  guards against ever staging a real secrets file. Documented under
  the new Constitution §38-mandated `docs/content/ops/` tree
  (`architecture/independence.md`, `architecture/decisions.md` for the
  ADRs below, `deployment/{backend,frontend,rollback}.md`,
  `security/secrets.md`, `operations/index.md` — the last honestly
  documenting current gaps: no health endpoint, no monitoring, no
  tested backups).
- `ops/my-server/postgresql_pgadmin.yml` and the `pgadmin` role: a
  Docker-based pgAdmin4 deployment/administration playbook (isolated
  Docker network, `pg_hba.conf`/`listen_addresses` wiring, weekly
  auto-update timer, `unattended-upgrades` for the host), porting the
  `pgadmin` role from myserver's unmerged
  `postgresql-pgadmin-playbook` branch. PostgreSQL itself is already
  installed by `setup_packages` at host bootstrap; this playbook only
  exposes it via pgAdmin. Documented at
  `docs/content/ops/deployment/database.md`.
- `ops/my-server/secrets/tamiyo_scroll/{staging,production}.env.example`:
  documentation templates mirroring `apps/tamiyo_scroll/.env.example`,
  for parity with `barrins_api`'s per-app `secrets/` layout. Unlike
  `fastapi_backend_env_file`, `react_frontend` has no `env_file`
  mechanism — `tamiyo_scroll.yml` does not read these; `VITE_API_BASE_URL`
  is already computed automatically by the playbook and isn't secret.
- `ops/my-server/roles/postgres_backup`, wired into
  `postgresql_pgadmin.yml`: a systemd-timer-driven daily backup
  (`pg_dump --format=custom` per non-template database, plus
  `pg_dumpall --globals-only` for roles/grants) into
  `/var/backups/postgresql/`, 14-day retention, running as the
  `postgres` OS user (`umask 077` makes every dump `0600` by
  construction). Documented at
  `docs/content/ops/deployment/backup.md`. UAT-verified on staging:
  timer active, a manually-triggered run produced dumps with the
  correct permissions (`0600`, owned by `postgres`) for every database
  on the instance, and a full restore drill
  (restore into a scratch database, `SELECT count(*)` compared against
  the live database) matched exactly.
- `ops/my-server/secrets/postgresql_pgadmin/admin_password.txt.example`,
  `ops/my-server/secrets/github/token.txt.example`: plaintext templates
  for two secrets `secrets/README.md` already documented but never
  actually shipped — a bare pgAdmin admin password file, and a shared
  GitHub PAT (see Changed, below).
- `ops/my-server/roles/github_token`: the GitHub PAT `pre_tasks` block
  (see Changed, below) extracted into its own role once `docs.yml`
  became its fourth identical copy across `barrins_api.yml`,
  `tamiyo_scroll.yml`, and `tolaria_news.yml`. Every playbook that
  clones a private repo now lists `github_token` first in its
  `roles:`; `fastapi_backend`/`react_frontend`/`docs_site` fall back
  to its `github_token` fact via
  `<role>_github_token | default(github_token)` unless a playbook
  overrides it per-invocation.
- `ops/my-server/docs.yml` and the `docs_site` role: self-hosted
  deployment of the mkdocs documentation site (B2), same
  `deploy_env`/branch/release-tag options as `barrins_api.yml`/
  `tamiyo_scroll.yml`. Structurally mirrors `react_frontend` (clone at
  a ref, build, symlink static output, hand ownership to `www-data`,
  nginx vhost + `register_ssl`), but builds with `uv`/`uvx`
  (`uvx --with mkdocs-material mkdocs build --strict`, matching
  `fastapi_backend`'s toolchain) instead of `nvm`/`npm`, and serves a
  plain static multi-page site (`try_files $uri $uri/ =404;`) rather
  than a client-side-routed SPA. Decided over GitHub Pages because the
  account already hosts other, unrelated projects' Pages sites.
  Documented at `docs/content/ops/deployment/docs_site.md`.

### Changed

- `.github/workflows/CI.yml`: translated remaining French inline comments
  and step names to English.
- Constitution §34 (Secrets Management), applied while moving
  `ops/my-server/` in-repo and decided with the user rather than
  guessed (§16.2, recorded as an ADR in
  `docs/content/ops/architecture/decisions.md`): backend `.env` files
  are local-only and git-ignored
  (`ops/my-server/secrets/**/*.env`), never committed even encrypted.
  `fastapi_backend`'s `fastapi_backend_env_file` step uses one if present on the
  operator's machine, skips gracefully otherwise.
- Constitution §25/§27/§31 (Release Policy), same ADR process:
  production deploys resolve the latest GitHub release tag by default
  (`fastapi_backend_use_release_tag`/`react_frontend_use_release_tag`, wired to
  `deploy_env == 'production'` in every playbook), or a pinned tag for
  rollback. Staging keeps deploying a branch, since it exists to
  preview code before release.
- `.gitignore` and `scripts/check_no_secrets_committed.sh`
  generalized: allow-list `secrets/**/*.example` and `README.md`
  instead of listing each secret filename individually, so a new
  secret file (e.g. pgAdmin's admin password) is caught by default
  without a new gitignore line.
- Constitution §26.1 (Infrastructure objective): added an explicit
  "one application, one playbook" rule — a frontend playbook must
  never embed a backend role invocation (or vice versa), and running
  one app's playbook must never touch another's systemd service,
  nginx vhost, or database. Decided with the user (§16.2) after
  `tolaria_news.yml`'s embedded-backend exception (see Fixed below)
  was judged to need fixing rather than being grandfathered.
- `ops/my-server/ansible.cfg`: normalized `key=value` spacing under
  `[defaults]` — `inventory`, `vault_password_file`, `timeout`, and
  `ansible_ssh_user` had stray spaces around `=` that every other key
  in the file didn't.
- Production email sending (ADR-3): decided to go through a
  transactional email provider's SMTP relay for
  `identity@barrins-codex.org`, rather than self-hosting a mail server
  or keeping the temporary personal Gmail relay long-term. No code
  change required — `SMTPEmailSender` already speaks generic SMTP.
- `ops/my-server/barrins_api.yml`, `tamiyo_scroll.yml`,
  `tolaria_news.yml`, `docs.yml`: the shared GitHub PAT is no longer an
  inline `ansible-vault`-encrypted blob duplicated across the
  playbooks — externalized to a single local, git-ignored
  `secrets/github/token.txt` (same pattern as `postgresql_pgadmin`'s
  admin password), read via the `github_token` role (see Added,
  above) — originally a fail-fast `pre_tasks` block copy-pasted into
  each playbook, extracted into a role once `docs.yml` made it a
  fourth copy. Renewing the token (every 30 days) is now overwriting
  one local file, not re-encrypting and editing three tracked files.

### Fixed

- `roles/scripture_scraper`: `scripture_scraper_output_dir` defaulted to
  a path nested inside `app_root` (`<work_dir>/scraped`). The app-repo
  clone task runs `force: true`; on 2026-08-09 a redeploy mid-backfill
  force-cleaned that nested (git-ignored) archive clone, losing
  everything scraped since the last sweep push. Moved the default
  outside `app_root` entirely (`~/archives/<app_name>`) so a force-clean
  of the app repo can no longer reach it — see the role's README
  ("Data ownership & backup") for the incident writeup.
- `.github/workflows/CI.yml`: the `back` job never provisioned a
  Postgres service or a real `SECRET_KEY`, so any PR touching
  `apps/barrins_api` was doomed to fail — `pytest` errors out while
  `tests/conftest.py` imports `app.config.settings` (the placeholder
  `SECRET_KEY` is rejected), and even past that the session-scoped
  `test_engine` fixture needs a reachable database. This went
  unnoticed because no PR had touched `apps/barrins_api` since the CI
  pipeline was wired up. Added a `postgres:17` service container
  (`localhost:5432`, health-checked via `pg_isready`), job-level
  `DATABASE_URL`/`TEST_DATABASE_URL` env vars pointing at it, and a
  step generating an ephemeral `SECRET_KEY` via `openssl rand -hex 32`
  before `workflow_ci.py` runs.
- `ops/my-server` playbooks/roles/READMEs: `become: 'no'`/`'yes'` (and
  `gather_facts`/`update`/`force`/`recurse`/`daemon_reload`/`enabled`/
  `update_cache` using the same quoted-string pattern) are YAML
  strings, not booleans — schema/lint tools correctly flagged them as
  "Incorrect type. Expected boolean." Replaced every instance with
  real `true`/`false`.
- `.github/workflows/CI.yml`: the `ops` job ran `ansible-lint
  ops/myserver` — the original scaffold's placeholder path (marked `#
  TO UPDATE`) that nobody updated once the real Ansible deployment
  landed at `ops/my-server/` — so the job failed outright
  (`ops/myserver: File or directory not found`). Corrected the path.
  The new `docs/content/ops/**` tree also never passed the `docs`
  job's actual checks: cspell didn't know `fastapi`, `pgadmin`,
  `certbot`, `journalctl`, `frontends`, `spigushe`, `uvicorn`, `HSTS`,
  `vhosts`, `dpage`, `certonly`, `creatordate`, `nohostname`,
  `inlines`, `ciphertext`, `FQCN`, or `keypair` (added to
  `docs/cspell.json`), and `deployment/backend.md` had a code-block
  line over the 80-char `MD013` limit.
- `ops/my-server`: fixing the `ansible-lint` path above revealed the
  playbooks/roles themselves failed the same job hard — 114
  failures + 33 warnings across 38 files, none of it caught before
  since this was the first time `ansible-lint` actually reached
  `ops/my-server` (see the path bug above). Brought it to a clean
  pass at ansible-lint's `production` profile (`ops` CI only requires
  `min`):
  - **`fqcn`** (73×): every builtin module action FQCN-prefixed
    (`ansible.builtin.copy`, not `copy`).
  - **`syntax-check[unknown-module]`** (2×): `openssh_keypair` and
    `authorized_key` moved out of `ansible.builtin` — switched to
    `community.crypto.openssh_keypair`/`ansible.posix.authorized_key`
    and added `ops/my-server/requirements.yml` declaring both
    collections (`ansible-galaxy collection install -r
    requirements.yml`, also wired into the `ops` CI job before
    linting).
  - **`role-name`** (7×): renamed every hyphenated role directory to
    snake_case (`fastapi-backend` → `fastapi_backend`,
    `react-frontend` → `react_frontend`, `backend-website` →
    `backend_website`, `create-ssh-key` → `create_ssh_key`,
    `register-ssl` → `register_ssl`, `setup-base-user` →
    `setup_base_user`, `setup-packages` → `setup_packages`) and
    updated every reference across playbooks and docs.
  - **`var-naming[no-role-prefix]`** (56× once the roles above had
    valid names — the rule doesn't check unnamed roles): every
    role-input var and internal computed-config dict renamed to carry
    the *full* role name as prefix — abbreviations like `fb_repo`
    became `fastapi_backend_repo`; the bare single-letter config dicts
    (`r`, and `pgadmin`'s own `r`) became `<role>_config`
    (`fastapi_backend_config`, `pgadmin_config`, etc.).
  - **`risky-file-permissions`** (8×): explicit `mode:` added to every
    `template`/`copy` task that lacked one.
  - **`yaml[octal-values]`** (4×): `mode: 0755`/`0600` quoted
    (`"0755"`/`"0600"`).
  - **`no-changed-when`** (4×): explicit `changed_when` added to
    `command`/`shell` tasks that always reported "changed".
  - **`package-latest`** (1×): the `pip` fallback install now pins
    `state: present` instead of `latest`, consistent with installing
    from a `requirements.txt` in the first place.
  - **`name`** (9×): missing play/task names added; the one task name
    embedding a Jinja expression mid-string moved it to the end.
  - **`jinja[spacing]`** (33× warnings): `{{var}}` → `{{ var }}`
    throughout, including `.j2` templates (not part of the lint gate,
    fixed for consistency while touching the surrounding code).
  Verified with `ansible-playbook --syntax-check` on all six top-level
  playbooks (`ansible-lint` itself needs the POSIX `grp` module and
  doesn't run natively on Windows — validated from a WSL/Linux venv).
  New Constitution subsection
  (`docs/content/CLAUDE.md` §26.4, "Ansible coding standards")
  distills these rules for future playbook/role work.
- `ops/my-server/roles/fastapi_backend`, `react_frontend`:
  `fastapi_backend_repo`/`react_frontend_repo` in `barrins_api.yml`,
  `tamiyo_scroll.yml`, `tolaria_news.yml` pointed at
  `barrins-project/barrins_api`, `barrins-project/tamiyo_scroll`,
  `barrins-project/tolaria_news` — repos that don't exist; the apps
  actually live under `apps/<name>/` in this monorepo
  (`Spigushe/barrins-project`). The first deploy would have failed at
  the `git clone` step. Both roles gained a `*_repo_subdir` var: the
  full repo is still cloned to `app_root`/`site_root`, but dependency
  detection/install, the deployed `.env`, the build command, and the
  systemd `WorkingDirectory` now resolve against
  `<root>/<repo_subdir>`; the three playbooks were repointed at
  `Spigushe/barrins-project` with the matching `apps/<name>` subdir.
  Also surfaced and fixed a related latent bug: `react_frontend`'s
  `dist` symlink task only fired when `build_dir != 'dist'`, which
  would have silently served nothing once a subdir is introduced
  (build output lands at `<site_root>/<subdir>/dist`, not
  `<site_root>/dist`) — the condition now compares full resolved
  paths instead.
- `ops/my-server/roles/register_ssl/tasks/main.yml`: the role's own
  README documents templating `/etc/nginx/snippets/ssl-params.conf` as
  step 1 — shared by every HTTPS-serving role via
  `include snippets/ssl-params.conf;` (`backend_website`,
  `react_frontend`, `pgadmin`) — but the task that actually templates
  it was dropped when the Ansible deployment moved in-repo; `tasks/main.yml`
  went straight from the HTTP vhost to reload to certbot. Any HTTPS
  vhost reload on a host missing that snippet failed nginx's config
  test outright (`open() "/etc/nginx/snippets/ssl-params.conf" failed
  (2: No such file or directory)`), surfaced when deploying
  `barrins_api.yml -e deploy_env=staging` to a fresh domain. Restored
  the missing task, ordered first as the README already described.
- Two WSL-specific gotchas surfaced while diagnosing the above from a
  `/mnt/c` (DrvFs) checkout, not repo bugs but worth recording for any
  operator deploying from WSL: DrvFs mounts report their directories
  as world-writable by default, so Ansible silently ignores a
  same-directory `ansible.cfg` (`inventory`/`ansible_ssh_user` never
  applied, inventory host pattern left unmatched); and DrvFs's default
  file permissions can leave the *owner*-execute bit set even after
  narrowing `fmask`, which makes Ansible mistake
  `.vault-password-file.txt` for a vault password *script* rather than
  a plain password file. Both resolved by setting
  `metadata,umask=22,fmask=111` under `[automount]` in `/etc/wsl.conf`
  (`fmask=111` clears execute for owner/group/other alike, vs. a
  narrower `fmask=11` which left owner's execute bit set) followed by
  `wsl --shutdown`.
- `ops/my-server/tolaria_news.yml`: dropped the embedded copy of the
  `barrins_api` backend role block (previously documented as a known
  exception to "one playbook per app" — see Constitution §26.1
  above). It's frontend-only now, pointing `VITE_API_BASE_URL` at
  whatever `barrins_api.yml` already has running, the same pattern
  `tamiyo_scroll.yml` already used. Updated the SSH/Alembic path
  reminders (`~/projects/<domain>/apps/barrins_api`, not the app
  root) and every doc referencing the stray `tolaria.yml` filename
  (the file has always been `tolaria_news.yml`): `README.md`,
  `architecture/independence.md`, `deployment/frontend.md`,
  `deployment/rollback.md`.
- `ops/my-server/roles/fastapi_backend/tasks/main.yml`: no task ever
  ran `alembic upgrade head` — the role installed dependencies,
  deployed `.env`, and restarted the service, leaving any pending
  schema migration unapplied against the newly deployed code
  (Constitution §31.1/§37.1 both list migrations as a required
  deployment step). Added an "Apply database migrations" task
  (`uv run alembic upgrade head`, `chdir` at the resolved work dir),
  gated on the same `fastapi_backend_pyproject.stat.exists` check as
  the `uv sync` task.
- `ops/my-server/roles/fastapi_backend/tasks/main.yml`: the migrations
  task above initially ran right after dependency installation, before
  the `.env` deploy step — so `alembic upgrade head` connected using
  whatever `.env` (if any) was already sitting on the server from a
  previous deploy, not the one this run just copied. Surfaced while
  deploying `barrins_api.yml -e deploy_env=staging`: migrations failed
  with `password authentication failed for user "REPLACE_USER"` even
  after the local `secrets/barrins_api/staging.env` was fixed, because
  the corrected file hadn't been copied to the server yet at the point
  migrations ran. Reordered so "Deploy the local .env file" (and its
  "no local .env found" fallback) runs before "Apply database
  migrations".
- `ops/my-server/barrins_api.yml`, `tamiyo_scroll.yml`,
  `tolaria_news.yml`: `env_branch` defaulted staging deploys to a
  `develop` branch that doesn't exist in this repo (the actual branch
  is `staging`) — any `-e deploy_env=staging` run would have failed at
  the `git clone`/checkout step. Also populated the three playbooks'
  `github_token` vault block, still a `REPLACE_WITH_...` placeholder
  ciphertext since the ops migration in-repo, with the real
  `ansible-vault encrypt_string` output.
- `ops/my-server/README.md`: the venv setup instructions created a
  bare `venv/` directory, which nothing but a stale,
  since-superseded `.gitignore` line covers — every role actually
  uses `uv`'s `.venv` convention (caught by the repo-wide
  `**/.venv/` pattern). Renamed to `.venv`, and added `--force` to
  the `ansible-galaxy collection install` step so it actually
  reinstalls collections pinned in `requirements.yml` instead of
  silently skipping already-installed ones.
- `ops/my-server/roles/fastapi_backend/README.md`: documented the
  `uv python install 3.14` step the role already performs before
  `uv sync` (idempotent, a no-op when already installed) — the
  README previously only mentioned `uv sync` itself.
- `ops/my-server/roles/react_frontend/tasks/main.yml`: the "Ensure nvm
  is installed" task set `NVM_DIR=/opt/nvm` (shared across apps) but
  never created that directory first; nvm's `install.sh` only
  auto-creates `$NVM_DIR` when it matches its own default
  (`$HOME/.nvm`), so it exited with "You have $NVM_DIR set... but that
  directory does not exist" on a fresh host. Surfaced while deploying
  `tamiyo_scroll.yml -e deploy_env=staging` to a fresh server. Added a
  task creating `/opt/nvm` before the install step.
- `ops/my-server/roles/react_frontend/tasks/main.yml`: the "Clone/update
  application repository" task runs as root (the play's `become: true`
  default), but the role's last task hands `site_root` to `www-data`
  recursively — including the `.git/` directory — so on the next run root
  no longer owns the repo and git refuses it outright (`detected dubious
  ownership in repository at ...`, Git's CVE-2022-24765 protection).
  Surfaced on a redeploy of `tamiyo_scroll.yml -e deploy_env=staging`
  after the initial deploy had already flipped ownership to `www-data`.
  Added a task setting `safe.directory` in root's global gitconfig (as
  root) before the clone/update step, so every future run is immune to
  the ownership check regardless of who last owned the checkout. First
  written as an `ansible.builtin.command: git config --global --add
  safe.directory ...` task, which passed locally but failed PR #17's
  `ops` CI job under `ansible-lint`'s `command-instead-of-module` rule;
  switched to `community.general.git_config` (`add_mode: add`, which
  maps to `git config --add` and is idempotent — it skips when the
  value is already present), adding `community.general` to
  `ops/my-server/requirements.yml`.
- `ops/my-server/roles/react_frontend/tasks/main.yml`: with the ownership
  check above resolved, the same "Clone/update application repository"
  task then failed with `Local modifications exist in the destination
  ... (force=no)` on a second deploy — the build step (`npm install`/
  build command) can leave the working tree dirty (e.g. a regenerated
  lockfile), and Ansible's `git` module refuses to update over local
  modifications unless told to. Since this checkout exists solely to be
  rebuilt from source control on every deploy, added `force: true` so it
  always resets cleanly to the target ref. Verified with a full
  `tamiyo_scroll.yml -e deploy_env=staging` redeploy, which completed
  successfully end to end.
- `.gitignore`: the `secrets/**` allow-list only worked for
  `secrets/barrins_api/` because that directory predates the rule —
  for any brand-new subdirectory under `secrets/` (surfaced while
  adding `secrets/postgresql_pgadmin/` and `secrets/github/`), git
  excluded the whole directory before evaluating the `*.example`
  negation, a parent-directory-excluded gitignore gotcha. Added
  `!ops/my-server/secrets/*/` so new secret subdirectories are
  traversed correctly regardless of what they're named.
- `ops/my-server/roles/register_ssl/vars/main.yml`:
  `register_ssl_contact_name` defaulted to `<username>@<domain>` — a
  mailbox that never existed on any of the 4 domains this role
  certifies. Let's Encrypt doesn't verify deliverability at
  registration time, so `certbot` never complained; every certificate
  issued so far was registered with a bogus contact. Made the var
  required (no default, matching `register_ssl_server_name`) and
  passed a real, monitored address from every playbook invoking the
  role.
- `ops/my-server/postgresql_pgadmin.yml`: both `pgadmin_admin_email:
  "{{ pgadmin_admin_email }}"` and `pgadmin_admin_password: "{{
  pgadmin_admin_password }}"` passed a role parameter whose value
  referenced a play-level var of the exact same name — Ansible
  resolved the right-hand side against the role parameter being
  defined, an infinite self-reference ("Recursive loop detected in
  template"). Renamed the play-level vars (`admin_contact_email`,
  `pgadmin_admin_password_value`) so they no longer collide with the
  `pgadmin` role's own input var names.
- `ops/my-server/roles/pgadmin`: the role unconditionally overwrote
  `postgresql.conf`'s `listen_addresses` to `"localhost,<gateway>"` —
  on a host where it was already `'*'` (needed by `barrins_api` itself
  to reach Postgres over the public interface, per its `DATABASE_URL`),
  this produced a duplicate directive and broke that connectivity,
  since Postgres uses whichever line appears last in the file.
  Surfaced live while re-testing `barrins_api.yml` right after
  `postgresql_pgadmin.yml`'s first run. The task now reads the active
  value first and only narrows it when nothing already covers the
  gateway IP. Also dropped
  `--add-host=host.docker.internal:host-gateway` from the pgAdmin
  container — unnecessary (it already reaches Postgres directly via
  the isolated network's gateway) and actively misleading, since on
  Linux `host-gateway` resolves to the default bridge's gateway, not
  this custom network's.
- `ops/my-server/roles/docs_site/tasks/main.yml`: the "Build the docs
  site" task carried a `become: false` copy-pasted from
  `fastapi_backend`'s `uv`-install pattern — but unlike
  `fastapi_backend` (which clones and builds entirely as the
  unprivileged user), `docs_site` clones and builds as root like
  `react_frontend`, only handing ownership to `www-data` at the very
  end. Building as the unprivileged user against a still root-owned
  checkout failed outright: `PermissionError` writing
  `docs/content/back/barrins_api/index.md`, regenerated by
  `docs/hooks/sync_readmes.py`'s mkdocs pre-build hook. Surfaced
  deploying `docs.yml -e deploy_env=staging`. Dropped the stray
  `become: false` so the build step runs as root, consistent with
  `react_frontend`'s equivalent build task.
- `ops/my-server/roles/github_token/tasks/main.yml`: the `ops` CI job
  failed on `var-naming[no-role-prefix]` — `ansible-lint` wants every
  fact a role sets prefixed with the role's own name, but this role's
  entire purpose is to set a shared, unprefixed `github_token` fact
  that `fastapi_backend`/`react_frontend`/`docs_site` (and every
  playbook invoking them) already fall back to by that exact bare
  name. Prefixing it would break that contract. Suppressed with a
  targeted `# noqa: var-naming[no-role-prefix]` and a comment
  explaining why, rather than renaming.
- `.github/workflows/CI.yml`: the `changes` job's `outputs:` map
  exposed `back`/`front`/`ops` but not `docs`, even though the same
  job's `paths-filter` step already computed it — `needs.changes.outputs.docs`
  was therefore always empty, so the `docs` job (`if:
  needs.changes.outputs.docs == 'true'`) was skipped on every PR
  regardless of what actually changed, not just this one. Surfaced by
  a PR touching only `docs/project/**` still showing `ci / docs`
  skipped. Added the missing `docs: ${{ steps.filter.outputs.docs }}`
  line.
