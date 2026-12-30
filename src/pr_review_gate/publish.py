"""Bring the pull request in line with a review: line comments, summary, then gate."""

from __future__ import annotations

from dataclasses import replace

from pr_review_gate.github import PullRequest
from pr_review_gate.models import Finding, ReportError, Review, Severity, Status, Verdict
from pr_review_gate.policy import gate
from pr_review_gate.render import (
    Context,
    decode_state,
    dispute_reply,
    line_comment,
    not_reviewed_comment,
    resolution_reply,
    running_comment,
    summary_comment,
)


def previous_review(pr: PullRequest) -> Review | None:
    """Return the last review, or ``None`` if there is none or it is unreadable."""
    comment = pr.summary()
    try:
        return decode_state(comment["body"]) if comment else None
    except ReportError:
        return None


def start(pr: PullRequest, ctx: Context, commit: str, files: int) -> None:
    """Show that a review is running."""
    pr.set_gate(commit, "pending", "Review is running", ctx.run_url)
    body = running_comment(commit, files, ctx, previous_review(pr))
    pr.write_summary(body, pr.summary())


def finish(pr: PullRequest, ctx: Context, review: Review) -> None:
    """Publish *review*. The gate comes last, so it never turns green too early."""
    before = previous_review(pr)
    was_open = {f.id for f in before.with_status(Status.OPEN)} if before else set()
    threads = pr.line_comments()
    placed = []
    for finding in review.findings:
        thread = threads.get(finding.id)
        if thread:
            finding = replace(finding, comment_url=thread["html_url"])
            if finding.id in was_open and finding.status is not Status.OPEN:
                pr.reply(thread["id"], resolution_reply(finding, ctx))
        elif finding.status is Status.OPEN and finding.severity is not Severity.COULD:
            finding = replace(finding, comment_url=_comment(pr, ctx, review.commit, finding))
        placed.append(finding)
    review = replace(review, findings=tuple(placed))
    pr.write_summary(summary_comment(review, ctx), pr.summary())
    pr.set_gate(review.commit, *gate(review), ctx.run_url)


def _comment(pr: PullRequest, ctx: Context, commit: str, finding: Finding) -> str:
    """Comment at the code of *finding*; return the link, or nothing if it is not possible.

    If only the first line is part of the diff, the change is shown but not offered as a
    suggestion, because GitHub would apply it to that one line.
    """
    path, first, last = finding.path, finding.line, finding.end_line
    url = pr.comment_on_lines(commit, path, first, last, line_comment(finding, ctx))
    if url is None and first < last:
        body = line_comment(finding, ctx, applicable=False)
        url = pr.comment_on_lines(commit, path, first, first, body)
    return url or ""


def fail(pr: PullRequest, ctx: Context, commit: str, reason: str) -> None:
    """Show that there is no result. The gate reports an error, not a finding."""
    # First the gate, so that it is right even if GitHub refuses the comment.
    pr.set_gate(commit, "error", f"Not reviewed: {reason}", ctx.run_url)
    body = not_reviewed_comment(commit, reason, ctx, previous_review(pr))
    pr.write_summary(body, pr.summary())


def settled(pr: PullRequest, ctx: Context, review: Review, verdict: Verdict, thread: int) -> None:
    """Publish the answer to a dispute, first in its thread."""
    finding = next(f for f in review.findings if f.id == verdict.id)
    pr.reply(thread, dispute_reply(finding, verdict, ctx))
    pr.write_summary(summary_comment(review, ctx), pr.summary())
    pr.set_gate(review.commit, *gate(review), ctx.run_url)


def override(pr: PullRequest, ctx: Context, actor: str, reason: str) -> bool:
    """Turn the gate green for the current commit; return whether it was allowed.

    If a changed review workflow kept the gate red, later commits need no new override
    until the workflow changes again. Findings of later commits still block.
    """
    if not reason or not pr.can_write(actor):
        return False
    commit = pr.data()["head"]["sha"]
    pr.set_gate(commit, "success", f"Overridden by {actor}: {reason}", ctx.run_url)
    review = previous_review(pr)
    # Without a review of this commit, nobody has seen its workflow in the summary.
    if review and review.hold and review.commit == commit:
        review = replace(review, hold="", approved=review.workflow)
        pr.write_summary(summary_comment(review, ctx), pr.summary())
    return True
