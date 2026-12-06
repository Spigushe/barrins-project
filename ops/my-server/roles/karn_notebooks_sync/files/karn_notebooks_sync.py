#!/usr/bin/env python3
"""Push the Karn Jupyter notebooks, outputs stripped, to their repository.

One-way sync (server -> repository) run by the `karn_notebooks_sync`
systemd unit: every hour (timer), on demand, and first in every
`karn_jupyter.yml` run (T9 sub-decision 5, ADR-21 "Notebook retrieval").

The unit runs it as root with every capability dropped except
CAP_DAC_READ_SEARCH, only so it can read a directory owned by the
JupyterLab service user. Everything in that directory is written by
notebook users, so none of it is trusted:

- symbolic links are never followed, and only regular files owned by that
  user are read: a link or a hard link cannot point the sync at a file
  only root may read;
- only `*.ipynb`, `*.py` and `*.md` files are synced; hidden files and
  folders (`.ipynb_checkpoints`, `.virtual_documents`, ...) and data files
  never are;
- every notebook is rewritten with its outputs and execution counts
  cleared. The server copy keeps its outputs.

The notebooks are mirrored into one sub-directory of the checkout, so a
notebook deleted on the server is deleted in the repository too (history
keeps it), while the repository's own files (its README) are left alone.

Standard library only (§22), compatible with the host's system Python.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import pwd
import stat
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger("karn_notebooks_sync")

SYNCED_SUFFIXES = (".ipynb", ".py", ".md")
MAX_FILE_BYTES = 5 * 1024 * 1024
COMMIT_NAME = "karn_notebooks_sync"
COMMIT_EMAIL = "karn_notebooks_sync@localhost"


def strip_outputs(raw: bytes) -> bytes:
    """Return the notebook with every output and execution count cleared.

    Raises ValueError (not JSON) or TypeError (not a notebook's shape). The result is written the
    way Jupyter writes notebooks (sorted keys, one-space indent) so that a
    notebook saved again without changes gives the same bytes.
    """
    notebook = json.loads(raw)
    if not isinstance(notebook, dict) or not isinstance(notebook.get("cells"), list):
        raise TypeError("not a notebook: no cell list")
    for cell in notebook["cells"]:
        if not isinstance(cell, dict):
            raise TypeError("not a notebook: a cell is not an object")
        if cell.get("cell_type") == "code":
            cell["outputs"] = []
            cell["execution_count"] = None
        cell_metadata = cell.get("metadata")
        if isinstance(cell_metadata, dict):
            cell_metadata.pop("execution", None)
    notebook_metadata = notebook.get("metadata")
    if isinstance(notebook_metadata, dict):
        # Widget state is output too, and can be large.
        notebook_metadata.pop("widgets", None)
    text = json.dumps(notebook, indent=1, sort_keys=True, ensure_ascii=False)
    return (text + "\n").encode("utf-8")


def read_owned_file(path: Path, owner_uid: int) -> bytes | None:
    """Read `path` if it is a regular file owned by `owner_uid`, else None.

    O_NOFOLLOW refuses a symbolic link; the ownership check refuses a hard
    link to someone else's file; O_NONBLOCK keeps a FIFO from blocking.
    """
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        logger.warning("Skipped %s: %s", path, exc.strerror or exc)
        return None
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            logger.warning("Skipped %s: not a regular file", path)
            return None
        if info.st_uid != owner_uid:
            logger.warning("Skipped %s: not owned by the notebooks' user", path)
            return None
        if info.st_size > MAX_FILE_BYTES:
            logger.warning("Skipped %s: larger than %d bytes", path, MAX_FILE_BYTES)
            return None
        return handle.read(MAX_FILE_BYTES + 1)


def _raise(error: OSError) -> None:
    # An unreadable folder must stop the sync: skipping it would delete its
    # notebooks from the repository.
    raise error


def collect(source: Path, owner_uid: int) -> dict[str, bytes]:
    """Map each synced file's path (relative, POSIX) to the bytes to push."""
    files: dict[str, bytes] = {}
    for root, dirs, names in os.walk(source, onerror=_raise):
        root_path = Path(root)
        dirs[:] = sorted(
            name
            for name in dirs
            if not name.startswith(".") and not (root_path / name).is_symlink()
        )
        for name in sorted(names):
            if name.startswith(".") or not name.endswith(SYNCED_SUFFIXES):
                continue
            path = root_path / name
            content = read_owned_file(path, owner_uid)
            if content is None:
                continue
            if name.endswith(".ipynb"):
                try:
                    content = strip_outputs(content)
                except (ValueError, TypeError) as exc:
                    logger.warning("Skipped %s: unreadable notebook (%s)", path, exc)
                    continue
            files[path.relative_to(source).as_posix()] = content
    return files


def mirror(files: dict[str, bytes], target: Path) -> None:
    """Make `target` hold exactly `files`: write changes, delete the rest."""
    target.mkdir(parents=True, exist_ok=True)
    existing = {
        path.relative_to(target).as_posix()
        for path in target.rglob("*")
        if path.is_file() or path.is_symlink()
    }
    for relative in sorted(existing - files.keys()):
        (target / relative).unlink()
    for relative, content in files.items():
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not destination.is_file() or destination.read_bytes() != content:
            destination.write_bytes(content)
    directories = sorted(
        (path for path in target.rglob("*") if path.is_dir()),
        key=lambda path: len(path.parts),
        reverse=True,
    )
    for directory in directories:
        if not any(directory.iterdir()):
            directory.rmdir()


def run_git(*args: str, cwd: Path | None = None) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def prepare_checkout(checkout: Path, remote: str, branch: str) -> None:
    """Clone, or reset the existing checkout to the remote branch.

    The server is the only writer: anything left over from a failed run
    (a commit that was never pushed) is dropped and rebuilt from the
    notebooks.
    """
    if (checkout / ".git").is_dir():
        run_git("remote", "set-url", "origin", remote, cwd=checkout)
        run_git("fetch", "--quiet", "origin", branch, cwd=checkout)
        run_git(
            "checkout",
            "--quiet",
            "--force",
            "-B",
            branch,
            f"origin/{branch}",
            cwd=checkout,
        )
        run_git("clean", "--quiet", "-fdx", cwd=checkout)
    else:
        run_git("clone", "--quiet", "--branch", branch, remote, str(checkout))


def commit_and_push(checkout: Path, branch: str, file_count: int) -> bool:
    """Commit and push what changed. Returns False when nothing did."""
    run_git("add", "--all", cwd=checkout)
    diff = subprocess.run(
        ["git", "diff", "--cached", "--quiet"], cwd=checkout, check=False
    )
    if diff.returncode == 0:
        return False
    if diff.returncode != 1:
        raise subprocess.CalledProcessError(diff.returncode, diff.args)
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    run_git(
        "-c",
        f"user.name={COMMIT_NAME}",
        "-c",
        f"user.email={COMMIT_EMAIL}",
        "commit",
        "--quiet",
        "-m",
        f"sync: {file_count} file(s) from the Karn Jupyter workbench, {stamp}",
        cwd=checkout,
    )
    run_git("push", "--quiet", "origin", f"HEAD:{branch}", cwd=checkout)
    return True


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--source", required=True, type=Path, help="notebooks directory"
    )
    parser.add_argument("--owner", required=True, help="user owning the notebooks")
    parser.add_argument("--checkout", required=True, type=Path, help="local clone")
    parser.add_argument("--remote", required=True, help="repository URL")
    parser.add_argument("--branch", default="main")
    parser.add_argument(
        "--subdir", default="notebooks", help="folder of the repository mirrored"
    )
    args = parser.parse_args(argv)
    subdir = Path(args.subdir)
    if (
        not subdir.parts
        or subdir.is_absolute()
        or any(part in ("..", ".git") for part in subdir.parts)
    ):
        parser.error("--subdir must be a plain folder name inside the repository")
    return args


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    args = parse_args(argv)

    if not args.source.is_dir():
        logger.info("%s does not exist yet: nothing to sync", args.source)
        return 0
    try:
        owner_uid = pwd.getpwnam(args.owner).pw_uid
    except KeyError:
        logger.info("User %s does not exist yet: nothing to sync", args.owner)
        return 0

    try:
        # Read everything first: a failure here leaves the checkout untouched.
        files = collect(args.source, owner_uid)
        prepare_checkout(args.checkout, args.remote, args.branch)
        mirror(files, args.checkout / args.subdir)
        pushed = commit_and_push(args.checkout, args.branch, len(files))
    except subprocess.CalledProcessError as exc:
        command = " ".join(str(part) for part in exc.cmd[:2])
        detail = (exc.stderr or "").strip() if isinstance(exc.stderr, str) else ""
        logger.error("%s failed (exit %s): %s", command, exc.returncode, detail)
        return 1
    except OSError as exc:
        logger.error("Sync failed: %s", exc)
        return 1

    if pushed:
        logger.info("Pushed %d file(s) to %s", len(files), args.branch)
    else:
        logger.info("No change since the last sync (%d file(s))", len(files))
    return 0


if __name__ == "__main__":
    sys.exit(main())
