# karn_notebooks_sync

Pushes the notebooks of the **Karn Jupyter workbench** to the private
repository `Spigushe/karn-notebooks`, with **outputs stripped** (T9
sub-decision 5, ADR-21 "Notebook retrieval"). One-way: server →
repository. A notebook comes back to the server through JupyterLab's upload.

Used by `karn_jupyter.yml` as its **first role**, so every redeploy or
version bump is preceded by a sync, and a failed push stops the play before
anything is touched.

## What it sets up

- **Deploy key, generated on the host** (`/var/lib/karn_notebooks_sync/deploy_key`,
  ed25519, root `0600`). It never leaves the server and has no copy under
  `secrets/`. Add its public half to the repository once, with write access
  (see "First run"). If the host is rebuilt, a new key is generated: add the
  new one and remove the old one.
- **GitHub's SSH host keys pinned** (`known_hosts`), fetched over HTTPS from
  `https://api.github.com/meta` on every run; `StrictHostKeyChecking=yes`.
- **`/usr/local/lib/karn_notebooks_sync/karn_notebooks_sync.py`**: standard
  library only (§22), runs on the host's system Python. It:
  - reads `/var/lib/karn_jupyter/notebooks` (JupyterLab's root) and keeps
    `*.ipynb`, `*.py` and `*.md` only; hidden files and folders
    (`.ipynb_checkpoints`, `.virtual_documents`, …), data files and files
    over 5 MB are never synced;
  - never follows a symbolic link and only reads regular files owned by
    `karn_jupyter`, so a notebook user cannot make it read anything else;
  - clears every cell output and execution count (and widget state) in the
    pushed copy; the server copy keeps its outputs;
  - mirrors the result into the repository's `notebooks/` folder: a notebook
    deleted on the server is deleted there too (history keeps it); the
    repository's README is left alone;
  - commits only when something changed, then pushes. An unreadable folder,
    a git error or a rejected push fails the run without touching the
    notebooks.
- **`karn_notebooks_sync.service`** (`Type=oneshot`): runs as root with
  every capability dropped except `CAP_DAC_READ_SEARCH` (to read the
  `karn_jupyter` user's `0700` folder), `ProtectSystem=strict`, only
  `/var/lib/karn_notebooks_sync` writable, `ProtectHome=yes`.
- **`karn_notebooks_sync.timer`**: hourly (`Persistent=true`, up to 2 min of
  random delay).
- `/var/lib/karn_notebooks_sync` is root `0700`, and the `karn_jupyter`
  unit lists it in `InaccessiblePaths`: no notebook can read the key or the
  clone (acceptance case I-7).

## First run

The key does not exist on GitHub yet, so the first sync fails and the play
stops with the public key in its message. Add it at
`https://github.com/Spigushe/karn-notebooks/settings/keys/new`, tick
**Allow write access**, and run the playbook again. To print the key at any
time:

```bash
sudo cat /var/lib/karn_notebooks_sync/deploy_key.pub
```

## Variables

| Variable | Required | Default | Meaning |
| --- | --- | --- | --- |
| `karn_notebooks_sync_repo` | no | `Spigushe/karn-notebooks` | Repository pushed to (`owner/name`). |
| `karn_notebooks_sync_branch` | no | `main` | Branch pushed to. |
| `karn_notebooks_sync_source_dir` | no | `/var/lib/karn_jupyter/notebooks` | Folder synced (JupyterLab's root). |
| `karn_notebooks_sync_source_owner` | no | `karn_jupyter` | Only files owned by this user are read. |

## Operating it

```bash
sudo systemctl start karn_notebooks_sync.service    # sync now (waits for the end)
ansible-playbook karn_jupyter.yml --tags notebooks-sync   # same, from your machine
systemctl list-timers karn_notebooks_sync.timer     # next run
journalctl -u karn_notebooks_sync -n 30 --no-pager
```

The script's tests (POSIX: symbolic links, file owners, a local git repository)
run in the `ops` CI job:

```bash
python3 -m unittest discover -s ops/my-server/roles/karn_notebooks_sync/tests -v
```

Known limit: `.py` and `.md` files are pushed as written. A credential
typed into one would reach the repository; notebooks read the database URL
from the environment (`KARN_JUPYTER_DATABASE_URL`) instead.
