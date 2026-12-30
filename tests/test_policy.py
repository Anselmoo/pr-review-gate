from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from conftest import SHA2, numbered, raw, report, verdict

from pr_review_gate.models import ReportError, Review, Severity, Status, fingerprint
from pr_review_gate.policy import build_review, gate, parse_findings, status_description, withdraw
from pr_review_gate.source import Source

ID = fingerprint("src/tree.py", "json-contract", "line 10")


def review(code: Source, *findings: dict[str, Any], verdicts: Any = None, **kw: Any) -> Review:
    verdicts = [verdict(ID)] if verdicts is None else verdicts
    changes = kw.pop("changes", {})
    return build_review(
        report(*findings, **changes),
        {"verdicts": verdicts},
        source=kw.pop("source", code),
        **kw,
    )


def test_confirmed_finding_blocks(code: Source) -> None:
    result = review(code, raw())
    assert gate(result) == ("failure", "1 finding blocks this merge")
    assert result.new == 1


@pytest.mark.parametrize(
    ("finding", "verdicts", "severity"),
    [
        ({}, [], Severity.SHOULD),
        ({}, [verdict(ID, "unclear")], Severity.SHOULD),
        ({}, [verdict(ID, "adjusted", severity="could")], Severity.COULD),
        ({"severity": "should"}, [verdict(ID, "adjusted", severity="must")], Severity.MUST),
        ({"severity": "should"}, [verdict(ID, "unclear")], Severity.SHOULD),
        ({"proof": "none"}, None, Severity.SHOULD),
        ({"trigger": ""}, None, Severity.SHOULD),
        ({"evidence": " "}, None, Severity.SHOULD),
        ({"severity": "could", "proof": "none"}, [], Severity.COULD),
    ],
)
def test_severity_after_verification(
    finding: dict[str, Any], verdicts: Any, severity: Severity, code: Source
) -> None:
    result = review(code, raw(**finding), verdicts=verdicts)
    assert [f.severity for f in result.findings] == [severity]


def test_refuted_finding_disappears(code: Source) -> None:
    assert gate(review(code, raw(), verdicts=[verdict(ID, "refuted")])) == (
        "success",
        "Nothing blocks this merge",
    )


def test_missing_verification_is_an_error_not_a_pass(code: Source) -> None:
    with pytest.raises(ReportError):
        build_review(report(raw()), None, source=code)
    calm = build_review(report(raw(severity="could")), None, source=code)
    assert gate(calm) == ("success", "Nothing blocks this merge, 1 optional finding")


def test_wrong_or_unverified_fix_is_not_offered(code: Source) -> None:
    for verdicts in ([verdict(ID, fix_ok=False)], []):
        result = review(code, raw(fix_code="new"), verdicts=verdicts)
        assert result.findings[0].fix_code == ""
    assert review(code, raw(fix_code="new")).findings[0].fix_code == "new"


def test_hold_blocks_without_findings(code: Source) -> None:
    held = replace(review(code, verdicts=[]), hold="Look at the workflow")
    assert gate(held) == ("failure", "Look at the workflow")


def test_duplicates_keep_the_most_severe(code: Source) -> None:
    found = parse_findings(report(raw(severity="should"), raw(), raw(severity="could")), code)
    assert [f.severity for f in found] == [Severity.MUST]


def test_next_push(code: Source) -> None:
    lines = [10, 20, 30, 40]
    ids = [fingerprint("src/tree.py", "json-contract", f"line {n}") for n in lines]
    first = review(
        code, *(raw(line=n) for n in lines), verdicts=[verdict(i) for i in ids], cost=1.0
    )
    first = withdraw(first, ids[3], "the caller checks it")
    rechecks = [{"id": ids[0], "fixed": True}, {"id": ids[1], "fixed": False, "line": 25}]
    second = review(
        code,
        raw(line=40),
        raw(line=50),
        verdicts=[verdict(ids[3]), verdict(fingerprint("src/tree.py", "json-contract", "line 50"))],
        source=numbered(SHA2),
        previous=first,
        cost=0.5,
        changes={"previous": rechecks},
    )
    got = {f.id: (f.status, f.line) for f in second.findings}
    assert [got[i] for i in ids] == [
        (Status.FIXED, 10),
        (Status.OPEN, 25),
        (Status.OPEN, 30),
        (Status.WITHDRAWN, 40),
    ]
    assert second.new == 1
    assert (second.cost, second.total_cost) == (0.5, 1.5)
    assert gate(second) == ("failure", "3 findings block this merge")


def test_fixed_finding_stays_fixed_until_reported_again(code: Source) -> None:
    fixed = review(
        code,
        previous=review(code, raw()),
        verdicts=[],
        changes={"previous": [{"id": ID, "fixed": True}]},
    )
    assert review(code, previous=fixed, verdicts=[]).findings[0].status is Status.FIXED
    again = review(code, raw(), previous=fixed)
    assert again.findings[0].status is Status.OPEN
    assert again.new == 0


def test_withdraw_needs_an_open_finding(code: Source) -> None:
    done = withdraw(review(code, raw()), ID, "no")
    with pytest.raises(ReportError):
        withdraw(done, ID, "again")


def test_status_description() -> None:
    assert status_description(" a\n🔴 b ") == "a  b"
    assert len(status_description("x" * 500)) == 140
