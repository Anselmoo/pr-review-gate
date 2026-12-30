from __future__ import annotations

import json
import re
import urllib.request
from dataclasses import dataclass, field
from typing import Any

import pytest

from pr_review_gate.github import GitHubError, PullRequest
from pr_review_gate.render import Context
from pr_review_gate.source import Source

BOT = "github-actions[bot]"
SHA = "a" * 40
SHA2 = "b" * 40


@dataclass
class FakeGitHub:
    """An in-memory pull request behind the real client."""

    issue_comments: list[dict[str, Any]] = field(default_factory=list)
    line_comments: list[dict[str, Any]] = field(default_factory=list)
    replies: list[tuple[int, str]] = field(default_factory=list)
    statuses: list[dict[str, Any]] = field(default_factory=list)
    pull: dict[str, Any] = field(default_factory=lambda: {"head": {"sha": SHA}})
    permissions: dict[str, str] = field(default_factory=dict)
    refuse_line_comments: int = 0
    refuse_ranges: bool = False
    posted: list[dict[str, Any]] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)

    def __call__(self, request: urllib.request.Request) -> bytes:
        assert isinstance(request.data, bytes | None)
        payload = json.loads(request.data) if request.data else {}
        method = request.get_method()
        path = request.full_url.split("/repos/o/r/")[1]
        self.calls.append(f"{method} {path}")
        answer = self.route(method, path, payload)
        return b"" if answer is None else json.dumps(answer).encode()

    def route(self, method: str, path: str, payload: dict[str, Any]) -> Any:
        if match := re.fullmatch(r"(issues|pulls)/7/comments\?per_page=100&page=(\d+)", path):
            comments = self.issue_comments if match[1] == "issues" else self.line_comments
            page = int(match[2])
            return comments[(page - 1) * 100 : page * 100]
        if match := re.fullmatch(r"issues/comments/(\d+)", path):
            next(c for c in self.issue_comments if c["id"] == int(match[1])).update(payload)
            return {}
        if path == "issues/7/comments":
            self.issue_comments.append(comment(len(self.issue_comments) + 1, payload["body"]))
            return {}
        if path == "pulls/7/comments":
            if self.refuse_line_comments:
                raise GitHubError(self.refuse_line_comments, "no")
            if self.refuse_ranges and "start_line" in payload:
                raise GitHubError(422, "no")
            self.posted.append(payload)
            new = comment(len(self.line_comments) + 100, payload["body"])
            self.line_comments.append(new)
            return new
        if match := re.fullmatch(r"pulls/7/comments/(\d+)/replies", path):
            self.replies.append((int(match[1]), payload["body"]))
            return {}
        if path.startswith("statuses/"):
            self.statuses.append({"sha": path.split("/")[1], **payload})
            return None
        if path == "pulls/7":
            return self.pull
        match = re.fullmatch(r"collaborators/(.+)/permission", path)
        assert match, f"{method} {path}"
        if match[1] == "broken":
            raise GitHubError(500, "down")
        if match[1] not in self.permissions:
            raise GitHubError(404, "Not Found")
        return {"permission": self.permissions[match[1]]}


def comment(number: int, body: str, login: str = BOT) -> dict[str, Any]:
    return {
        "id": number,
        "body": body,
        "user": {"login": login},
        "html_url": f"https://github.com/o/r/pull/7#c{number}",
    }


@pytest.fixture
def hub() -> FakeGitHub:
    return FakeGitHub(permissions={"dev": "write", "guest": "read"})


@pytest.fixture
def pr(hub: FakeGitHub) -> PullRequest:
    return PullRequest("o/r", 7, "t0ken", transport=hub)


@pytest.fixture
def ctx() -> Context:
    return Context("o/r", 7, "https://github.com/o/r/actions/runs/1")


def raw(**changes: Any) -> dict[str, Any]:
    """A finding as the model returns it."""
    return {
        "path": "src/tree.py",
        "line": 10,
        "check": "json-contract",
        "severity": "must",
        "title": "`--json` prints a traceback",
        "trigger": "the lock cannot be read",
        "effect": "stdout holds no JSON",
        "proof": "code_path",
        "evidence": "src/tree.py:10 open(lock)",
        "fix": "catch OSError",
    } | changes


def report(*findings: dict[str, Any], **changes: Any) -> dict[str, Any]:
    return {
        "summary": "One path breaks.",
        "findings": list(findings),
        "flags": [],
        "previous": [],
        "checked": ["error paths"],
        "not_checked": [],
    } | changes


def numbered(commit: str, first: int = 1) -> Source:
    return Source(commit, {"src/tree.py": [f"line {n}" for n in range(first, 61)]})


def verdict(finding_id: str, outcome: str = "confirmed", **changes: Any) -> dict[str, Any]:
    return {"id": finding_id, "outcome": outcome, "reason": "seen in the code"} | changes


@pytest.fixture
def code() -> Source:
    """A file in which line N holds ``line N``."""
    return numbered(SHA)
