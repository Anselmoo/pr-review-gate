"""Render the summary comment and the comments at the code lines.

Model text is untrusted: the pull request it describes can try to steer it. It is
escaped here, so it cannot mention people, load images, add HTML or forge the
hidden markers this package reads back.
"""

from __future__ import annotations

import base64
import binascii
import difflib
import json
import re
import zlib
from dataclasses import dataclass, replace
from urllib.parse import quote

from pr_review_gate.models import (
    Finding,
    Flag,
    Outcome,
    ReportError,
    Review,
    Severity,
    Status,
    Verdict,
)
from pr_review_gate.policy import plural

MARKER = "<!-- pr-review-gate -->"
RERUN_MARKER = "<!-- pr-review-gate:rerun -->"
BODY_LIMIT = 65000
"""GitHub rejects comments above 65,536 characters."""
STATE_LIMIT = 30000
"""Above this, the state is stored without code, to leave room for the comment."""
LINE_LIMIT = 200
"""Longer code lines are cut in previews."""

LABELS = {
    "security": "Security",
    "correctness": "Logic",
    "matching": "Matching",
    "parity": "Parity",
    "fix-works": "Fix",
    "error-path": "Error path",
    "input-edges": "Edge cases",
    "test-realism": "Tests",
    "docs-truth": "Docs",
    "repo-rule": "Repo rule",
}
"""The name of each check. ``assets/badges`` holds a picture for each."""

_STATE = re.compile(r"<!-- pr-review-gate:state ([A-Za-z0-9+/=]+) -->")
_FINDING = re.compile(r"<!-- pr-review-gate:finding ([0-9a-f]{12}) -->")
_CODE_SPAN = re.compile(r"(`[^`\n]+`)")


@dataclass(frozen=True, slots=True)
class Context:
    """The pull request the comments belong to."""

    repo: str
    number: int
    run_url: str
    server: str = "https://github.com"
    action: str = ""
    """Repository of the running action, if that is known."""
    version: str = ""
    """Its commit or tag."""

    @property
    def prompts_url(self) -> str:
        """Link to the prompts of the running version, or nothing."""
        if not self.action:
            return ""
        return f"{self.server}/{self.action}/tree/{self.version}/src/pr_review_gate/prompts"

    def badge(self, check: str) -> str:
        """Show the kind of a finding as a colored badge, or as text without a known version."""
        label = LABELS.get(check, "")
        if not label or not self.action:
            return label or cell(check)
        url = f"{self.server}/{self.action}/raw/{self.version}/assets/badges/{check}.png"
        return f'<img src="{url}" height="20" alt="{label}">'

    def code_url(self, finding: Finding, commit: str) -> str:
        """Link to the lines of *finding* at *commit*."""
        last = finding.end_line
        lines = f"-L{last}" if last > finding.line else ""
        return f"{self.file_url(finding.path, finding.line, commit)}{lines}"

    def file_url(self, path: str, line: int, commit: str) -> str:
        """Link to *line* of *path* at *commit*, or to the whole file for line 0."""
        anchor = f"#L{line}" if line else ""
        return f"{self.server}/{self.repo}/blob/{commit}/{quote(path)}{anchor}"

    def commit_url(self, commit: str) -> str:
        """Link to *commit*."""
        return f"{self.server}/{self.repo}/commit/{commit}"


def escape(text: str) -> str:
    """Make model text safe to place in a comment, leaving code spans readable.

    Backticks and backslashes outside a code span become entities. Otherwise a stray
    one could change where GitHub sees a code span begin and expose what is in it.
    """

    def plain(part: str) -> str:
        for char, entity in (("&", "&amp;"), ("<", "&lt;"), ("`", "&#96;"), ("\\", "&#92;")):
            part = part.replace(char, entity)
        return re.sub(r"@(?=\w)", "@\u200b", part.replace("](", "]\\("))

    parts = _CODE_SPAN.split(text)
    return "".join(p if i % 2 else plain(p) for i, p in enumerate(parts))


def cell(text: str) -> str:
    """Make model text safe inside a one-line Markdown table cell."""
    return escape(" ".join(text.split())).replace("|", "\\|")


