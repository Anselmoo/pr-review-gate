from __future__ import annotations

import json
from dataclasses import replace

import pytest
from conftest import SHA, report

from pr_review_gate.changes import Changes
from pr_review_gate.flags import automatic
from pr_review_gate.models import Flag, FlagKind, ReportError, Review
from pr_review_gate.policy import build_review, gate
from pr_review_gate.prompts import load
from pr_review_gate.render import Context, decode_state, summary_comment
from pr_review_gate.source import Source


def section(path: str, *lines: str) -> str:
    return "\n".join(
        [f"diff --git a/{path} b/{path}", f"--- a/{path}", f"+++ b/{path}", "@@", *lines]
    )


def flags(*files: str, diff: str = "", skip: str = "") -> list[tuple[str, str, str]]:
    return [(f.kind, f.path, f.note) for f in automatic(Changes("", SHA, files, diff), skip)]


def test_changed_automation() -> None:
    review, ci = ".github/workflows/review.yml", ".github/workflows/ci.yml"
    assert flags("a.py", review, skip=review) == []
    assert flags(review, ci, "sub/action.yml", skip=review) == [
        ("automation", ci, f"`{ci}`, `sub/action.yml`")
    ]


def test_only_new_packages_count() -> None:
    lock = section("uv.lock", ' name = "old"', '-name = "up"', '+name = "up"', '+name = "fresh"')
    node = section("web/package-lock.json", '+    "node_modules/a/node_modules/@s/b": {', "+  {")
    other = section("a.toml", '+name = "x"', "+++ b/uv.lock", '+name = "forged"')
    gone = section("Cargo.lock", '-name = "gone"')
    assert flags(diff="\n".join([lock, node, other, gone])) == [
        ("packages", "uv.lock", "1 new package: `fresh`"),
        ("packages", "web/package-lock.json", "1 new package: `@s/b`"),
    ]
    many = section("uv.lock", *(f'+name = "p{n}"' for n in range(7)))
    assert flags(diff=many)[0][2] == "7 new packages: `p0`, `p1`, `p2`, `p3`, `p4`, 2 more"


def test_flags_are_shown_and_do_not_block(code: Source, ctx: Context) -> None:
    raw = {"kind": "guard-removed", "path": "tests/a.py", "line": 4, "note": "Is <b> @me gone?"}
    review = build_review(report(flags=[raw, raw]), None, source=code)
    assert len(review.flags) == 1
    review = replace(review, flags=(*review.flags, Flag(FlagKind.PACKAGES, "uv.lock", 0, "1 new")))
    assert gate(review) == ("success", "Nothing blocks this merge, 2 red flags to look at")
    body = summary_comment(review, ctx)
    assert "## 🟢 Nothing blocks this merge" in body
    assert f"[`a.py:4`](https://github.com/o/r/blob/{SHA}/tests/a.py#L4): Is &lt;b>" in body
    assert f"[`uv.lock`](https://github.com/o/r/blob/{SHA}/uv.lock): 1 new" in body
    assert "@me" not in body
    assert decode_state(body) == review


def test_older_state_has_no_flags() -> None:
    state = json.loads(json.dumps(Review(SHA).to_state()))
    del state["flags"]
    assert Review.from_state(state).flags == ()


def test_a_flag_can_be_about_a_whole_file(code: Source, ctx: Context) -> None:
    raw = {"kind": "guard-removed", "path": "tests/gone.py", "line": 0, "note": "Still tested?"}
    review = build_review(report(flags=[raw]), None, source=code)
    body = summary_comment(review, ctx)
    assert "[`gone.py`](" in body
    assert decode_state(body) == review


def test_unknown_kind_is_refused() -> None:
    with pytest.raises(ReportError, match="kind"):
        Flag.from_model({"kind": "mood", "path": "a", "line": 1, "note": "n"})


def test_the_model_may_use_only_known_kinds() -> None:
    schema = json.loads(load("schemas/findings.json"))
    kinds = schema["properties"]["flags"]["items"]["properties"]["kind"]["enum"]
    assert set(kinds) == set(FlagKind) - {FlagKind.AUTOMATION, FlagKind.PACKAGES}
    assert all(f"`{kind}`" in load("prompts/find.md") for kind in kinds)
