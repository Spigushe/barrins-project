# secrets/

Per-app, per-environment `.env` files, **local-only and git-ignored** —
Constitution §34 ("Secrets Management") is explicit that secrets must
never be stored inside a repository, so nothing under `secrets/` except
the `*.env.example` templates is ever committed (enforced by `.gitignore`
and `scripts/check_no_secrets_committed.sh`). `fastapi_backend`'s
`fastapi_backend_env_file` (see `roles/fastapi_backend/README.md`) copies whichever of
these files exists on your machine straight to `<app_root>/.env` during
deploy, and skips the step with a note if it doesn't — "use it if
available," never a hard requirement. Nobody needs to SSH in and hand-edit
a `.env` file on the server, but each operator is responsible for having
their own local copy.

## Layout

```text
secrets/
  <app>/
    production.env.example   # plaintext template, committed
    production.env           # real values, git-ignored, local-only
    staging.env.example
    staging.env
  barrins_identity/
    production.env.example   # standalone identity service — its own DB,
    production.env           # its own RS256 signing key, its own SMTP
    staging.env.example      # (Brevo) settings. Nothing shared with
    staging.env              # barrins_api. See identity.md.
  barrins_scripture/
    production.env.example   # SCRIPTURE_INGEST_TOKEN is NOT in these
    production.env           # files — see secrets/scripture/ below.
    staging.env.example      # deploy_env picks which one gets deployed
    staging.env              # (default staging — see barrins_scripture.yml)
  scripture/
    staging_ingest_token.txt.example     # plaintext template, committed
    staging_ingest_token.txt             # real value, git-ignored, local-only
    production_ingest_token.txt.example  # shared by barrins_api.yml AND
    production_ingest_token.txt          # barrins_scripture.yml — one value
                                          # per environment, not per app
  karn_tablets/
    production.env.example   # KARN_INGEST_TOKEN is NOT in these files —
    production.env           # see secrets/karn/ below. deploy_env picks
    staging.env.example      # which one gets deployed (default staging —
    staging.env              # see karn_tablets.yml)
  karn/
    staging_ingest_token.txt.example     # plaintext template, committed
    staging_ingest_token.txt             # real value, git-ignored, local-only
    production_ingest_token.txt.example  # shared by barrins_api.yml AND
    production_ingest_token.txt          # karn_tablets.yml — one value
                                          # per environment, not per app
  karn_jupyter/
    gate.staging.env.example     # the identity gate's .env: which identity
    gate.staging.env             # and Goblin Guide it trusts + its service
    gate.production.env.example  # account. deploy_env picks one (default
    gate.production.env          # staging — see karn_jupyter.yml)
    jupyter_token.txt.example    # Jupyter's own token, injected by nginx
    jupyter_token.txt
    notebooks.env.example        # KARN_JUPYTER_DATABASE_URL (read-only
    notebooks.env                # karn_jupyter_ro role) for the notebooks
  postgresql_pgadmin/
    admin_password.txt.example  # plaintext template, committed
    admin_password.txt          # real value, git-ignored, local-only
  github/
    token.txt.example  # plaintext template, committed
    token.txt          # real value, git-ignored, local-only — shared by
                        # every playbook that clones a private repo
                        # (barrins_api.yml, tamiyo_scroll.yml, tolaria_news.yml)
```

