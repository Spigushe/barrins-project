# karn_jupyter

Deploys the **Karn Jupyter workbench**: JupyterLab over Karn Tablets' data
at `karn-jupyter.barrins-codex.org` (T9, ADR-15, ADR-21). It is an
exploration tool, never part of the scheduled clustering job
(`karn_tablets` role). Used by `karn_jupyter.yml`, after `register_ssl`
and after `fastapi_backend` has deployed the identity gate
(`apps/identity_gate`, unit `karn_jupyter_gate`).

Access goes through the Goblin Guide SSO handoff: nginx asks the gate about
every request (`auth_request`), and the gate only holds sessions identity
agreed to issue. **Who may open the workbench is decided by identity
alone**, from its `applications` row `karn_jupyter`; this role, the gate and
nginx carry no role rule (acceptance case A-2.3).

## What it sets up

- **Runtime: a systemd service, no Docker image.** Like every other app,
  the code comes from GitHub through the playbook. The role exports
  `apps/karn_tablets` and `libs/dc_calendar` from the gate's monorepo
  checkout, at the same commit (`git archive`, so no `.git` and no GitHub
  token lands in `/opt`), into `/opt/karn_jupyter/src`, then runs
  `uv sync --frozen --no-dev --group jupyter` there as root. The venv and
  the uv-managed Python (`/opt/karn_jupyter/python`) are root-owned and
  read-only for the service: notebooks cannot `pip install`; the
  environment is `karn_tablets` plus its `jupyter` dependency group.
  Reinstalled only when the commit changes (`/opt/karn_jupyter/REVISION`).
- **Service user `karn_jupyter`** (system, no shell). Its home is
  `/var/lib/karn_jupyter` (mode `0700`); notebooks live in
  `/var/lib/karn_jupyter/notebooks`, which is JupyterLab's root.
- **`karn_jupyter.service`**: `jupyter lab` on `127.0.0.1:8888`, with
  Jupyter's own token (`JUPYTER_TOKEN` from `/etc/karn_jupyter/jupyter.env`,
  root `0600`) still enforced. systemd sandbox: `ProtectSystem=strict`,
  `ProtectHome=yes` (other apps' checkouts, `.env` files and GitHub token
  are invisible), only the state directory writable, `NoNewPrivileges`, no
  capabilities, `@system-service` system-call filter, `PrivateTmp`,
  `PrivateDevices`, Docker socket / Let's Encrypt / PostgreSQL data dirs
  inaccessible, `MemoryMax` (default `3G`), `TasksMax=512`. Sockets are
  limited to the Unix, IPv4, IPv6 and kernel-netlink families; the last
  one is needed by ZeroMQ, which lists the network interfaces when a
  kernel starts (without it every kernel dies at start).
- **PostgreSQL**: a block at the top of `pg_hba.conf` lets
  `karn_jupyter_ro` reach only the database named in
  `KARN_JUPYTER_DATABASE_URL`, over `127.0.0.1`/`::1`, and rejects it
  everywhere else (other databases, the Unix socket). PostgreSQL is
  reloaded, not restarted, when the block changes. The role itself is
  created by hand (`secrets/karn_jupyter/notebooks.env.example` has the
  SQL), with `SELECT` on `bs_*`/`mj_*`/`kt_*` only.
- **nginx** (`/etc/nginx/sites-enabled/<server>.https.conf`, plus
  `conf.d/karn_jupyter.conf` and two snippets):
  - `location /` — `auth_request /_gate/verify`; `401` → `@login`
    (proxied to `/_gate/login` with the path in `X-Original-URI`); the
    rotated gate cookie forwarded with `add_header Set-Cookie … always`;
    Jupyter's token injected (`snippets/karn_jupyter_upstream_auth.conf`,
    root `0600`); WebSocket upgrade, 1 h timeouts, no buffering.
  - requests carrying a foreign `Origin` are refused (`403`): the injected
    token switches Jupyter's XSRF check off, so this check and the gate
    cookie's `SameSite=Lax` are what block cross-site requests.
  - `location /_gate/` and `@login` — `limit_req` 10 r/s per IP, burst 20,
    `429` (§23.4); `location = /_gate/verify` is `internal`.
  - security headers (HSTS, `X-Content-Type-Options`, `X-Frame-Options`,
    `Referrer-Policy`) at server level **and** inside `location /`, since
    its `add_header Set-Cookie` drops inherited headers (case D-7).
  - `nginx -t` runs before every reload (handler); a broken template
    leaves the running nginx untouched.
- **Health checks** (§31.2), after the handlers have run: the gate's own
  `/_gate/health` and JupyterLab's `/api` must answer `200` within ~30 s,
  and a test `python3` kernel must still be alive 15 s after it started
  (then it is removed), or the deploy fails. `/_gate/health` rather than
  a generic `/health`, so another app holding the gate's port can't pass
  for it (first staging deploy: port `8031` was taken, the gate
  crash-looped, nginx answered `500`, and the play still ended
  `failed=0`).

Fails closed: gate or identity down → `auth_request` gets a 5xx → nginx
answers `500`; JupyterLab is never served without a session.

## Variables

| Variable | Required | Default | Meaning |
| --- | --- | --- | --- |
| `karn_jupyter_server_name` | yes | — | The vhost, e.g. `karn-jupyter.barrins-codex.org`. |
| `karn_jupyter_checkout` | yes | — | Monorepo checkout at the commit to deploy (the gate's). |
| `karn_jupyter_gate_port` | yes | — | Port of the gate unit on `127.0.0.1`. |
| `karn_jupyter_token` | yes | — | Jupyter's own token (from `secrets/karn_jupyter/jupyter_token.txt`). |
| `karn_jupyter_notebooks_env` | yes | — | `KEY=VALUE` lines added to Jupyter's environment (`notebooks.env`). |
| `karn_jupyter_database` | yes | — | Database name for the `pg_hba.conf` block (the playbook parses it from the URL). |
| `karn_jupyter_database_role` | no | `karn_jupyter_ro` | The notebooks' read-only role. |
| `karn_jupyter_port` | no | `8888` | JupyterLab's port on `127.0.0.1`. |
| `karn_jupyter_user` | no | `karn_jupyter` | System user running JupyterLab. |
| `karn_jupyter_memory_max` | no | `3G` | systemd `MemoryMax` (kernels included). |

## Operating it

```bash
ansible-playbook karn_jupyter.yml                      # staging identity (default)
ansible-playbook karn_jupyter.yml -e deploy_env=production
systemctl status karn_jupyter karn_jupyter_gate
journalctl -u karn_jupyter -u karn_jupyter_gate -n 100
```

- **Rollback**: re-run with the previous release
  (`-e fastapi_backend_release_tag=<tag>`); gate and Jupyter follow the
  same commit. Notebooks are not touched by a deploy.
- **Known limits**: notebooks can reach the host's other loopback services
  (they hold no credential for them) and the internet; a kernel WebSocket
  opened before a revocation stays open until closed (the gate rechecks on
  the next HTTP request, acceptance case B-4).
