"""The few GitHub calls the action needs, on the standard library only."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pr_review_gate.policy import status_description
from pr_review_gate.render import MARKER, finding_id

GATE = "review-gate"
"""Name of the commit status that branch protection can require."""

PAGE_SIZE = 100
Transport = Callable[[urllib.request.Request], bytes]


class GitHubError(RuntimeError):
    """GitHub refused a request."""

    def __init__(self, status: int, message: str) -> None:
        """Keep the HTTP *status* so callers can tell refusals apart."""
        super().__init__(f"GitHub answered {status}: {message}")
        self.status = status


def send(request: urllib.request.Request) -> bytes:
    """Send *request* and return the body, or raise ``GitHubError``."""
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:500]
        raise GitHubError(exc.code, detail) from exc


@dataclass(frozen=True, slots=True)
class PullRequest:
    """API access to one pull request."""

    repo: str
    number: int
    token: str
    bot: str = "github-actions[bot]"
    api: str = "https://api.github.com"
    transport: Transport = send

    def call(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        """Call ``/repos/{repo}/{path}`` and return the decoded answer."""
        data = None if payload is None else json.dumps(payload).encode()
        request = urllib.request.Request(
            f"{self.api}/repos/{self.repo}/{path}",
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "Content-Type": "application/json",
            },
        )
        body = self.transport(request)
        return json.loads(body) if body else None

    def _own_comments(self, path: str) -> list[dict[str, Any]]:
        """Return this bot's comments. Anyone can post a marker, so authorship counts."""
        found: list[dict[str, Any]] = []
        page = 1
        while True:
            batch = self.call("GET", f"{path}?per_page={PAGE_SIZE}&page={page}")
            found += [c for c in batch if (c.get("user") or {}).get("login") == self.bot]
            if len(batch) < PAGE_SIZE:
                return found
            page += 1

    def summary(self) -> dict[str, Any] | None:
        """Return the summary comment, if this bot has posted one."""
        comments = self._own_comments(f"issues/{self.number}/comments")
        return next((c for c in comments if c["body"].startswith(MARKER)), None)

    def write_summary(self, body: str, existing: dict[str, Any] | None) -> None:
        """Create the summary comment or replace the *existing* one."""
        if existing:
            self.call("PATCH", f"issues/comments/{existing['id']}", {"body": body})
        else:
            self.call("POST", f"issues/{self.number}/comments", {"body": body})

    def line_comments(self) -> dict[str, dict[str, Any]]:
        """Return this bot's comments at code lines, by finding id."""
        comments = self._own_comments(f"pulls/{self.number}/comments")
        return {key: c for c in comments if (key := finding_id(c["body"]))}

    def comment_on_lines(
        self, commit: str, path: str, first: int, last: int, body: str
    ) -> str | None:
        """Comment on lines; return the link, or ``None`` if they are not in the diff."""
        payload = {
            "commit_id": commit,
            "path": path,
            "line": last,
            "side": "RIGHT",
            "body": body,
        }
        if first < last:
            payload |= {"start_line": first, "start_side": "RIGHT"}
        try:
            return self.call("POST", f"pulls/{self.number}/comments", payload)["html_url"]
        except GitHubError as exc:
            if exc.status == 422:
                return None
            raise

    def reply(self, comment_id: int, body: str) -> None:
        """Reply in the thread of a line comment."""
        self.call("POST", f"pulls/{self.number}/comments/{comment_id}/replies", {"body": body})

    def set_gate(self, commit: str, state: str, description: str, url: str) -> None:
        """Set the commit status that allows or blocks the merge."""
        payload = {
            "state": state,
            "context": GATE,
            "description": status_description(description),
            "target_url": url,
        }
        self.call("POST", f"statuses/{commit}", payload)

    def data(self) -> dict[str, Any]:
        """Return the pull request as it is now."""
        return self.call("GET", f"pulls/{self.number}")

    def can_write(self, login: str) -> bool:
        """Whether *login* may push to the repository."""
        try:
            answer = self.call("GET", f"collaborators/{login}/permission")
        except GitHubError as exc:
            if exc.status == 404:
                return False
            raise
        return answer["permission"] in {"admin", "write"}
