"""Tests for the notebook sync script (POSIX only: symlinks, uids, git).

Run from the repository root:
    python3 -m unittest discover -s ops/my-server/roles/karn_notebooks_sync/tests -v
"""

from __future__ import annotations

import json
import os
import pwd
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "files"))

import karn_notebooks_sync as sync

OWNER_UID = os.getuid()
OWNER_NAME = pwd.getpwuid(OWNER_UID).pw_name


def notebook_bytes() -> bytes:
    notebook = {
        "cells": [
            {
                "cell_type": "code",
                "execution_count": 7,
                "metadata": {"execution": {"iopub.status.busy": "x"}},
                "outputs": [
                    {"output_type": "stream", "name": "stdout", "text": "42\n"}
                ],
                "source": ["print(42)"],
            },
            {"cell_type": "markdown", "metadata": {}, "source": ["# Title"]},
        ],
        "metadata": {"widgets": {"state": {}}, "kernelspec": {"name": "python3"}},
        "nbformat": 4,
        "nbformat_minor": 5,
    }
    return json.dumps(notebook).encode()


def git(*args: str, cwd: Path) -> str:
    result = subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    )
    return result.stdout.strip()


class StripOutputsTest(unittest.TestCase):
    def test_clears_outputs_and_counts_and_keeps_sources(self) -> None:
        stripped = json.loads(sync.strip_outputs(notebook_bytes()))
        code, markdown = stripped["cells"]
        self.assertEqual(code["outputs"], [])
        self.assertIsNone(code["execution_count"])
        self.assertNotIn("execution", code["metadata"])
        self.assertEqual(code["source"], ["print(42)"])
        self.assertEqual(markdown["source"], ["# Title"])
        self.assertNotIn("widgets", stripped["metadata"])
        self.assertEqual(stripped["metadata"]["kernelspec"], {"name": "python3"})

    def test_is_stable(self) -> None:
        once = sync.strip_outputs(notebook_bytes())
        self.assertEqual(sync.strip_outputs(once), once)

    def test_rejects_what_is_not_a_notebook(self) -> None:
        for raw in (b"not json", b"[]", b'{"cells": {}}', b'{"cells": [1]}', b"\xff"):
            with self.subTest(raw=raw), self.assertRaises((ValueError, TypeError)):
                sync.strip_outputs(raw)


class CollectTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.source = self.tmp / "notebooks"
        (self.source / "sub").mkdir(parents=True)
        (self.source / ".ipynb_checkpoints").mkdir()
        (self.source / "nb.ipynb").write_bytes(notebook_bytes())
        (self.source / "sub" / "deep.ipynb").write_bytes(notebook_bytes())
        (self.source / "helpers.py").write_text("X = 1\n")
        (self.source / "notes.md").write_text("# Notes\n")
        (self.source / "data.csv").write_text("a,b\n")
        (self.source / ".hidden.py").write_text("secret\n")
        (self.source / ".ipynb_checkpoints" / "nb-checkpoint.ipynb").write_bytes(
            notebook_bytes()
        )
        (self.source / "broken.ipynb").write_text("{ not json")

    def tearDown(self) -> None:
        subprocess.run(["rm", "-rf", str(self.tmp)], check=True)

    def test_keeps_only_owned_notebooks_scripts_and_notes(self) -> None:
        files = sync.collect(self.source, OWNER_UID)
        self.assertEqual(
            sorted(files), ["helpers.py", "nb.ipynb", "notes.md", "sub/deep.ipynb"]
        )
        self.assertEqual(json.loads(files["nb.ipynb"])["cells"][0]["outputs"], [])
        self.assertEqual(files["helpers.py"], b"X = 1\n")

    def test_never_follows_symbolic_links(self) -> None:
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "secret.py").write_text("TOKEN = 'x'\n")
        (self.source / "link.py").symlink_to(outside / "secret.py")
        (self.source / "linked_dir").symlink_to(outside, target_is_directory=True)
        files = sync.collect(self.source, OWNER_UID)
        self.assertNotIn("link.py", files)
        self.assertFalse(any(name.startswith("linked_dir") for name in files))

    def test_skips_files_owned_by_someone_else(self) -> None:
        self.assertEqual(sync.collect(self.source, OWNER_UID + 1), {})

    def test_skips_oversized_files(self) -> None:
        (self.source / "big.py").write_bytes(b"#" * (sync.MAX_FILE_BYTES + 1))
        self.assertNotIn("big.py", sync.collect(self.source, OWNER_UID))

    @unittest.skipIf(os.geteuid() == 0, "root reads every folder")
    def test_an_unreadable_folder_stops_the_sync(self) -> None:
        locked = self.source / "locked"
        locked.mkdir()
        locked.chmod(0)
        try:
            with self.assertRaises(PermissionError):
                sync.collect(self.source, OWNER_UID)
        finally:
            locked.chmod(0o700)


