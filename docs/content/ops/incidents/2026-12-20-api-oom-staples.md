# Incident: Unfiltered Tolaria News staples request OOM-froze the host (prod)

## Status tracking

| Field | Value |
| --- | --- |
| Status | **Resolved** 2026-12-21 -- service self-recovered 2026-12-20 ~09:54 UTC; code fixes released in v2.1.0 and deployed to production, swap and `MemoryMax=` live on the host. Non-blocking follow-ups below. |
| Severity | Major -- every site on `146.59.146.57` (all Barrin's vhosts, SSH included) timed out for ~10 minutes |
| Detected | 2026-12-20, external uptime monitor: Amsterdam, London and Frankfurt probes all `Timeout (10 sec)` from 09:44 to 09:54 UTC (10:44-10:54 Paris) |
| Service restored | 2026-12-20 09:53:27 UTC -- systemd restarted `api.service` after the kernel OOM-killed it |
| Area | `barrins_api` Tolaria News BFF (`GET /bff/tolaria-news/decks/staples`); host memory (no swap, no per-service limit) |
| Owner | Agent 1 (`list_staples` rewrite, docs routes, connection pool); Agent 3 (swap, `MemoryMax=`) |

## Summary

A crawler read production's public `/openapi.json` and called every route
it listed. One of them, `GET /bff/tolaria-news/decks/staples` with no
query parameters, pooled every Duel Commander deck since 2015-11-01 and
loaded each of their mainboard lines as an ORM object to count card
frequency in Python. The API process grew to 2.45 GB and four of its
PostgreSQL backends to ~650 MB each. The host has 7.8 GB of RAM and had no
swap: once RAM was full the kernel evicted every program's code pages and
the whole host thrashed for ~9 minutes until the global OOM killer killed
`api.service`. systemd restarted it within seconds.

Nothing was compromised: every probe for secrets (`/.env`,
`/.git/config`, `config.js`, ...) got a `404`, every authenticated route a
`401`.

## Evidence

Kernel OOM report (09:53:23), memory per process (RSS, 4 KiB pages
converted):

| process | memory |
| --- | --- |
| `uvicorn` PID 1221482 -- `api.service`, production, up since 2026-11-19 | **2.45 GB** (killed) |
| its 4 PostgreSQL backends (`barrins_api`) | **2.6 GB** (~650 MB each) |
| another `barrins_api` backend | 0.55 GB |
| Karn Jupyter kernel | 0.72 GB |
| staging API + its 5 backends | ~1 GB |
| everything else | < 1 GB |

`Free swap = 0kB`, `Total swap = 0kB`, `active_file:684kB` (page cache
gone). PostgreSQL's shared memory was only 147 MB, so the backends' size
was private memory kept after a heavy result set.

nginx access log (journald), last requests before the freeze:

```text
09:43:08  GET /openapi.json                    200  (crawler 34.96.61.31)
09:43:08-09:43:14  ~45 GETs: every listed route, plus /.env, /.git/config, ...
09:43:17  GET /bff/tolaria-news/decks/staples  499  (client gave up)
09:43:19  GET /bff/tolaria-news/decks/staples  301
```

The 499 only means the client disconnected: the handler kept running.

No log line at all after 09:43:19 until the OOM kill.

## Timeline (UTC)

| time | event |
| --- | --- |
| 2026-11-19 22:19 | `api.service` started (PID 1221482) |
| 2026-12-20 04:26-04:28 | daily MTGJSON import, successful (885 sets, 116,168 cards) |
| 09:43:08 | crawler fetches `/openapi.json`, then walks the routes |
| 09:43:17 | unfiltered `/decks/staples` request; client disconnects (`499`), computation continues |
| ~09:44 | RAM exhausted; host thrashes; monitors start timing out |
| 09:53:23 | kernel OOM killer kills `api.service` (`oom-kill`); nginx `Connection refused` |
| 09:53:24 | systemd restarts it (`Restart=always`) |
| 09:53:27 | new API process up; monitors green from ~09:54 |

## Root cause

`list_staples` (`apps/barrins_api/app/services/tolaria_news/decks.py`)
selected every pooled mainboard `BSDeckCard` row as an ORM object, resolved
each line against `mj_cards`, then counted distinct decks per card in
Python, to return at most 60 rows. Its memory grew with the number of
pooled deck lines. With no `date_from`, the window starts at 2015-11-01
and pools every MTGO event plus every MTGTop8 event over 80 players. The
route is public by design (Tolaria News has no accounts).

Contributing factors:

- **No swap.** A full RAM froze the host instead of slowing it down,
  which turned one process's problem into a whole-host outage.
- **No per-service memory limit.** The global OOM killer was the only
  backstop, and it took ~9 minutes to act.
- **Long-lived pooled connections.** SQLAlchemy kept the same PostgreSQL
  backends for the API's whole life; each kept the memory the big result
  set made it allocate.
- **Public `/docs` and `/openapi.json`** handed the crawler a list of
  every route.
- A client disconnect does not cancel a FastAPI handler, so the `499`
  did not stop the work.

Ruled out: the MTGJSON import (ended 5 h earlier), Karn Jupyter
(0.72 GB, under its 3G `MemoryMax`), the hosting provider (no reboot,
uptime 150 days). The existing nginx `limit_req` on `/bff/tolaria-news`
(20 r/s, burst 80) was not hit: the crawler made ~5 requests per second,
and a single request was enough.

## Resolution

- [x] `list_staples` rewritten (branch `proj/tolaria-staples-memory`,
  `fix(api): aggregate Tolaria News staples in Postgres ...`): Postgres
  returns one row per distinct card name with its distinct-deck count;
  `mj_cards` rows are loaded only for candidates, 200 names at a time, and
  the walk stops once the top 60 is settled; the tournament filter stays a
  subquery (no Python list of ids, no asyncpg bind-parameter cap). API
  contract unchanged; 5 new tests. Measured on `barrins_api_staging`
  (2,495 decks, 230,114 deck-card lines): unfiltered request 2.1 s and
  3.4 MB of Python memory at peak; worst case (both floors at 0) 8.9 s,
  40 MB. Memory no longer grows with the window; time still does.
- [x] `/docs`, `/redoc`, `/openapi.json` not served in production, on
  `barrins_api` and on `barrins_identity`; `GET /` answers `404` there
  instead of redirecting to `/docs` (same branch).
- [x] `pool_recycle=1800` on `barrins_api`'s engine, so backends that grew
  are closed within 30 minutes (same branch).
- [x] `roles/swap/` (2G, `vm.swappiness=10`) and `MemoryMax=` on every
  `fastapi_backend` unit (default `1G`, `barrins_api` `3G`) --
  branch `proj/ops-memory-limits`, value raised on
  `proj/ops-api-memory-max`.
- [x] Released in **v2.1.0** (tag on `main`, 2026-12-21) and deployed to
  production pinned to that tag, after a fresh `postgres_backup` run:
  `barrins_identity` (SSO migration `b8c9d0e1f2a3`), `barrins_api`,
  Goblin Guide, Tamiyo Scroll, Tolaria News and the docs site. Checked
  after the deploy: `api` and `identity` on `v2.1.0`; `MemoryMax` 3G on
  `api` and `api-staging`, 1G on `identity` and `identity-staging`;
  `/openapi.json` answers `404` on both production APIs; an unfiltered
  `GET /bff/tolaria-news/decks/staples` answers `200` in 4.2 s (36-41 s
  for the same route on the old code, 2026-12-20); `/health` ok.

## Follow-ups

- [x] Release and deploy `barrins_api` with the three code fixes, and
  `barrins_identity` with its hidden docs: v2.1.0, 2026-12-21 (see
  Resolution).
- [x] Calibrate `barrins_api`'s `MemoryMax` (2026-12-21): `memory.peak`
  was 2.52 GB since the 2026-12-20 09:53 restart, with `oom_kill 0` in
  `memory.events` (the cgroup was recreated at the restart, so this is
  normal operation, MTGJSON import included, not the incident) and
  ~0.5 GB of anon memory at rest. The first value, `1536M`, would have
  killed the API; raised to `3G`. `identity.service` peaked at 159 MB,
  well under its `1G` default.
- [x] `ansible-playbook setup.yml --tags swap` on the host (2026-12-21):
  2 GiB swap active, `vm.swappiness=10`.
- [x] What drove `api.service` to 2.52 GB after the restart: the old
  `list_staples` served 8 `/decks/staples` requests of 36-41 s each
  between 18:21 and 21:19 UTC on 2026-12-20, and the MTGJSON import
  (`POST /api/v1/mtgjson/import`) took 126.5 s at 04:13 on 2026-12-21.
  `memory.peak` cannot tell them apart; the incident's single staples
  request reached 2.45 GB, so staples is the likely source.
- [ ] A few days after the v2.1.0 deploy of 2026-12-21 (it restarted the
  unit and reset `memory.peak`), re-read `memory.peak` to size
  `MemoryMax` on the new code, MTGJSON import included.
- [x] `MemoryMax=` applied by each unit's own playbook on 2026-12-21:
  `barrins_api.yml` and `barrins_identity.yml`, both environments.
- [ ] The Karn Jupyter gate (`karn_jupyter_gate`) gets its `1G`
  `MemoryMax=` at the next `karn_jupyter.yml` run.
- [ ] Review the other public Tolaria News routes for the same
  load-every-line pattern (`resolved_cards` is shared with
  `tournaments`; `/decks/commanders` took 3 s for the crawler).
- [ ] Decide whether staples needs a response cache or a tighter
  per-route limit: its cost is now Postgres CPU, still proportional to
  the window on production's full history.
- [ ] `barrins_identity`'s password and username rules are documented as
  readable by consumers from `GET /openapi.json` (comment in
  `app/schemas/auth.py`, `front/goblin_guide/bootstrap.md`,
  `back/barrins_api/auth_roles.md`); in production that route now answers
  `404`. No frontend reads it at runtime; reword those references to
  point at staging's `/openapi.json` or at the schema module itself.
- [ ] Post-deploy checks can no longer read production's `/openapi.json`
  (the 2026-09-06 incident did); use staging's.
- [ ] Unrelated, seen during the investigation: `barrins-codex.org`,
  `www.`, `my-app.` and `my-api.` have no vhost and fall through to the
  default server (a `*.spigushe.com` certificate, `404`).
