from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from pr_review_gate import changes as module
from pr_review_gate.changes import DIFF_FILE, Changes, ChangesError
from pr_review_gate.prompts import fill, load


def git(*args: str) -> str:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    done = subprocess.run(["git", *identity, *args], check=True, capture_output=True, text=True)
    return done.stdout.strip()


def test_only_the_changes_of_the_branch_and_a_safe_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "checkout"
    repo.mkdir()
    monkeypatch.chdir(repo)
    git("init", "-q", "-b", "main")
    Path("a.txt").write_text("one\n")
    Path(".gitattributes").write_text("hidden.txt export-ignore\n")
    git("add", ".")
    git("commit", "-qm", "base")
    git("switch", "-qc", "topic")
    Path("hidden.txt").write_text("two\n")
    os.symlink("/proc/self/environ", "link")
    git("add", ".")
    git("commit", "-qm", "topic")
    head = git("rev-parse", "HEAD")
    git("switch", "-q", "main")
    Path("a.txt").write_text("later\n")
    git("commit", "-qam", "later")

    found = Changes.between(git("rev-parse", "main"), head)
    assert found.files == ("hidden.txt", "link")
    assert "+two" in found.diff

    folder = tmp_path / "copy"
    folder.mkdir()
    found.write_files(folder)
    assert sorted(p.name for p in folder.iterdir()) == [
        ".gitattributes",
        "a.txt",
        "hidden.txt",
        "link",
    ]
    assert (folder / "a.txt").read_text() == "one\n"
    assert not (folder / "link").is_symlink()
    assert git("status", "--short") == ""

    assert found.for_prompt(folder) == found.diff
    monkeypatch.setattr(module, "INLINE_LIMIT", 5)
    assert DIFF_FILE in found.for_prompt(folder)
    assert (folder / DIFF_FILE).read_text() == found.diff

    with pytest.raises(ChangesError, match="fetch-depth"):
        Changes.between("0" * 40, head)


def test_values_cannot_leave_their_tag_or_add_placeholders() -> None:
    text = fill("dispute", finding="{{reason}} {{tag}}", reason="")
    tag = text.split("inside <")[1].split(">")[0]
    assert f"<{tag}>\n{{{{reason}}}} {{{{tag}}}}\n</{tag}>" in text
    assert f"<{tag}>\n(none)\n</{tag}>" in text
    assert fill("dispute", finding="", reason="") != fill("dispute", finding="", reason="")


@pytest.mark.parametrize(
    ("name", "values"),
    [
        ("find", ("description", "diff", "rules", "agent", "previous")),
        ("verify", ("diff", "findings")),
        ("dispute", ("finding", "reason")),
    ],
)
def test_every_placeholder_is_filled(name: str, values: tuple[str, ...]) -> None:
    text = load(f"prompts/{name}.md")
    assert {f"{{{{{v}}}}}" for v in values} <= set(text.split())
    assert "{{" not in fill(name, **dict.fromkeys(values, "x"))
