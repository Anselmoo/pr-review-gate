from __future__ import annotations

import hashlib
import json
import random
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import SHA, SHA2, raw

from pr_review_gate.models import Finding, ReportError, Review, Severity, Status
from pr_review_gate.prompts import load
from pr_review_gate.render import (
    BODY_LIMIT,
    LABELS,
    LINE_LIMIT,
    Context,
    cell,
    decode_state,
    encode_state,
    escape,
    fenced,
    finding_id,
    line_comment,
    not_reviewed_comment,
    preview,
    resolution_reply,
    running_comment,
    summary_comment,
)
from pr_review_gate.source import Excerpt, Source


def finding(**changes: object) -> Finding:
    made = Finding.from_model(
        raw(), Source(SHA, {"src/tree.py": [f"line {n}" for n in range(1, 21)]})
    )
    return replace(made, **changes)


@pytest.mark.parametrize(
    ("text", "safe"),
    [
        ("ask @octocat", "ask @\u200boctocat"),
        ("<img src=x>", "&lt;img src=x>"),
        ("![x](http://e.vil)", "![x]\\(http://e.vil)"),
        ("use `a<b>` & go", "use `a<b>` &amp; go"),
        ("\\`<img>\\`", "&#92;`<img>\\`"),
        ("` a\nb `<img>`", "&#96; a\nb `<img>`"),
        ("``<img>`", "&#96;`<img>`"),
        ("a@b `", "a@\u200bb &#96;"),
    ],
)
def test_escape(text: str, safe: str) -> None:
    assert escape(text) == safe


def test_cell_and_fence() -> None:
    assert cell("a | b\n c") == "a \\| b c"
    assert fenced("x ```` y").startswith("`````\n")


def test_state_round_trip_and_damage() -> None:
    review = Review(SHA, "s", (finding(note="n"),), ("a",), ("b",), ("m",), 1.0, 2.0)
    assert decode_state(encode_state(review)) == review
    assert decode_state("nothing here") is None
    with pytest.raises(ReportError):
        decode_state("<!-- pr-review-gate:state AAAA -->")


def test_blocked(ctx: Context) -> None:
    review = Review(
        SHA, "Broken.", (finding(),), ("errors",), ("Windows",), ("m",), 0.4, 0.4, new=1
    )
    body = summary_comment(review, ctx)
    assert "## 🔴 1 finding blocks this merge" in body
    assert "Since the last review" not in body
    assert f"blob/{SHA}/src/tree.py#L10" in body
    assert "in detail" in body
    assert "Fix the 1 blocking review finding on o/r#7" in body
    assert "- Windows" in body
    assert "m · $0.40 · [run log]" in body


def test_after_a_push(ctx: Context) -> None:
    findings = (
        finding(id="0" * 12, comment_url="https://x/1"),
        finding(id="1" * 12, status=Status.FIXED, commit=SHA2),
        finding(id="2" * 12, status=Status.WITHDRAWN),
        finding(id="3" * 12, comment_url="https://x/2"),
    )
    body = summary_comment(Review(SHA2, findings=findings, cost=0.2, total_cost=0.6, new=1), ctx)
    assert "2 findings still block this merge" in body
    assert "Since the last review: 1 fixed, 1 still open, 1 new." in body
    assert "2 resolved" in body
    assert "withdrawn" in body
    assert "in detail" not in body
    assert "$0.20, $0.60 for this pull request" in body


def test_clear(ctx: Context) -> None:
    body = summary_comment(Review(SHA, "All good."), ctx)
    assert "## 🟢 Nothing blocks this merge" in body
    assert "All good." not in body
    assert "Prompt to fix" not in body


def test_hold(ctx: Context) -> None:
    body = summary_comment(Review(SHA, hold="This changes `x.yml`"), ctx)
    assert "## 🔴 A person has to check this pull request" in body
    assert "This changes `x.yml`, then comment `/override` with a reason." in body


def test_long_comment_keeps_the_essentials(ctx: Context) -> None:
    many = tuple(finding(id=f"{n:012x}", evidence=f"{n}" * 3000) for n in range(40))
    body = summary_comment(Review(SHA, findings=many, new=40), ctx)
    assert len(body) <= BODY_LIMIT
    assert "left out" in body
    assert "Run the review again" in body
    assert decode_state(body) is not None


def test_comment_that_cannot_shrink_is_still_returned(ctx: Context) -> None:
    review = Review(
        SHA,
        "s" * (BODY_LIMIT + 1),
        (finding(severity=Severity.COULD, comment_url="u").without_code(),),
        new=1,
    )
    assert "left out" not in summary_comment(review, ctx)


def test_running_and_not_reviewed_keep_the_state(ctx: Context) -> None:
    old = Review(SHA, findings=(finding(),))
    for body in (running_comment(SHA2, 3, ctx, old), not_reviewed_comment(SHA2, "limit", ctx, old)):
        assert decode_state(body) == old
    assert "The last review covered aaaaaaa" in running_comment(SHA2, 3, ctx, old)
    assert "last review" not in running_comment(SHA2, 1, ctx, None)
    assert "## ⚪ Not reviewed: limit" in not_reviewed_comment(SHA2, "limit", ctx)


