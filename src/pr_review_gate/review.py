"""The review itself: what to ask, whom, and in which order."""

from __future__ import annotations

import json
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from pr_review_gate import publish
from pr_review_gate.agents import FOLDER, Agent
from pr_review_gate.changes import Changes, ChangesError
from pr_review_gate.claude import Claude, ModelError
from pr_review_gate.commands import Command
from pr_review_gate.flags import automatic
from pr_review_gate.github import GitHubError, PullRequest
from pr_review_gate.models import Finding, ReportError, Review, Status, Verdict, objects
from pr_review_gate.policy import build_review, needs_verdict, parse_findings, settle
from pr_review_gate.prompts import fill, load
from pr_review_gate.render import Context
from pr_review_gate.source import Source

RULES_FILE = "REVIEW.md"
SECOND_OPINION = "second-opinion"
"""Label that asks for a second, independent search."""


@dataclass(frozen=True, slots=True)
class Settings:
    """What the workflow configures."""

    model: str
    verify_model: str
    second_model: str
    second_opinion: str
    budget: float
    effort: str
    skip_authors: tuple[str, ...]
    agents: tuple[Agent, ...] = ()
    workflow: str = ""
    """Path of the workflow that runs the review."""
    show_cost: bool = False
    """Whether the summary comment names the cost, visibly and in its stored state."""

    def published(self, review: Review) -> Review:
        """Return *review* without its cost, unless the cost may be shown."""
        return review if self.show_cost else replace(review, cost=0.0, total_cost=0.0)


def _described(findings: Iterable[Finding], *keys: str) -> str:
    rows = [{key: getattr(f, key) for key in ("id", *keys)} for f in findings]
    return json.dumps(rows, indent=1, ensure_ascii=False) if rows else ""


_CLAIM = ("path", "line", "end_line", "severity", "title", "trigger", "effect", "evidence")
_CLAIM += ("fix", "fix_code")


def _from_fork(pull: dict[str, Any]) -> bool:
    """Whether the code comes from another repository, also one deleted since."""
    origin = (pull["head"].get("repo") or {}).get("full_name")
    return origin != pull["base"]["repo"]["full_name"]


def review(pr: PullRequest, ctx: Context, pull: dict[str, Any], settings: Settings) -> bool:
    """Review a pull request and publish the result; return whether there is one."""
    commit, author = pull["head"]["sha"], pull["user"]["login"]
    if pull.get("draft"):
        print("::notice::Drafts are not reviewed.")
        return True
    if _from_fork(pull):
        text = "Not reviewed: pull requests from forks are not reviewed"
        print(f"::notice::{text}")
        # A fork gets a read-only token, so the gate then stays unset and does not pass.
        with suppress(GitHubError):
            pr.set_gate(commit, "error", text, ctx.run_url)
        return True
    try:
        changes = Changes.between(pull["base"]["sha"], commit)
        if author in settings.skip_authors:
            hold = _hold(settings, changes)
            text = hold or f"Not reviewed: {author} is in skip_authors"
            pr.set_gate(commit, "failure" if hold else "success", text, ctx.run_url)
            return True
        publish.start(pr, ctx, commit, len(changes.files))
        with TemporaryDirectory(prefix="pr-review-gate-") as temp:
            result = _examine(pr, pull, settings, changes, Path(temp) / "repo")
        publish.finish(pr, ctx, result)
    except (ChangesError, ModelError) as exc:
        return _failed(pr, ctx, commit, str(exc))
    except ReportError as exc:
        print(f"::error::{exc}")
        return _failed(pr, ctx, commit, "the review returned no usable result")
    except (GitHubError, OSError) as exc:
        print(f"::error::{exc}")
        return _failed(pr, ctx, commit, "a request to GitHub failed")
    return True


def has_second_opinion(pr: PullRequest, commit: str, settings: Settings) -> bool:
    """Whether *commit* already has a finished review with a second opinion."""
    done = publish.previous_review(pr)
    return done is not None and done.commit == commit and _second(settings) in done.models


def _second(settings: Settings) -> str:
    """Name the second search, also when it uses the model of the first one."""
    return f"second opinion by {settings.second_model}"


def _failed(pr: PullRequest, ctx: Context, commit: str, reason: str) -> bool:
    print(f"::error::Not reviewed: {reason}")
    publish.fail(pr, ctx, commit, reason)
    return False


