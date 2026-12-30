"""Red flags that need no model: they follow from which files and packages change."""

from __future__ import annotations

import re
from collections.abc import Iterable

from pr_review_gate.changes import Changes
from pr_review_gate.models import Flag, FlagKind
from pr_review_gate.policy import plural

_NAME = re.compile(r'name = "([^"]+)"')
_NODE = re.compile(r'\s*"(?:.*/)?node_modules/([^"]+)": \{')
LOCK_FILES = {
    "uv.lock": _NAME,
    "poetry.lock": _NAME,
    "Cargo.lock": _NAME,
    "package-lock.json": _NODE,
}
"""Lock files, and how the line looks that names a package."""

SHOWN = 5
"""More names than this are counted, not listed."""


def _listed(names: Iterable[str]) -> str:
    found = sorted(names)
    more = [f"{len(found) - SHOWN} more"] if len(found) > SHOWN else []
    return ", ".join([*(f"`{name}`" for name in found[:SHOWN]), *more])


def _changed_lines(diff: str) -> Iterable[tuple[str, str]]:
    """Yield the file and the text, with its sign, of each added or removed line."""
    path, in_header = "", False
    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            path, in_header = "", True
        elif in_header and line.startswith("+++ b/"):
            path = line.removeprefix("+++ b/").rstrip("\t")
        elif line.startswith("@@"):
            in_header = False
        elif path and not in_header and line.startswith(("+", "-")):
            yield path, line


def automatic(changes: Changes, skip: str = "") -> list[Flag]:
    """Return the flags for *changes*. *skip* names a file that is reported elsewhere."""
    runs = [
        path
        for path in changes.files
        if path != skip
        and (
            path.startswith(".github/workflows/")
            or path.rsplit("/", 1)[-1] in {"action.yml", "action.yaml"}
        )
    ]
    flags = [Flag(FlagKind.AUTOMATION, runs[0], 0, _listed(runs))] if runs else []

    packages: dict[str, dict[str, set[str]]] = {}
    for path, line in _changed_lines(changes.diff):
        pattern = LOCK_FILES.get(path.rsplit("/", 1)[-1])
        if pattern and (match := pattern.match(line[1:])):
            packages.setdefault(path, {"+": set(), "-": set()})[line[0]].add(match[1])
    for path, names in packages.items():
        if new := names["+"] - names["-"]:
            text = f"{plural(len(new), 'new package')}: {_listed(new)}"
            flags.append(Flag(FlagKind.PACKAGES, path, 0, text))
    return flags