def test_line_comment(ctx: Context) -> None:
    body = line_comment(finding(note="why"), ctx)
    assert finding_id(body) == finding().id
    assert "**When** the lock" in body
    assert "/dispute" in body
    bare = line_comment(finding(severity=Severity.COULD, trigger="", evidence=""), ctx)
    assert "**When**" not in bare
    assert "**Proof**" not in bare
    assert "/dispute" not in bare
    assert finding_id("hello") is None


def test_hostile_path_cannot_break_out(ctx: Context) -> None:
    body = summary_comment(Review(SHA, findings=(finding(path="a/`<b>|x"),), new=1), ctx)
    assert "[`__b__x:10`]" in body


def test_resolution_reply(ctx: Context) -> None:
    assert "Fixed in" in resolution_reply(finding(status=Status.FIXED, commit=SHA), ctx)
    assert "because" in resolution_reply(finding(status=Status.WITHDRAWN, note="because"), ctx)
    with pytest.raises(ValueError, match="open finding"):
        resolution_reply(finding(), ctx)


def test_preview_shows_a_diff_or_the_code() -> None:
    assert preview(finding()) == "```py\nline 8\nline 9\nline 10\nline 11\nline 12\n```"
    assert preview(finding(path="Makefile")).startswith("```\n")
    assert preview(finding(fix_code="  a\n  b")) == (
        "```diff\n line 8\n line 9\n-line 10\n+  a\n+  b\n line 11\n line 12\n```"
    )
    assert preview(finding().without_code()) == ""


def test_preview_cannot_leave_its_block_and_is_cut() -> None:
    shown = preview(finding(excerpt=Excerpt(code=("```", "x" * 999))))
    assert shown.startswith("````py\n```\n")
    assert len(shown.splitlines()[2]) == LINE_LIMIT


def test_exact_fix_is_a_suggestion_only_where_it_fits(ctx: Context) -> None:
    fixed = finding(fix_code="new")
    assert "```suggestion\nnew\n```" in line_comment(fixed, ctx)
    partial = line_comment(fixed, ctx, applicable=False)
    assert "suggestion" not in partial
    assert "-line 10\n+new" in partial
    assert "```diff" not in line_comment(finding(), ctx)


def test_summary_previews_open_findings(ctx: Context) -> None:
    findings = (
        finding(id="0" * 12, comment_url="u", fix_code="new", end_line=11),
        finding(id="1" * 12, comment_url="u").without_code(),
        finding(id="2" * 12),
    )
    body = summary_comment(Review(SHA, findings=findings, new=3), ctx)
    assert body.count("code preview") == 1
    assert body.count("in detail") == 1
    assert "-line 10\n+new" in body
    blob = f"https://github.com/o/r/blob/{SHA}/src/tree.py"
    assert f"[`src/tree.py`, lines 10 to 11]({blob}#L10-L11)\n\n```diff" in body
    assert f"[`src/tree.py`, line 10]({blob}#L10)\n\n```py" in body


def test_previews_go_first_when_space_is_short(ctx: Context) -> None:
    big = Excerpt(code=("x" * 199,) * 20)
    many = tuple(finding(id=f"{n:012x}", comment_url="u", excerpt=big) for n in range(40))
    body = summary_comment(Review(SHA, findings=many, new=40), ctx)
    assert len(body) <= BODY_LIMIT
    assert 0 < body.count("code preview") < 40
    assert "Prompt to fix" in body


def test_oversized_state_is_stored_without_code() -> None:
    noise = Excerpt(code=tuple(hashlib.sha512(bytes([n])).hexdigest() for n in range(20)))
    many = tuple(
        finding(id=f"{n:012x}", excerpt=noise, fix_code=random.Random(n).randbytes(2000).hex())
        for n in range(40)
    )
    stored = decode_state(encode_state(Review(SHA, findings=many)))
    assert stored is not None
    assert len(stored.findings) == 40
    assert not any(f.fix_code or f.excerpt.code for f in stored.findings)


def test_badge_shows_the_kind(ctx: Context) -> None:
    known = replace(ctx, action="o/gate", version="abc")
    image = (
        '<img src="https://github.com/o/gate/raw/abc/assets/badges/error-path.png"'
        ' height="20" alt="Error path">'
    )
    seen = finding(check="error-path")
    assert f"{image} **🔴 Must fix" in line_comment(seen, known)
    assert f"| {image} |" in summary_comment(Review(SHA, findings=(seen,), new=1), known)
    assert ctx.badge("error-path") == "Error path"
    assert known.badge("<x>|") == "&lt;x>\\|"


def test_every_check_has_a_badge() -> None:
    schema = json.loads(load("schemas/findings.json"))
    checks = schema["properties"]["findings"]["items"]["properties"]["check"]["enum"]
    folder = Path(__file__).parent.parent / "assets" / "badges"
    assert set(checks) == set(LABELS) == {file.stem for file in folder.glob("*.png")}