def _examine(
    pr: PullRequest, pull: dict[str, Any], settings: Settings, changes: Changes, folder: Path
) -> Review:
    folder.mkdir()
    changes.write_files(folder)
    source, target = Source(changes.head), Source(changes.base)
    previous = publish.previous_review(pr)
    claude = Claude(folder, settings.budget, settings.effort)
    diff = changes.for_prompt(folder)
    known = previous.with_status(Status.OPEN) if previous else []
    material = {
        "description": f"{pull['title']}\n\n{pull.get('body') or ''}",
        "diff": diff,
        "rules": target.text(RULES_FILE),
        "previous": _described(known, "path", "line", "title", "trigger", "effect"),
    }
    prompt = fill("find", agent="", **material)
    schema = load("schemas/findings.json")
    labels = {label["name"] for label in pull.get("labels", [])}
    twice = settings.second_opinion == "always" or (
        settings.second_opinion == "label" and SECOND_OPINION in labels
    )
    models = [settings.model]
    report = claude.ask(prompt, schema, settings.model, share=0.4 if twice else 0.6)
    if twice:
        other = claude.ask(prompt, schema, settings.second_model, share=0.6)
        report = combine(report, other)
        models.append(_second(settings))

    # The agents come from the target branch, so a pull request cannot change its reviewers.
    agents = [a for a in settings.agents if a.concerns(changes.files)]
    for position, agent in enumerate(agents):
        if not (instructions := agent.instructions(target)):
            missed = f"no file with its instructions is in {FOLDER} on the target branch"
            report = with_agent(report, agent, missed=missed)
            continue
        question = fill("find", agent=instructions, **material)
        # The agents divide half of what the search left. The check of the findings needs the
        # rest, because without it there is no review at all.
        share = 1 / (2 * len(agents) - position)
        try:
            answer = claude.ask(question, schema, settings.model, share=share)
        except ModelError as exc:
            report = with_agent(report, agent, missed=str(exc))
        else:
            report = with_agent(report, agent, answer)
            models.append(f"agent {agent.name}")

    doubtful = [f for f in parse_findings(report, source) if needs_verdict(f)]
    verdicts = None
    if doubtful:
        question = fill("verify", diff=diff, findings=_described(doubtful, *_CLAIM))
        verdicts = claude.ask(question, load("schemas/verdicts.json"), settings.verify_model)
        models.append(f"verified by {settings.verify_model}")
    result = build_review(
        report, verdicts, source=source, previous=previous, models=models, cost=claude.spent
    )
    flags = (*automatic(changes, skip=settings.workflow), *result.flags)
    approved = previous.approved if previous else ""
    result = replace(
        result,
        hold=_hold(settings, changes, approved),
        workflow=changes.version(settings.workflow),
        approved=approved,
        flags=flags,
    )
    return settings.published(result)


def _hold(settings: Settings, changes: Changes, approved: str = "") -> str:
    """Say why a person has to check these changes, or return nothing.

    A version of the workflow that a person has *approved* needs no second look.
    """
    if changes.version(settings.workflow) in ("", approved):
        return ""
    return f"This changes {settings.workflow}, which runs this review. A person has to check it"


def with_agent(report: Any, agent: Agent, answer: Any = None, *, missed: str = "") -> Any:
    """Add what *agent* found to *report*, or say why it found nothing.

    An agent looks at one subject only. So it does not decide whether older findings are
    fixed, and an agent that fails does not cost the rest of the review.
    """
    if missed:
        print(f"::warning::Agent {agent.name} did not review: {missed}")
        lost = f"Agent {agent.name}: {missed}"
        return report | {"not_checked": [*report["not_checked"], lost]}
    notes = {
        key: [*report[key], *(f"{agent.name}: {note}" for note in answer[key])]
        for key in ("checked", "not_checked")
    }
    return report | notes | {"findings": objects(report, "findings") + objects(answer, "findings")}


def combine(first: Any, second: Any) -> dict[str, Any]:
    """Join two independent reports. An open finding is fixed only if both say so."""
    ones, others = (
        {str(r.get("id")): r for r in objects(report, "previous")} for report in (first, second)
    )
    known = []
    for key in ones | others:
        answers = [report[key] for report in (ones, others) if key in report]
        still_open = [answer for answer in answers if answer.get("fixed") is not True]
        # The schema cannot make a report name every open finding, so a missing one is not fixed.
        fixed = not still_open and len(answers) == 2
        # Only an answer that still sees the problem knows its current line.
        known.append((still_open or answers)[0] | {"fixed": fixed})
    return first | {
        "findings": objects(first, "findings") + objects(second, "findings"),
        "flags": objects(first, "flags") + objects(second, "flags"),
        "previous": known,
        "checked": list(dict.fromkeys([*first["checked"], *second["checked"]])),
        "not_checked": list(dict.fromkeys([*first["not_checked"], *second["not_checked"]])),
    }


def dispute(pr: PullRequest, ctx: Context, command: Command, settings: Settings) -> bool:
    """Check one finding again with the developer's reason, and answer in its thread."""
    parent = command.parent or 0
    comments = pr.line_comments()
    key = next((k for k, c in comments.items() if c["id"] == parent), None)
    current = publish.previous_review(pr)
    match = [f for f in current.with_status(Status.OPEN) if f.id == key] if current else []
    if not current or not match:
        pr.reply(parent, "This finding is not open any more, so there is nothing to check.")
        return True
    if not command.reason:
        pr.reply(parent, "Please add your reason after `/dispute`, so that it can be checked.")
        return True
    try:
        with TemporaryDirectory(prefix="pr-review-gate-") as temp:
            folder = Path(temp) / "repo"
            folder.mkdir()
            Changes("", current.commit, (), "").write_files(folder)
            claude = Claude(folder, settings.budget, settings.effort)
            question = fill("dispute", finding=_described(match, *_CLAIM), reason=command.reason)
            answer = claude.ask(question, load("schemas/verdicts.json"), settings.verify_model)
            verdicts = [Verdict.from_model(raw) for raw in objects(answer, "verdicts")]
            verdict = next((v for v in verdicts if v.id == key), None)
            if verdict is None:
                raise ReportError("the answer does not name the disputed finding")
    except (ChangesError, ModelError, ReportError) as exc:
        print(f"::error::{exc}")
        pr.reply(parent, "The check did not finish, so the finding stays as it is.")
        return False
    settled = settings.published(settle(current, verdict, claude.spent))
    publish.settled(pr, ctx, settled, verdict, parent)
    return True
