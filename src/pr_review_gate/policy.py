"""The rules that decide what blocks a merge. No model has the last word here."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from typing import Any

from pr_review_gate.models import (
    Finding,
    Flag,
    Outcome,
    Proof,
    Recheck,
    ReportError,
    Review,
    Severity,
    Status,
    Verdict,
    objects,
    strings,
)
from pr_review_gate.source import Source

DESCRIPTION_LIMIT = 140
"""GitHub rejects longer commit status descriptions."""


def needs_verdict(finding: Finding) -> bool:
    """Red and orange findings are verified; yellow ones never block, so they are not."""
    return finding.severity is not Severity.COULD


def merge_duplicates(findings: Iterable[Finding]) -> list[Finding]:
    """Keep the most severe finding of each id, as two models may report the same one."""
    best: dict[str, Finding] = {}
    for finding in findings:
        known = best.get(finding.id)
        if known is None or finding.severity.rank < known.severity.rank:
            best[finding.id] = finding
    return list(best.values())


def _demote(finding: Finding, note: str) -> Finding:
    if finding.severity is not Severity.MUST:
        return finding
    return replace(finding, severity=Severity.SHOULD, note=note)


def apply_verdicts(findings: Iterable[Finding], verdicts: Iterable[Verdict]) -> list[Finding]:
    """Drop refuted findings, adjust severities and let nothing unproven block."""
    by_id = {v.id: v for v in verdicts}
    kept = []
    for finding in findings:
        verdict = by_id.get(finding.id)
        if needs_verdict(finding):
            if verdict is None:
                finding = _demote(finding, "Not verified, so it does not block.")
            elif verdict.outcome is Outcome.REFUTED:
                continue
            elif verdict.outcome is Outcome.UNCLEAR:
                finding = _demote(finding, f"Could not be confirmed: {verdict.reason}")
            elif verdict.severity is not None:
                finding = replace(finding, severity=verdict.severity)
            if verdict is None or not verdict.fix_ok:
                finding = replace(finding, fix_code="")
        if finding.proof is Proof.NONE or not finding.trigger or not finding.evidence:
            finding = _demote(finding, "No concrete trigger and proof, so it does not block.")
        kept.append(finding)
    return kept


def parse_findings(report: Any, source: Source) -> list[Finding]:
    """Parse the findings of one search run, without duplicates."""
    return merge_duplicates(Finding.from_model(raw, source) for raw in objects(report, "findings"))


def build_review(
    report: Any,
    verdicts: Any,
    *,
    source: Source,
    previous: Review | None = None,
    models: Iterable[str] = (),
    cost: float = 0.0,
) -> Review:
    """Combine a search report, its verdicts and the previous review into one result.

    Args:
        report: Output of the search, matching ``schemas/findings.json``.
        verdicts: Output of the verifier, matching ``schemas/verdicts.json``, or
            ``None`` when it did not run.
        source: The files of the reviewed commit.
        previous: The review stored in the summary comment, if there is one.
        models: Models used in this run.
        cost: Cost of this run in US dollars.

    Raises:
        ReportError: The output is malformed, or findings that need a verdict have
            none because the verifier did not run.
    """
    found = parse_findings(report, source)
    if verdicts is None:
        if any(needs_verdict(f) for f in found):
            raise ReportError("findings were reported but the verification did not run")
        verdicts = {"verdicts": []}
    parsed = [Verdict.from_model(raw) for raw in objects(verdicts, "verdicts")]
    verified = {f.id: f for f in apply_verdicts(found, parsed)}

    old = previous.findings if previous else ()
    rechecks = {r.id: r for r in map(Recheck.from_model, objects(report, "previous"))}
    carried = [_carry(f, rechecks.get(f.id), verified.pop(f.id, None), source) for f in old]
    return Review(
        commit=source.commit,
        summary=str(report.get("summary", "")).strip(),
        findings=(*carried, *verified.values()),
        checked=strings(report, "checked"),
        not_checked=strings(report, "not_checked"),
        models=tuple(models),
        cost=cost,
        total_cost=(previous.total_cost if previous else 0.0) + cost,
        flags=tuple(dict.fromkeys(map(Flag.from_model, objects(report, "flags")))),
        new=len(verified),
    )


def _carry(old: Finding, recheck: Recheck | None, again: Finding | None, source: Source) -> Finding:
    """Bring a known finding up to date. Without a clear answer, it stays as it was."""
    if old.status is Status.WITHDRAWN:
        return old
    if again is not None:
        return replace(again, comment_url=old.comment_url)
    if old.status is Status.FIXED or recheck is None:
        return old
    if recheck.fixed:
        return replace(old.without_code(), status=Status.FIXED, commit=source.commit)
    return old.moved_to(recheck.line, source) if recheck.line else old


def withdraw(review: Review, finding_id: str, reason: str) -> Review:
    """Withdraw one finding after a dispute that the verifier accepted."""
    match = [f for f in review.findings if f.id == finding_id and f.status is Status.OPEN]
    if not match:
        raise ReportError(f"there is no open finding {finding_id!r}")
    return review.update([replace(match[0].without_code(), status=Status.WITHDRAWN, note=reason)])


def settle(review: Review, verdict: Verdict, cost: float) -> Review:
    """Apply the answer to a dispute. Without a clear yes, the finding stops blocking."""
    review = replace(review, cost=cost, total_cost=review.total_cost + cost, new=0)
    if verdict.outcome is Outcome.REFUTED:
        return withdraw(review, verdict.id, verdict.reason)
    disputed = next(f for f in review.findings if f.id == verdict.id)
    if verdict.outcome is Outcome.UNCLEAR:
        disputed = _demote(disputed, f"Disputed, and not settled by the code: {verdict.reason}")
    elif verdict.severity is not None:
        disputed = replace(disputed, severity=verdict.severity, note=verdict.reason)
    return review.update([disputed])


def plural(count: int, noun: str) -> str:
    """Return *count* with *noun* in the right number."""
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def gate(review: Review) -> tuple[str, str]:
    """Return the commit status state and description for *review*."""
    if blockers := len(review.blockers):
        verb = "blocks" if blockers == 1 else "block"
        return "failure", f"{plural(blockers, 'finding')} {verb} this merge"
    if review.hold:
        return "failure", review.hold
    if review.flags:
        return (
            "success",
            f"Nothing blocks this merge, {plural(len(review.flags), 'red flag')} to look at",
        )
    if optional := len(review.with_status(Status.OPEN)):
        return "success", f"Nothing blocks this merge, {plural(optional, 'optional finding')}"
    return "success", "Nothing blocks this merge"


def status_description(text: str) -> str:
    """Make *text* acceptable as a status description: one line, short, no emoji."""
    plain = "".join(ch for ch in " ".join(text.split()) if ord(ch) <= 0xFFFF).strip()
    return plain if len(plain) <= DESCRIPTION_LIMIT else plain[: DESCRIPTION_LIMIT - 1] + "…"
