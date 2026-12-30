from __future__ import annotations

from typing import Any

import pytest
from conftest import SHA, SHA2, numbered, raw, verdict

from pr_review_gate.models import (
    Finding,
    Recheck,
    ReportError,
    Review,
    Severity,
    Verdict,
    fingerprint,
    objects,
)
from pr_review_gate.source import Source


def test_fingerprint_survives_moves_and_reformatting_only() -> None:
    base = fingerprint("a.py", "c", "  x = 1")
    assert base == fingerprint("a.py", "c", "x  =  1 ")
    assert (
        len(
            {
                base,
                *(
                    fingerprint(*k)
                    for k in [
                        ("b.py", "c", "x = 1"),
                        ("a.py", "d", "x = 1"),
                        ("a.py", "c", "x = 2"),
                    ]
                ),
            }
        )
        == 4
    )


@pytest.mark.parametrize(
    "change",
    [
        {"path": ""},
        {"path": 3},
        {"line": 0},
        {"line": True},
        {"line": "1"},
        {"severity": "blocker"},
        {"trigger": None},
        {"end_line": 0},
        {"fix_code": 1},
    ],
)
def test_malformed_finding_is_rejected(change: dict[str, Any], code: Source) -> None:
    with pytest.raises(ReportError):
        Finding.from_model(raw(**change), code)


def test_verdict_severity_is_only_read_when_adjusted() -> None:
    assert Verdict.from_model(verdict("x", severity="nonsense")).severity is None
    assert Verdict.from_model(verdict("x", "adjusted", severity="could")).severity is Severity.COULD
    with pytest.raises(ReportError):
        Verdict.from_model(verdict("x", "adjusted"))


def test_recheck() -> None:
    assert Recheck.from_model({"id": "x", "fixed": False, "line": 4}).line == 4
    assert Recheck.from_model({"id": "x", "fixed": False}).line is None
    assert Recheck.from_model({"id": "x", "fixed": True, "line": 4}).line is None
    with pytest.raises(ReportError):
        Recheck.from_model({"id": "x", "fixed": "yes"})


@pytest.mark.parametrize("value", [None, [], {"k": 1}, {"k": ["x"]}])
def test_objects_needs_a_list_of_objects(value: Any) -> None:
    with pytest.raises(ReportError):
        objects(value, "k")


@pytest.mark.parametrize(
    "state",
    [
        [],
        {"commit": SHA, "cost": "1", "findings": []},
        {"commit": SHA, "findings": [], "checked": [1]},
    ],
)
def test_malformed_state_is_rejected(state: Any) -> None:
    with pytest.raises(ReportError):
        Review.from_state(state)


def test_labels() -> None:
    assert [s.label for s in Severity] == ["Must fix", "Should fix", "Could improve"]


@pytest.mark.parametrize(
    ("change", "end_line", "fix_code"),
    [
        ({"fix_code": "  new\n"}, 10, "  new"),
        ({"fix_code": "a\nb", "end_line": 12}, 12, "a\nb"),
        ({"fix_code": "new", "end_line": 3}, 10, "new"),
        ({"fix_code": "line 10"}, 10, ""),
        ({"fix_code": " \n"}, 10, ""),
        ({"fix_code": "new", "end_line": 50}, 29, ""),
        ({"fix_code": "new", "line": 60, "end_line": 61}, 61, ""),
        ({"fix_code": "new", "path": "src/tree.py", "line": 99}, 99, ""),
    ],
)
def test_fix_code_must_replace_exactly_the_shown_lines(
    change: dict[str, Any], end_line: int, fix_code: str, code: Source
) -> None:
    finding = Finding.from_model(raw(**change), code)
    assert (finding.end_line, finding.fix_code) == (end_line, fix_code)


def test_moved_finding_keeps_its_fix_only_on_unchanged_code(code: Source) -> None:
    finding = Finding.from_model(raw(end_line=11, fix_code="new"), code)
    moved = finding.moved_to(5, numbered(SHA2, first=6))
    assert (moved.line, moved.end_line, moved.fix_code) == (5, 6, "new")
    assert moved.excerpt == finding.excerpt
    assert finding.moved_to(20, code).fix_code == ""


@pytest.mark.parametrize("change", [{"excerpt": None}, {"fix_code": None}, {"end_line": 0}])
def test_damaged_code_in_the_state_is_rejected(change: dict[str, Any], code: Source) -> None:
    state = Review(SHA, findings=(Finding.from_model(raw(), code),)).to_state()
    state["findings"] = [state["findings"][0] | change]
    with pytest.raises(ReportError):
        Review.from_state(state)
