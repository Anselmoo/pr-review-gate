from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from pr_review_gate.source import Excerpt, Source


def test_lines_are_counted_like_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.txt").write_bytes(b"one\x0cstill one\r\ntwo\xff\n\ntwo")
    subprocess.run(["git", "init", "-q"], check=True)
    subprocess.run(["git", "add", "."], check=True)
    index = Source("")  # ":a.txt" names the staged file
    assert index.lines("a.txt") == ["one\x0cstill one", "two\ufffd", "", "two"]
    assert index.lines("missing") == []


def test_anchor_and_excerpt() -> None:
    source = Source("c", {"a": ["x", "y", "x", "z"]})
    assert [source.anchor("a", n) for n in (1, 3, 9)] == ["x", "x #2", ""]
    assert source.excerpt("a", 1, 1) == Excerpt((), ("x",), ("y", "x"))
    assert source.excerpt("a", 4, 5) == Excerpt(("y", "x"), ("z",), ())
