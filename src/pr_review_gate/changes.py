"""What a pull request changes, taken from the checked-out git history."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

INLINE_LIMIT = 150_000
"""A longer diff goes to a file, so that the prompt keeps room for the work."""

DIFF_FILE = "pr-review-gate.diff"


class ChangesError(RuntimeError):
    """The commits cannot be read; the text is meant for readers."""


def _git(*args: str, env: dict[str, str] | None = None) -> str:
    done = subprocess.run(
        ["git", *args], capture_output=True, check=False, env={**os.environ, **(env or {})}
    )
    if done.returncode:
        print(done.stderr.decode(errors="replace")[-2000:])
        raise ChangesError("the commits are not in the checkout, which needs `fetch-depth: 0`")
    return done.stdout.decode(errors="replace")


@dataclass(frozen=True, slots=True)
class Changes:
    """The difference between a pull request and its target branch."""

    base: str
    head: str
    files: tuple[str, ...]
    diff: str

    @classmethod
    def between(cls, base: str, head: str) -> Changes:
        """Compare *head* with the point where it left *base*."""
        plain = ("diff", "--no-ext-diff", "--no-textconv", "--no-color", "--merge-base")
        names = _git(*plain, "--name-only", "-z", "--no-renames", base, head)
        files = tuple(name for name in names.split("\0") if name)
        return cls(base, head, files, _git(*plain, base, head))

    def version(self, path: str) -> str:
        """Identify the content of a changed *path*, or return nothing if it is unchanged."""
        if path not in self.files:
            return ""
        return _git("ls-tree", "--full-tree", self.head, "--", path).strip() or "deleted"

    def write_files(self, folder: Path) -> None:
        """Write the files of the head commit to *folder*, and nothing else.

        The copy has no ``.git``, which may hold a token. Symbolic links become plain
        files, so that none of them leads out of the folder.
        """
        index = folder.with_name(f"{folder.name}.index")
        env = {"GIT_INDEX_FILE": str(index), "GIT_LFS_SKIP_SMUDGE": "1"}
        _git("read-tree", self.head, env=env)
        prefix = f"--prefix={folder}{os.sep}"
        _git("-c", "core.symlinks=false", "checkout-index", "--all", prefix, env=env)

    def for_prompt(self, folder: Path) -> str:
        """Return the diff, or the name of the file in *folder* that now holds it."""
        if len(self.diff) <= INLINE_LIMIT:
            return self.diff
        (folder / DIFF_FILE).write_text(self.diff, encoding="utf-8")
        return f"The diff is long. It is in the file {DIFF_FILE}."
