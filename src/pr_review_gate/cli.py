"""Handle the GitHub event that started a workflow run."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from pathlib import Path

from pr_review_gate import publish
from pr_review_gate.agents import parse_agents
from pr_review_gate.commands import parse
from pr_review_gate.github import PullRequest
from pr_review_gate.render import Context
from pr_review_gate.review import (
    SECOND_OPINION,
    Settings,
    dispute,
    has_second_opinion,
    review,
)


def settings_from(env: Mapping[str, str]) -> Settings:
    """Read the inputs of the action.

    Raises:
        ValueError: An input has no valid value.
    """
    when = env["REVIEW_SECOND_OPINION"]
    if when not in {"never", "label", "always"}:
        raise ValueError("second_opinion must be never, label or always")
    budget = float(env["REVIEW_MAX_BUDGET_USD"])
    if not 0 < budget < float("inf"):
        raise ValueError("max_budget_usd must be a positive number")
    show_cost = env["REVIEW_SHOW_COST"]
    if show_cost not in {"true", "false"}:
        raise ValueError("show_cost must be true or false")
    # owner/repo/.github/workflows/review.yml@refs/heads/main
    workflow = env.get("GITHUB_WORKFLOW_REF", "").partition("@")[0].split("/", 2)[-1]
    return Settings(
        model=env["REVIEW_MODEL"],
        verify_model=env["REVIEW_VERIFY_MODEL"],
        second_model=env["REVIEW_SECOND_MODEL"],
        second_opinion=when,
        budget=budget,
        effort=env["REVIEW_EFFORT"],
        skip_authors=tuple(a.strip() for a in env["REVIEW_SKIP_AUTHORS"].split(",") if a.strip()),
        workflow=workflow,
        agents=parse_agents(env["REVIEW_AGENTS"]),
        show_cost=show_cost == "true",
    )


def running_version(module: Path) -> tuple[str, str]:
    """Return the repository and the ref of the action that runs, or two empty strings.

    The runner puts an action into ``_actions/<owner>/<repo>/<ref>``.
    """
    found = re.search(r"/_actions/([^/]+/[^/]+)/(.+)/src/pr_review_gate/", module.as_posix())
    return (found[1], found[2]) if found else ("", "")


def _pull_request(number: int) -> tuple[PullRequest, Context]:
    env = os.environ
    repo, server = env["GITHUB_REPOSITORY"], env.get("GITHUB_SERVER_URL", "https://github.com")
    pr = PullRequest(
        repo,
        number,
        env["GITHUB_TOKEN"],
        bot=env.get("REVIEW_BOT") or "github-actions[bot]",
        api=env.get("GITHUB_API_URL", "https://api.github.com"),
    )
    run_url = f"{server}/{repo}/actions/runs/{env.get('GITHUB_RUN_ID', '')}"
    return pr, Context(repo, number, run_url, server, *running_version(Path(__file__)))


def main() -> int:
    """Review, answer a command or do nothing; return the exit code.

    A red gate is a result, so it ends with 0. Only a run without a result fails.
    """
    name = os.environ["GITHUB_EVENT_NAME"]
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    thing = event.get("issue") or event.get("pull_request")
    if thing is None:
        print(f"::error::The event {name} does not belong to a pull request")
        return 1
    try:
        settings = settings_from(os.environ)
    except ValueError as exc:
        print(f"::error::{exc}")
        return 1
    pr, ctx = _pull_request(thing["number"])

    if name == "pull_request":
        if event["action"] == "labeled" and event["label"]["name"] != SECOND_OPINION:
            print("::notice::This label does not start a review.")
            return 0
        if event["action"] == "edited" and "base" not in event.get("changes", {}):
            print("::notice::A new title or description does not start a review.")
            return 0
        pull = pr.data()
        if pull["head"]["sha"] != event["pull_request"]["head"]["sha"]:
            print("::notice::There is a newer commit, which gets its own review.")
            return 0
        # A pull request opened with the label sends two events for the same commit.
        if event["action"] == "labeled" and has_second_opinion(pr, pull["head"]["sha"], settings):
            print("::notice::This commit already has a second opinion.")
            return 0
        return 0 if review(pr, ctx, pull, settings) else 1

    command = parse(name, event, pr.bot)
    if command is None:
        print("::notice::Nothing to do for this comment.")
        return 0
    if command.kind == "override":
        done = publish.override(pr, ctx, command.actor, command.reason)
        if not done:
            print("::error::/override needs a reason and write access")
        return 0 if done else 1
    if not pr.can_write(command.actor):
        print(f"::warning::/{command.kind} needs write access")
        return 0
    if command.kind == "dispute":
        return 0 if dispute(pr, ctx, command, settings) else 1
    return 0 if review(pr, ctx, pr.data(), settings) else 1