`*.env.example` files are plain templates (no real secrets) copied from
the app's own `.env.example` in the `barrins-project` repo — kept here so
the required keys are visible without checking out a second repo. `*.env`
(without `.example`) holds the real values and must **never** be
committed, encrypted or not. Some secrets are a single value rather than a
full `.env` (e.g. `postgresql_pgadmin`'s admin password) — same rule, just
a bare-value file instead of `KEY=VALUE` lines. `.gitignore` allow-lists
`*.example`/`README.md` under `secrets/` and ignores everything else by
default, so a new secret file is safe regardless of what it's named.

## Creating a local `.env`

```bash
cp secrets/barrins_api/production.env.example secrets/barrins_api/production.env
# fill in secrets/barrins_api/production.env with real values
```

Optionally encrypt it at rest with `ansible-vault` for extra protection on
your own disk (`fastapi_backend_env_file`/the `copy` module transparently decrypt a
vault-encrypted source given `.vault-password-file.txt`, so this is
compatible either way):

```bash
ansible-vault encrypt secrets/barrins_api/production.env
# ansible-vault edit / ansible-vault view to work with it afterward
```

This is optional, not required — the file is git-ignored either way, so
vaulting only protects it if your disk itself is compromised. Whichever
you choose, share the real values with other operators out of band (a
password manager, not git — see "Safety" below), each keeping their own
local copy at the same path.

Same idea for a bare-value secret like `postgresql_pgadmin`'s admin
password:

```bash
echo -n '<strong password>' > secrets/postgresql_pgadmin/admin_password.txt
ansible-vault encrypt secrets/postgresql_pgadmin/admin_password.txt  # optional
```

`postgresql_pgadmin.yml` reads it via `lookup('ansible.builtin.file',
...)`, which — like `copy`/`template` — transparently decrypts a
vault-encrypted source given `.vault-password-file.txt`, so encrypting
it doesn't change anything for the playbook.

Same pattern for the shared GitHub token (a Personal Access Token,
Settings > Developer settings > Personal access tokens, scope: `repo`
— read-only is enough), used by every playbook that clones a private
repo:

```bash
echo -n '<GitHub PAT>' > secrets/github/token.txt
ansible-vault encrypt secrets/github/token.txt  # optional
```

`barrins_api.yml`/`tamiyo_scroll.yml`/`tolaria_news.yml` each read this
same file — **renewing the token (every 30 days) is just overwriting
this one local file**, no repo edit or commit needed (previously the
token was a vault-encrypted string duplicated inline in all three
playbooks, so renewal meant re-encrypting and editing three tracked
files).

Same idea for the Barrin's Scripture ingestion secret (the
`X-Scripture-Token` header `barrins_api` checks on
`POST /internal/scripture/ingest`), shared between `barrins_api.yml` and
`barrins_scripture.yml` via the `scripture_ingest_token` role — **one
value per environment**, not one per app:

```bash
openssl rand -hex 32 | tr -d '\n' > secrets/scripture/staging_ingest_token.txt
openssl rand -hex 32 | tr -d '\n' > secrets/scripture/production_ingest_token.txt
ansible-vault encrypt secrets/scripture/staging_ingest_token.txt secrets/scripture/production_ingest_token.txt  # optional
```

Unlike `secrets/github/token.txt`, this **does** need a different value
per environment (same reasoning as `SECRET_KEY`) — `staging_ingest_token.txt`
and `production_ingest_token.txt` must hold different values. The role
injects whichever one matches the play's `deploy_env` directly into the
already-deployed `.env` after `fastapi_backend`/`scripture_scraper` copies
it, so `SCRIPTURE_INGEST_TOKEN` is deliberately absent from
`secrets/barrins_api/*.env`/`secrets/barrins_scripture/*.env` themselves —
see `roles/scripture_ingest_token/README.md`.

Same idea again for the Karn Tablets ingestion secret (the `X-Karn-Token`
header `barrins_api` checks on `POST /internal/karn/ingest`), shared
between `barrins_api.yml` and `karn_tablets.yml` via the
`karn_ingest_token` role — **one value per environment**, not one per
app:

```bash
openssl rand -hex 32 | tr -d '\n' > secrets/karn/staging_ingest_token.txt
openssl rand -hex 32 | tr -d '\n' > secrets/karn/production_ingest_token.txt
ansible-vault encrypt secrets/karn/staging_ingest_token.txt secrets/karn/production_ingest_token.txt  # optional
```

`staging_ingest_token.txt` and `production_ingest_token.txt` must hold
different values, same as the scripture pair. `KARN_INGEST_TOKEN` is
deliberately absent from `secrets/barrins_api/*.env`/
`secrets/karn_tablets/*.env` themselves — see
`roles/karn_ingest_token/README.md`.

