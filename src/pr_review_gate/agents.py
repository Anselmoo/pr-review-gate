"""Agents of the reviewed repository that search as additional reviewers."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from fnmatch import fnmatchcase

from pr_review_gate.source import Source

FOLDER = ".claude/agents"


@dataclass(frozen=True, slots=True)
class Agent:
    """An agent file, and the changes that make it worth asking."""

    name: str
    patterns: tuple[str, ...] = ()
    """Paths it is for. ``*`` also matches ``/``. Without any, it is for every change."""

    def concerns(self, files: Iterable[str]) -> bool:
        """Whether one of the changed *files* is a reason to ask this agent."""
        return not self.patterns or any(
            fnmatchcase(file, pattern) for file in files for pattern in self.patterns
        )

    def instructions(self, source: Source) -> str:
        """Return the text of the agent without its front matter, or nothing if it is missing."""
        for ending in (".md", ".agent.md"):
            if text := without_front_matter(source.text(f"{FOLDER}/{self.name}{ending}")):
                return text
        return ""


def without_front_matter(text: str) -> str:
    """Return the instructions in the text of an agent file."""
    lines = text.splitlines()
    if lines and lines[0].rstrip() == "---":
        ends = [n for n, line in enumerate(lines) if n and line.rstrip() == "---"]
        lines = lines[ends[0] + 1 :] if ends else []
    return "\n".join(lines).strip()


def parse_agents(text: str) -> tuple[Agent, ...]:
    """Read one agent per line: ``name`` or ``name: pattern, pattern``.

    Raises:
        ValueError: A line does not name an agent, or two lines name the same one.
    """
    found: dict[str, Agent] = {}
    for line in filter(None, map(str.strip, text.splitlines())):
        name, _, rest = line.partition(":")
        name = name.strip()
        if not re.fullmatch(r"[A-Za-z0-9][\w.-]*", name) or name in found:
            raise ValueError(f"agents: {line!r} is not a new agent name with optional paths")
        found[name] = Agent(name, tuple(p for p in map(str.strip, rest.split(",")) if p))
    return tuple(found.values())
