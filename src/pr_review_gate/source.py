"""Read the reviewed code from git, never from what a model claims it says."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field

CONTEXT = 2
"""Unchanged lines shown above and below the code of a finding."""


@dataclass(frozen=True, slots=True)
class Excerpt:
    """The code of a finding, with a little of what surrounds it."""

    before: tuple[str, ...] = ()
    code: tuple[str, ...] = ()
    after: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Source:
    """The files of one commit."""

    commit: str
    _files: dict[str, list[str]] = field(default_factory=dict, repr=False)

    def lines(self, path: str) -> list[str]:
        """Return the lines of *path*, or none if it does not exist."""
        if path not in self._files:
            command = ["git", "show", f"{self.commit}:{path}"]
            result = subprocess.run(command, capture_output=True, check=False)
            text = "" if result.returncode else result.stdout.decode(errors="replace")
            # str.splitlines also splits at form feeds, which git does not count.
            found = [line.removesuffix("\r") for line in text.split("\n")]
            self._files[path] = found if found[-1] else found[:-1]
        return self._files[path]

    def text(self, path: str) -> str:
        """Return the text of *path*, or nothing. Follows symbolic links within the commit."""
        done = subprocess.run(
            ["git", "cat-file", "--batch", "--follow-symlinks"],
            input=f"{self.commit}:{path}\n".encode(),
            capture_output=True,
            check=False,
        )
        head, _, body = done.stdout.partition(b"\n")
        # "<id> blob <size>", or another answer for a missing file or a link that leads outside.
        found = re.fullmatch(rb"[0-9a-f]+ blob (\d+)", head)
        return body[: int(found[1])].decode(errors="replace") if found else ""

    def anchor(self, path: str, line: int) -> str:
        """Return the code that identifies a line, or nothing if there is none.

        A line that occurs more than once gets its number of occurrence, so that
        two findings on identical lines stay two findings.
        """
        lines = self.lines(path)
        if line > len(lines):
            return ""
        code = lines[line - 1]
        earlier = lines[: line - 1].count(code)
        return f"{code} #{earlier + 1}" if earlier else code

    def excerpt(self, path: str, first: int, last: int) -> Excerpt:
        """Return the lines *first* to *last* with their surroundings."""
        lines = self.lines(path)
        return Excerpt(
            tuple(lines[max(0, first - 1 - CONTEXT) : first - 1]),
            tuple(lines[first - 1 : last]),
            tuple(lines[last : last + CONTEXT]),
        )
