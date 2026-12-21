# Gated applications

Some applications have no authentication of their own. JupyterLab is the
first: the Karn Jupyter workbench at `karn-jupyter.barrins-codex.org`
(T9). They are put behind an **identity gate** and signed in through
Goblin Guide, so the ecosystem keeps a single login UI
([ADR-21](../architecture/decisions.md#adr-21-goblin-guide-sso-code-handoff-session-return-for-spas)).
This page lists the boundaries that protect such an application and where
each one is enforced. The wire contract is in the identity
[integration contract](../../back/barrins_identity/integration.md), §4.10
and §8.8.

## Who may open the application

Decided by `barrins_identity` alone, from the application's
`applications` row (`karn_jupyter`: `ml_developer` and above). The rule is
checked when the handoff code is issued, when it is redeemed, and at every
session renewal (every 10 minutes by default). Neither the gate, nor nginx,
nor the Ansible role repeat the threshold: changing who may enter is a
change to that row, nothing else.

## Request path

```text
browser ──HTTPS──> nginx ──auth_request──> identity gate (127.0.0.1:8041)
                     │                         │
                     │ 204 allow / 401 login   └─> barrins_identity (JWKS, /sso/refresh)
                     │ 403 deny / 5xx -> 500
                     v
               JupyterLab (127.0.0.1:8888)
```

| Boundary | Enforced by | Notes |
| --- | --- | --- |
| Session | gate: `__Host-gate_session` cookie (`HttpOnly`, `Secure`, `SameSite=Lax`, host-only) | Holds an app session token (`type="app_session"`, `aud=<key>`), useless as a bearer anywhere else. |
| Every request checked | nginx `auth_request` to `/_gate/verify` | Fails closed: gate or identity down gives `500`, never the application. |
| Cross-site requests | nginx: requests whose `Origin` is not the site itself get `403` | Needed because nginx injects Jupyter's token, which switches Jupyter's own XSRF check off. |
| Application credential | nginx injects Jupyter's token (`Authorization`), from a root `0600` snippet | Anything on the host that bypasses nginx still meets Jupyter's token. |
| Rate limiting (§23.4) | nginx `limit_req` on `/_gate/` and the login redirect: 10 r/s per IP, burst 20, `429` | The gate's routes are reachable without a session. |
| Security headers (§29.1) | nginx: HSTS, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy` | Repeated inside `location /`, whose `add_header Set-Cookie` would otherwise drop them. |

## The process

JupyterLab runs code for every authorized user, so the host treats it as
untrusted:

- **Dedicated system user** `karn_jupyter`, no shell, its home
  `/var/lib/karn_jupyter` in mode `0700`.
- **systemd confinement**: read-only system (`ProtectSystem=strict`), no
  `/home` (other applications' checkouts, `.env` files and the GitHub token
  are invisible), no capabilities, a system-call filter, private `/tmp` and
  devices, `MemoryMax`, `TasksMax`. The Docker socket, Let's Encrypt and
  PostgreSQL data directories, and the notebook sync's folder are
  inaccessible.
- **Code is read-only**: the environment is exported from the monorepo
  checkout without `.git` (no GitHub token on disk) into root-owned
  `/opt/karn_jupyter`; notebooks cannot `pip install`.
- **Database**: a dedicated read-only role, `karn_jupyter_ro`, with
  `SELECT` on `bs_*` / `mj_*` / `kt_*` only. A `pg_hba.conf` block lets it
  reach its one database over `127.0.0.1` and rejects it everywhere else.

Accepted limits: notebooks can reach the host's other loopback services
(they hold no credential for them) and the internet; a kernel WebSocket
opened before a revocation stays open until it closes (the next HTTP
request is checked again).

## Secrets

| Secret | Lives | Readable by |
| --- | --- | --- |
| Gate service account (`identity:sso:exchange:karn_jupyter`) | `secrets/karn_jupyter/gate.<env>.env` on the operator's machine, the gate's `.env` on the host | the gate's unit |
| Jupyter's token | `secrets/karn_jupyter/jupyter_token.txt`, `/etc/karn_jupyter/jupyter.env`, the nginx snippet | root (and the JupyterLab process) |
| `karn_jupyter_ro` password | `secrets/karn_jupyter/notebooks.env`, Jupyter's environment | every notebook, by design: it is read-only |
| Notebook sync deploy key | generated on the host, `/var/lib/karn_notebooks_sync` (root `0700`) | root only; never leaves the server |

See [Secrets Management](secrets.md) and `ops/my-server/secrets/README.md`.

## Notebook backup

Notebooks are pushed every hour, and before every deploy, to the private
repository `Spigushe/karn-notebooks`, outputs stripped, by a root unit with
a single capability (reading the notebooks folder). It never follows a link
and reads only files owned by `karn_jupyter`. See the
[Karn Notebooks Sync](../roles/karn_notebooks_sync/index.md) role.

## Deploy-time checks

`karn_jupyter.yml` fails, rather than reporting success, when the gate does
not answer on its own `/_gate/health`, when JupyterLab does not answer, or
when a test Python kernel does not survive its start. Each check comes from
an incident of the first staging deploy (2026-12-06): a port already held by
another service, then kernels killed by the confinement. See the
[Karn Jupyter](../roles/karn_jupyter/index.md) role.
