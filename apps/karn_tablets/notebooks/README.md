# Curated notebooks

Notebooks kept here are **curated**: reviewed, outputs cleared, worth
versioning with the pipeline they explore (T9 sub-decision 5). They run
in the `jupyter` dependency group:

```bash
uv sync --group jupyter
uv run jupyter lab
```

Curated notebooks so far:

- [`DEMO/DEMO_01_EN.ipynb`](DEMO/DEMO_01_EN.ipynb): a guided demo of the
  workbench, then of the clustering pipeline step by step.
  [`DEMO/DEMO_01_FR.ipynb`](DEMO/DEMO_01_FR.ipynb) is the same demo, in
  French. On the workbench they live at the same paths (`DEMO/` at the
  root): to update them, upload the new version there (JupyterLab's upload
  button) over the old one. They only read.

Work in progress does not belong here. On the Karn Jupyter workbench
(`karn-jupyter.barrins-codex.org`) it lives in the server's notebooks
directory and is pushed every hour, outputs stripped, to the private
repository `Spigushe/karn-notebooks` (ADR-21, "Notebook retrieval"). Copy a
notebook here by hand once it is worth keeping.

Notebooks read the database through `KARN_JUPYTER_DATABASE_URL`, a
read-only role limited to `bs_*` / `mj_*` / `kt_*`. They never write to
`barrins_api`'s schema. The `jupyter` group ships psycopg 3, the driver
SQLAlchemy 2.1 picks for that bare `postgresql://` URL, so it opens as it
is:

```python
import os

import pandas as pd
import sqlalchemy as sa

engine = sa.create_engine(os.environ["KARN_JUPYTER_DATABASE_URL"])
decks = pd.read_sql("select * from bs_decks limit 10", engine)
```

`karn_tablets` and `dc_calendar` are installed in the same environment,
so their functions import as modules. `karn_tablets`' database helpers
fall back to `KARN_JUPYTER_DATABASE_URL` when `KARN_TABLETS_DATABASE_URL_RO`
is not set, which is the case on the workbench:

```python
from dc_calendar.windowing import rolling_30d_window
from karn_tablets.extract import read_sql

cards = read_sql("select name from mj_cards limit 10")
```