def fenced(text: str, language: str = "") -> str:
    """Put *text* in a code block whose fence is longer than any inside it."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{language}\n{text}\n{fence}"


def encode_state(review: Review) -> str:
    """Hide *review* in the comment, so the next run knows what was found."""
    data = _pack(review)
    if len(data) > STATE_LIMIT:
        data = _pack(replace(review, findings=tuple(f.without_code() for f in review.findings)))
    return f"<!-- pr-review-gate:state {data} -->"


def _pack(review: Review) -> str:
    data = json.dumps(review.to_state(), separators=(",", ":")).encode()
    return base64.b64encode(zlib.compress(data, 9)).decode()


def decode_state(body: str) -> Review | None:
    """Read the review back, or return ``None`` if the comment holds none."""
    match = _STATE.search(body)
    if match is None:
        return None
    try:
        data = json.loads(zlib.decompress(base64.b64decode(match[1], validate=True)))
    except (binascii.Error, zlib.error, ValueError) as exc:
        raise ReportError("the stored review state is damaged") from exc
    return Review.from_state(data)


def finding_id(body: str) -> str | None:
    """Return the id of the finding that a line comment belongs to."""
    match = _FINDING.search(body)
    return match[1] if match else None


def _details(summary: str, body: str) -> str:
    return f"<details><summary>{summary}</summary>\n\n{body}\n\n</details>"


def _location(place: Finding | Flag) -> str:
    name = re.sub(r"[^\w.+-]", "_", place.path.rsplit("/", 1)[-1])
    return f"{name}:{place.line}" if place.line else name


def _flags(review: Review, ctx: Context) -> str:
    """List where a person should look. These are not defects."""
    if not review.flags:
        return ""
    rows = [
        f"- **{flag.kind.label}** in [`{_location(flag)}`]"
        f"({ctx.file_url(flag.path, flag.line, review.commit)}): {cell(flag.note)}"
        for flag in review.flags
    ]
    return "\n".join(["**🚩 Please look at this before you merge**", "", *rows])


def _row(finding: Finding, commit: str, ctx: Context) -> str:
    url = finding.comment_url or ctx.code_url(finding, commit)
    where = f"[`{_location(finding)}`]({url})"
    title, kind = cell(finding.title), ctx.badge(finding.check)
    if finding.status is Status.FIXED:
        fixed = f"[`{finding.commit[:7]}`]({ctx.commit_url(finding.commit)})"
        return f"| ✅ | {title}<br>fixed in {fixed} | {kind} | {where} | checked again |"
    if finding.status is Status.WITHDRAWN:
        return f"| ↩️ | {title}<br>withdrawn | {kind} | {where} | disputed |"
    return f"| {finding.severity.icon} | {title} | {kind} | {where} | {finding.proof.label} |"


def _table(findings: list[Finding], commit: str, ctx: Context) -> str:
    rows = [_row(f, commit, ctx) for f in findings]
    return "\n".join(["| | Finding | Kind | Where | Proof |", "|:-:|---|---|---|---|", *rows])


def preview(finding: Finding) -> str:
    """Show the code of *finding*, as a diff if there is an exact change for it."""
    around = finding.excerpt
    old = [*around.before, *around.code, *around.after]
    if not around.code:
        return ""
    if not finding.fix_code:
        extension = re.search(r"\.([A-Za-z0-9]+)$", finding.path)
        return fenced(_clip(old), extension[1].lower() if extension else "")
    new = [*around.before, *finding.fix_code.split("\n"), *around.after]
    diff = list(difflib.unified_diff(old, new, lineterm="", n=len(old)))
    return fenced(_clip(diff[3:]), "diff")


def _located_preview(finding: Finding, commit: str, ctx: Context) -> str:
    """Show the code of *finding* under a link that says where it is."""
    code = preview(finding)
    if not code:
        return ""
    path = re.sub(r"[^\w./+-]", "_", finding.path)
    last = finding.end_line
    lines = f"lines {finding.line} to {last}" if last > finding.line else f"line {finding.line}"
    return f"[`{path}`, {lines}]({ctx.code_url(finding, commit)})\n\n{code}"


def _clip(lines: list[str]) -> str:
    return "\n".join(x if len(x) <= LINE_LIMIT else x[: LINE_LIMIT - 1] + "…" for x in lines)


def _explain(finding: Finding, change: str) -> str:
    parts = [
        f"**When** {escape(finding.trigger)}" if finding.trigger else "",
        f"**Then** {escape(finding.effect)}",
        f"**Proof** ({finding.proof.label})\n{fenced(finding.evidence)}"
        if finding.evidence
        else "",
        f"**Fix** {escape(finding.fix)}",
        change,
        f"_{escape(finding.note)}_" if finding.note else "",
    ]
    return "\n\n".join(part for part in parts if part)


def _fix_prompt(blockers: list[Finding], commit: str, ctx: Context) -> str:
    count = plural(len(blockers), "blocking review finding")
    lines = [f"Fix the {count} on {ctx.repo}#{ctx.number}, commit {commit[:7]}."]
    for number, finding in enumerate(blockers, 1):
        lines += [
            f"{number}. {finding.path}:{finding.line} {finding.title}",
            f"   When: {finding.trigger}",
            f"   Then: {finding.effect}",
            f"   Fix: {finding.fix}",
        ]
    lines.append("Change only what each item needs and add one regression test per finding.")
    return fenced("\n".join(lines), "text")


def _headline(review: Review) -> str:
    blockers = len(review.blockers)
    if not blockers and review.hold:
        return "## 🔴 A person has to check this pull request"
    if not blockers:
        return "## 🟢 Nothing blocks this merge"
    known = len(review.findings) > review.new
    verb = "blocks" if blockers == 1 else "block"
    return f"## 🔴 {plural(blockers, 'finding')} {'still ' if known else ''}{verb} this merge"


def _progress(review: Review) -> str:
    if len(review.findings) == review.new:
        return ""
    fixed = sum(f.commit == review.commit for f in review.with_status(Status.FIXED))
    still_open = len(review.with_status(Status.OPEN)) - review.new
    return f"Since the last review: {fixed} fixed, {still_open} still open, {review.new} new."


def _footer(review: Review, ctx: Context) -> str:
    parts = [f"Commit {review.commit[:7]}"]
    if review.models:
        parts.append(", ".join(escape(m) for m in review.models))
    if review.total_cost:
        cost = f"${review.cost:.2f}"
        if review.total_cost > review.cost:
            cost += f", ${review.total_cost:.2f} for this pull request"
        parts.append(cost)
    parts.append(f"[run log]({ctx.run_url})")
    if ctx.prompts_url:
        parts.append(f"[prompts]({ctx.prompts_url})")
    return f"<sub>{' · '.join(parts)}</sub>"


def _bullets(title: str, items: tuple[str, ...]) -> str:
    return "\n".join([f"**{title}**", "", *(f"- {cell(item)}" for item in items)])


def _rerun() -> str:
    return f"- [ ] {RERUN_MARKER} Run the review again"


def summary_comment(review: Review, ctx: Context) -> str:
    """Render the one comment that tells the author whether they can merge."""
    open_findings = review.with_status(Status.OPEN)
    done = [f for f in review.ordered() if f.status is not Status.OPEN]
    unplaced = [f for f in open_findings if not f.comment_url]

    essential = [MARKER, encode_state(review), _headline(review), _progress(review)]
    essential.append(
        f"{escape(review.hold)}, then comment `/override` with a reason." if review.hold else ""
    )
    essential.append(_flags(review, ctx))
    essential.append(escape(review.summary) if open_findings else "")
    if open_findings:
        essential.append(_table(open_findings, review.commit, ctx))
    extras = [
        _details(
            f"{finding.severity.icon} <code>{escape(_location(finding))}</code> in detail",
            f"**{escape(finding.title)}**\n\n{_explain(finding, _located_preview(finding, review.commit, ctx))}",
        )
        for finding in unplaced
    ]
    previews = [
        _details(f"{f.severity.icon} <code>{escape(_location(f))}</code> code preview", code)
        for f in open_findings
        if f.comment_url and (code := _located_preview(f, review.commit, ctx))
    ]
    if done:
        extras.append(_details(f"{len(done)} resolved", _table(done, review.commit, ctx)))
    if review.blockers:
        prompt = _fix_prompt(review.blockers, review.commit, ctx)
        extras.append(_details("Prompt to fix the blockers with Claude Code", prompt))
    coverage = [
        _bullets(title, items)
        for title, items in (("Checked", review.checked), ("Not checked", review.not_checked))
        if items
    ]
    if coverage:
        extras.append(_details("What was checked, and what was not", "\n\n".join(coverage)))
    ending = [_rerun(), _footer(review, ctx)]
    return _fit(essential, previews, extras, ending)


def _fit(essential: list[str], previews: list[str], extras: list[str], ending: list[str]) -> str:
    """Join the parts. If that is too long, leave out previews first, then other extras."""
    shown, kept = list(previews), list(extras)
    while True:
        cut = (
            ["_Some details were left out to fit GitHub's limit._"]
            if (shown, kept) != (previews, extras)
            else []
        )
        body = "\n\n".join(part for part in [*essential, *shown, *kept, *cut, *ending] if part)
        if len(body) <= BODY_LIMIT or not (shown or kept):
            return body
        (shown or kept).pop()


def running_comment(commit: str, files: int, ctx: Context, previous: Review | None) -> str:
    """Render the comment shown while the review runs. It keeps the earlier state."""
    parts = [
        MARKER,
        encode_state(previous) if previous else "",
        "## ⏳ Reviewing this pull request",
        f"{plural(files, 'changed file')}. The result replaces this comment when it is ready.",
        f"The last review covered {previous.commit[:7]}." if previous else "",
        f"<sub>Commit {commit[:7]} · [run log]({ctx.run_url})</sub>",
    ]
    return "\n\n".join(part for part in parts if part)


def not_reviewed_comment(
    commit: str, reason: str, ctx: Context, previous: Review | None = None
) -> str:
    """Render the comment for a run without a result, which is not a red light."""
    parts = [
        MARKER,
        encode_state(previous) if previous else "",
        f"## ⚪ Not reviewed: {cell(reason)}",
        "This says nothing about the code.",
        _rerun(),
        "To merge without a review, comment `/override` with a reason. "
        "It counts for this commit only.",
        f"<sub>Commit {commit[:7]} · [run log]({ctx.run_url})</sub>",
    ]
    return "\n\n".join(part for part in parts if part)


def line_comment(finding: Finding, ctx: Context, *, applicable: bool = True) -> str:
    """Render the full explanation of a finding at its code.

    Args:
        finding: The finding to explain.
        ctx: The pull request.
        applicable: Offer an exact change as a suggestion that GitHub can commit. This
            is right only if the comment covers all lines of the finding.
    """
    change = fenced(finding.fix_code, "suggestion") if finding.fix_code else ""
    if change and not applicable:
        change = preview(finding)
    hint = "<sub>Wrong? Reply with `/dispute` and your reason.</sub>"
    head = f"{ctx.badge(finding.check)} **{finding.severity.icon} {finding.severity.label} · {escape(finding.title)}**"
    marker = f"<!-- pr-review-gate:finding {finding.id} -->"
    ending = [hint] if finding.severity is not Severity.COULD else []
    return "\n\n".join([marker, head, _explain(finding, change), *ending])


def resolution_reply(finding: Finding, ctx: Context) -> str:
    """Render the reply that closes the thread of a fixed or withdrawn finding."""
    if finding.status is Status.FIXED:
        return f"✅ **Fixed in [`{finding.commit[:7]}`]({ctx.commit_url(finding.commit)}).**"
    if finding.status is Status.WITHDRAWN:
        return f"↩️ **Withdrawn.** {escape(finding.note)}\n\nIt does not block the merge."
    raise ValueError("an open finding has no resolution")


def dispute_reply(finding: Finding, verdict: Verdict, ctx: Context) -> str:
    """Render the answer to a dispute."""
    if finding.status is Status.WITHDRAWN:
        return resolution_reply(finding, ctx)
    reason = escape(verdict.reason)
    if verdict.outcome is Outcome.CONFIRMED:
        stands = f"{finding.severity.icon} **The finding stands.** {reason}\n\n"
        if not finding.blocks:
            return f"{stands}It does not block the merge."
        return f"{stands}You can still merge if you comment `/override` with a reason on the pull request."
    changed = f"{finding.severity.icon} **Now: {finding.severity.label}.** {reason}"
    return changed if finding.blocks else f"{changed}\n\nIt does not block the merge."
