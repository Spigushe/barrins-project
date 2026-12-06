# identity_gate: Goblin Guide SSO in front of a proxied application

A small FastAPI service that puts a Barrin's sign-in in front of an
application that has none of its own (first consumer: JupyterLab at
`karn-jupyter.barrins-codex.org`). nginx asks the gate about every request
(`auth_request`); the gate answers from a session cookie and, when there is
none, runs the Goblin Guide SSO handoff described in ADR-21
(`docs/content/ops/architecture/decisions.md`) and integration.md §8.8.

The gate is generic: one instance protects one application, named by
`APPLICATION_KEY`. It holds **no access rule**. Who may open the
application is decided by identity alone, from that application's
`applications` row, at every code exchange and every renewal; the gate
only ever receives tokens identity agreed to issue.

## How a request flows

```text
browser ──► nginx ──auth_request──► /_gate/verify
                │                     ├─ 204  allowed ─────────► upstream app
                │                     ├─ 401  no/invalid session ─► @login
                │                     └─ 403  role no longer allowed
                │
@login ──► /_gate/login ──302──► Goblin Guide /sso?app=<key>&state=<random>
                                      │ (user signs in there if needed;
                                      │  identity checks the role rule)
                                      ▼
            /_gate/callback?code=<60 s single-use>&state=<same>
                │  state checked against the __Host-gate_state cookie
                │  code redeemed server-to-server: POST /api/v1/sso/token
                ▼
            302 back to the original path, __Host-gate_session set
```

| Route | Reached by | Does |
| --- | --- | --- |
| `GET /_gate/verify` | nginx only (`internal`) | Verifies the session token locally (RS256 signature via JWKS, `type=app_session`, `aud=<APPLICATION_KEY>`, expiry). Once it is older than `RECHECK_SECONDS`, renews it through `POST /api/v1/sso/refresh`, which re-checks revocation, deactivation and the role rule, and returns the rotated cookie. |
| `GET /_gate/login?next=` | browser, or nginx `@login` | Starts a handoff: random `state` in a 10-minute cookie, redirect to Goblin Guide. `next` may also come from `X-Original-URI`. |
| `GET /_gate/callback?code&state` | browser (from Goblin Guide) | Checks `state`, redeems `code`, sets the session cookie, redirects to `next`. |
| `GET /_gate/logout` | browser | Clears the session cookie, redirects to Goblin Guide. |
| `GET /_gate/health` | monitoring | `{"status": "ok"}`, no identity call. |

There is no OpenAPI/docs endpoint: nothing here is a public API.

## Security properties

- **Fails closed.** Identity or its JWKS unreachable → `/verify` answers
  503 (nginx turns any non-2xx/401/403 into a 500) and the callback shows
  a "sign-in unavailable" page. Nothing is let through on doubt.
- **Revocation delay is bounded** by `RECHECK_SECONDS` (default 600 s):
  sign-out everywhere, deactivation or a lowered role takes effect at the
  next renewal at the latest. The session itself never outlives the
  identity sign-in it came from (`auth_time` + refresh lifetime).
- **Token isolation.** The session token carries `aud=<APPLICATION_KEY>`
  and `type=app_session`: every other Barrin's verifier rejects it, and a
  token minted for another gated application is rejected here.
- **Cookies.** `__Host-gate_session` and `__Host-gate_state`: `Secure`,
  `HttpOnly`, `SameSite=Lax`, `Path=/`, no `Domain`. The `__Host-` prefix
  means a sibling `*.barrins-codex.org` site cannot plant or overwrite
  them. `COOKIE_SECURE=false` (local http only) drops the prefix and
  `Secure`.
- **No open redirect.** `next` must be a same-origin path (`/…`, not
  `//`, `/\`, control characters, nor `/_gate/…`); anything else lands
  on `/`.
- **Login CSRF.** The callback is refused (400) unless `state` matches the
  cookie set by this browser's own `/_gate/login`, compared in constant
  time; identity is not called in that case.
- **Rate-limited** at nginx (`limit_req` on `/_gate/`, §23.4): the gate's
  routes are reachable without a session.

## Configuration

Environment variables (or a `.env` file); see `apps/identity_gate/.env.example`.

| Variable | Required | Meaning |
| --- | --- | --- |
| `APPLICATION_KEY` | yes | Key of the protected application in identity's `applications` table (`^[a-z0-9_]{1,64}$`). |
| `IDENTITY_SERVICE_URL` | yes | Barrin's Identity base URL. |
| `GOBLIN_GUIDE_URL` | yes | Goblin Guide base URL. |
| `SERVICE_CLIENT_ID` / `SERVICE_CLIENT_SECRET` | yes | Service account holding `identity:sso:exchange:<APPLICATION_KEY>`. |
| `RECHECK_SECONDS` | no (600) | Renewal age, 30–3600. |
| `JWKS_CACHE_TTL_SECONDS` | no (3600) | JWKS cache lifetime. |
| `HTTP_TIMEOUT_SECONDS` | no (5.0) | Timeout of each identity call. |
| `COOKIE_SECURE` | no (true) | See above. |

Prerequisites on identity's side, per application:

1. its `applications` row has `sso_redirect_uri` set to
   `https://<host>/_gate/callback` (done by migration for `karn_jupyter`)
   and the role rule identity should enforce;
2. a service account with the scope
   `identity:sso:exchange:<APPLICATION_KEY>` (see the service-accounts
   page of the identity docs), whose credentials go into the gate's
   environment, never into git.

## Running

```bash
uv sync --no-dev
uv run uvicorn app.asgi:app --host 127.0.0.1 --port 8090
```

The gate is stateless apart from a per-process cache of its service token
and of the JWKS, so several workers are fine.

## nginx

The shape of the vhost (the deployed one lives in the `karn_jupyter` Ansible
role). `$upstream` is the protected application.

```nginx
# http {} context
limit_req_zone $binary_remote_addr zone=gate:10m rate=10r/s;

server {
    # ... TLS, security headers ...

    location /_gate/ {
        limit_req zone=gate burst=20 nodelay;
        proxy_pass http://127.0.0.1:8090;
    }

    # Not reachable from the browser: exact match wins over /_gate/.
    location = /_gate/verify {
        internal;
        proxy_pass http://127.0.0.1:8090;
        proxy_pass_request_body off;
        proxy_set_header Content-Length "";
    }

    location @login {
        rewrite ^ /_gate/login? break;
        proxy_set_header X-Original-URI $request_uri;
        proxy_pass http://127.0.0.1:8090;
    }

    location / {
        auth_request /_gate/verify;
        error_page 401 = @login;

        # Forward a renewed session cookie (empty value = no header).
        auth_request_set $gate_cookie $upstream_http_set_cookie;
        add_header Set-Cookie $gate_cookie always;
        # add_header here replaces every server-level add_header:
        # repeat the security headers (HSTS, nosniff, ...) in this block.

        proxy_pass http://$upstream;
        # WebSocket upgrade, upstream credential injection, ...
    }
}
```

The protected application keeps its own authentication switched on and
bound to `127.0.0.1`; nginx injects its credential, so bypassing nginx on
the host does not bypass sign-in.

## Development

```bash
uv sync --all-groups
uv run ruff check . && uv run ruff format --check .
uv run bandit -q -c pyproject.toml -r app -ll
uv run ty check
uv run pytest        # identity is mocked with respx; coverage gate 92 %
```
