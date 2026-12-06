# Curated notebooks

Notebooks kept here are **curated**: reviewed, outputs cleared, worth
versioning with the pipeline they explore (T9 sub-decision 5). They run
in the `jupyter` dependency group:

```bash
uv sync --group jupyter
uv run jupyter lab
```

Work in progress does not belong here. On the Karn Jupyter workbench
(`karn-jupyter.barrins-codex.org`) it lives in the server's notebooks
directory and is pushed every hour, outputs stripped, to the private
repository `Spigushe/karn-notebooks` (ADR-21, "Notebook retrieval"). Copy a
notebook here by hand once it is worth keeping.

Notebooks read the database through `KARN_JUPYTER_DATABASE_URL`, a
read-only role limited to `bs_*` / `mj_*` / `kt_*`. They never write to
`barrins_api`'s schema.