class MirrorTest(unittest.TestCase):
    def test_writes_new_files_and_deletes_removed_ones(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "notebooks"
            sync.mirror({"a.py": b"1", "old/x.md": b"x"}, target)
            sync.mirror({"a.py": b"2", "new/y.ipynb": b"{}"}, target)
            found = sorted(
                p.relative_to(target).as_posix()
                for p in target.rglob("*")
                if p.is_file()
            )
            self.assertEqual(found, ["a.py", "new/y.ipynb"])
            self.assertEqual((target / "a.py").read_bytes(), b"2")
            self.assertFalse((target / "old").exists())


class EndToEndTest(unittest.TestCase):
    """main() against a local bare repository standing in for GitHub."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.remote = self.tmp / "remote.git"
        git("init", "--quiet", "--bare", "-b", "main", str(self.remote), cwd=self.tmp)
        seed = self.tmp / "seed"
        git("clone", "--quiet", str(self.remote), str(seed), cwd=self.tmp)
        (seed / "README.md").write_text("# karn-notebooks\n")
        git("add", "README.md", cwd=seed)
        git(
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-qm",
            "init",
            cwd=seed,
        )
        git("push", "--quiet", "origin", "HEAD:main", cwd=seed)
        self.source = self.tmp / "notebooks"
        self.source.mkdir()
        self.checkout = self.tmp / "checkout"
        self.argv = [
            "--source", str(self.source),
            "--owner", OWNER_NAME,
            "--checkout", str(self.checkout),
            "--remote", str(self.remote),
        ]  # fmt: skip

    def tearDown(self) -> None:
        subprocess.run(["rm", "-rf", str(self.tmp)], check=True)

    def remote_commits(self) -> int:
        return int(git("rev-list", "--count", "main", cwd=self.remote))

    def remote_file(self, path: str) -> bytes:
        result = subprocess.run(
            ["git", "show", f"main:{path}"],
            cwd=self.remote,
            check=True,
            capture_output=True,
        )
        return result.stdout

    def test_pushes_stripped_then_nothing_then_the_deletion(self) -> None:
        (self.source / "nb.ipynb").write_bytes(notebook_bytes())
        self.assertEqual(sync.main(self.argv), 0)
        self.assertEqual(self.remote_commits(), 2)
        pushed = json.loads(self.remote_file("notebooks/nb.ipynb"))
        self.assertEqual(pushed["cells"][0]["outputs"], [])
        self.assertIn(b"outputs", (self.source / "nb.ipynb").read_bytes())
        self.assertIn(b"42", (self.source / "nb.ipynb").read_bytes())

        self.assertEqual(sync.main(self.argv), 0)
        self.assertEqual(self.remote_commits(), 2, "no change, no commit")

        (self.source / "nb.ipynb").unlink()
        self.assertEqual(sync.main(self.argv), 0)
        self.assertEqual(self.remote_commits(), 3)
        tree = git("ls-tree", "-r", "--name-only", "main", cwd=self.remote)
        self.assertEqual(tree.splitlines(), ["README.md"])

    def test_a_rejected_push_fails_and_leaves_the_notebooks(self) -> None:
        (self.source / "nb.ipynb").write_bytes(notebook_bytes())
        argv = [*self.argv]
        argv[argv.index(str(self.remote))] = str(self.tmp / "missing.git")
        self.assertEqual(sync.main(argv), 1)
        self.assertTrue((self.source / "nb.ipynb").is_file())

    def test_nothing_to_do_before_jupyter_is_installed(self) -> None:
        argv = [*self.argv]
        argv[argv.index(str(self.source))] = str(self.tmp / "absent")
        self.assertEqual(sync.main(argv), 0)
        self.assertFalse(self.checkout.exists())

    def test_rejects_a_subdir_outside_the_repository(self) -> None:
        for subdir in ("../escape", "/abs", ".git", ".", "a/.git"):
            with self.subTest(subdir=subdir), self.assertRaises(SystemExit):
                sync.parse_args([*self.argv, "--subdir", subdir])


if __name__ == "__main__":
    unittest.main()