`karn_tablets` also needs a **read-only** Postgres role
(`KARN_TABLETS_DATABASE_URL_RO`, scoped to `SELECT` on `bs_*`/`mj_*`
only — it never writes to `barrins_api`'s schema). Like the `postgres`
superuser password, this role is created by hand on the VPS, not by a
playbook — `secrets/karn_tablets/{staging,production}.env.example` and
`karn_tablets.yml`'s post-run reminder both carry the exact
`CREATE ROLE karn_tablets_ro … GRANT SELECT …` snippet. Use a different
password per environment.

The Karn Jupyter workbench (`karn_jupyter.yml`, T9) needs three files
under `secrets/karn_jupyter/`; the playbook fails fast if the last two are
missing:

```bash
cp secrets/karn_jupyter/gate.staging.env.example secrets/karn_jupyter/gate.staging.env
cp secrets/karn_jupyter/gate.production.env.example secrets/karn_jupyter/gate.production.env
openssl rand -hex 32 | tr -d '\n' > secrets/karn_jupyter/jupyter_token.txt
cp secrets/karn_jupyter/notebooks.env.example secrets/karn_jupyter/notebooks.env
```

- `gate.<env>.env` — the identity gate's settings. `SERVICE_CLIENT_ID` /
  `SERVICE_CLIENT_SECRET` belong to a service account created **on that
  identity** with the single scope `identity:sso:exchange:karn_jupyter`
  (identity's service-account admin route); staging and production each
  have their own.
- `jupyter_token.txt` — Jupyter's own token (≥ 32 characters). nginx
  injects it on every request that passed the gate, so JupyterLab stays
  locked to anything on the host that bypasses nginx. Never handed to
  anyone.
- `notebooks.env` — `KARN_JUPYTER_DATABASE_URL` for the read-only
  `karn_jupyter_ro` role on `127.0.0.1`. The role is created by hand, like
  `karn_tablets_ro`; the `.example` carries the SQL, which grants `SELECT`
  on `bs_*`/`mj_*`/`kt_*` only.

The notebook sync's **deploy key** (push access to `Spigushe/karn-notebooks`)
has no file here and no `.example`: the `karn_notebooks_sync` role generates
it on the host (`/var/lib/karn_notebooks_sync/deploy_key`, root `0600`), so
its private half never leaves the server. The first run stops with the
public half in its message; add it to the repository with write access and
run the playbook again (see `roles/karn_notebooks_sync/README.md`).

## Safety

- **Never commit a real secret file under `secrets/`** (`.example` files
  and `README.md` are the only exceptions). Run
  `./scripts/check_no_secrets_committed.sh` before committing to verify
  none are staged. Wire it up as a pre-commit hook with
  `ln -s ../../scripts/check_no_secrets_committed.sh .git/hooks/pre-commit`.
- If you do encrypt a file with `ansible-vault`, back up
  `.vault-password-file.txt` somewhere safe outside this repo (a password
  manager, not another git repo) — it's git-ignored and never leaves your
  machine.
- Rotating a leaked value (e.g. `SECRET_KEY`, a DB password) means editing
  the local `.env` (and every other operator's copy) *and* changing the
  value at its source (Postgres role password, SMTP account, ...).
- Because these files are never in git, a fresh checkout (new operator, new
  machine, CI) has none of them — deploys will skip the `.env` step until
  someone creates the files locally. That's intentional (§34), not a bug.

## Which keys does each app need?

Start from the app's own `.env.example`
(`../../apps/<app>/.env.example`) — that's the source of truth for what
the app reads. The `*.env.example` files here are a copy for convenience
and can drift; re-sync them by hand if the app adds/removes a setting.

For `barrins_api` specifically, see
[`../../docs/content/ops/deployment/backend.md`](../../docs/content/ops/deployment/backend.md)
for the full table of keys with deployment-specific notes (which ones
differ between production/staging, which are required only when
`REQUIRE_EMAIL_VERIFICATION=true`, etc.).
