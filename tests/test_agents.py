from __future__ import annotations

from pathlib import Path

import pytest
from test_changes import git

from pr_review_gate.agents import Agent, parse_agents, without_front_matter
from pr_review_gate.source import Source


def test_agents_and_their_paths() -> None:
    text = "\n  wire: crates/*/types.rs , python/*,\n\n  docs\n"
    assert parse_agents(text) == (
        Agent("wire", ("crates/*/types.rs", "python/*")),
        Agent("docs"),
    )
    assert parse_agents("") == ()


@pytest.mark.parametrize("text", ["../secrets", "a b", ": src/*", "wire\nwire: src/*"])
def test_other_lines_are_refused(text: str) -> None:
    with pytest.raises(ValueError, match="agents"):
        parse_agents(text)


def test_which_changes_concern_an_agent() -> None:
    wire = Agent("wire", ("crates/*/types.rs", "python/*"))
    assert wire.concerns(["README.md", "crates/a/src/types.rs"])
    assert wire.concerns(["python/a/b.py"])
    assert not wire.concerns(["README.md", "types.rs"])
    assert Agent("docs").concerns(["any"])


@pytest.mark.parametrize(
    ("file", "text"),
    [
        ("---\nname: a\n---\n\nCompare.\n---\nMore.\n", "Compare.\n---\nMore."),
        ("Compare.", "Compare."),
        ("---\nname: a", ""),
        ("", ""),
    ],
)
def test_front_matter_is_left_out(file: str, text: str) -> None:
    assert without_front_matter(file) == text


def test_linked_agent_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    git("init", "-q")
    folder = Path(".claude/agents")
    folder.mkdir(parents=True)
    Path("shared.md").write_text("---\nname: a\n---\nCompare ä.\n")
    (folder / "a.agent.md").symlink_to("../../shared.md")
    (folder / "out.md").symlink_to("../../../secret.md")
    git("add", ".")
    git("commit", "-qm", "agents")
    source = Source(git("rev-parse", "HEAD"))
    assert Agent("a").instructions(source) == "Compare ä."
    assert Agent("out").instructions(source) == ""
    assert Agent("gone").instructions(source) == ""
