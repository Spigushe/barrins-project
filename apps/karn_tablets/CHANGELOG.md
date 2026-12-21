# Changelog

Format: Keep a Changelog + Semantic Versioning — see the Changelog
section of the docs site for details.

## [2.1.0] - 2026-12-21

### Added

- `jupyter` dependency group (`jupyterlab`, `matplotlib`) and a
  `notebooks/` directory for curated notebooks (T9, ADR-21). The
  pipeline's runtime dependencies are unchanged; the Karn Jupyter
  workbench installs `--group jupyter` on top of them.
- `psycopg[binary]` (psycopg 3) in the `jupyter` group, so a notebook can
  open the workbench's database URL as it is
  (`create_engine(os.environ["KARN_JUPYTER_DATABASE_URL"])`, pandas
  `read_sql`). SQLAlchemy 2.1 maps a bare `postgresql://` URL to
  psycopg 3, which only psycopg2 was installed for (T9 acceptance,
  observation O4). The pipeline keeps psycopg2 and its own driver pin.
- `notebooks/DEMO/DEMO_01_EN.ipynb`: a guided demo of the Karn Jupyter
  workbench (the rules of the place, a first query and chart, the project
  packages as modules), then the clustering pipeline step by step on a
  real window. Read-only; pushes nothing (T9). French copy:
  `notebooks/DEMO/DEMO_01_FR.ipynb`.

### Changed

- `config.database_url()` falls back to `KARN_JUPYTER_DATABASE_URL` when
  `KARN_TABLETS_DATABASE_URL_RO` is unset, so `extract`'s helpers work
  from a Karn Jupyter notebook as they are (T9). The scheduled job sets
  `KARN_TABLETS_DATABASE_URL_RO`, which still wins.

## [2.0.0] "Morningtide" - 2026-09-06

### Added

- Initial project scaffold (`pyproject.toml`, package layout, tooling).
- `windowing`: rolling-30-day and banlist-period window resolution, with
  the banlist-period boundary math (last Tuesday of an odd month -> last
  Monday of the following odd month, including year rollover) isolated
  and independently tested.
- `extract`: read-only extraction of Duel Commander decks from `bs_*`,
  resolving `bs_deck_cards.card_name` against `mj_cards` (T2's schema has
  no FK between the two).
- `features`: per-card and per-deck feature engineering, including
  oracle-text functional classification (Removal, Card Draw, Ramp,
  Tutor, Board Wipe, ...) — adapted from a prior, unmerged attempt at
  this problem (`barrins-archive/barrins_api/app/services/ml/`).
- `clustering`: KMeans/DBSCAN/GaussianMixture over a PCA-reduced feature
  space, with automatic cluster-count selection (silhouette score / BIC).
- `aggregation`/`aggregation_advanced`: frequency-based representative
  decklist synthesis, prototype-deck selection, consensus aggregation,
  temporal decay weighting.
- `pipeline`: orchestrates one clustering run end-to-end and builds the
  push payload, with §45.2 provenance (pipeline version, generated-at).
- `push`: posts a run's result to `barrins_api`'s
  `POST /internal/karn/ingest`.
- `__main__`: `karn-tablets` CLI, the systemd-timer entry point.
- Deployment (T8): `ops/my-server/karn_tablets.yml` + the `karn_tablets`
  Ansible role run this pipeline as a daily `systemd`-timer job on the
  VPS (03:00 UTC, `Persistent`), `deploy_env` staging/production
  side-by-side. The shared `KARN_INGEST_TOKEN` is provisioned by the
  `karn_ingest_token` role; `KARN_TABLETS_DATABASE_URL_RO` points at a
  hand-created read-only Postgres role. See
  `ops/my-server/roles/karn_tablets/README.md`.
- CI: a `karn` job in `.github/workflows/CI.yml`
  (`apps/karn_tablets/**` / `apps/dc_calendar/**` paths-filter) running
  `ruff` / `ty` / `pytest`.

## [1.0.0] "WorldWake" - 2026-07-24

Nothing yet.
