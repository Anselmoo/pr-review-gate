"""Recognize what people ask for in a comment. Permission is checked by the caller."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from pr_review_gate.render import MARKER, RERUN_MARKER

_COMMAND = re.compile(r"\A\s*/(override|dispute)\b[ \t]*(.*)", re.DOTALL)
_TICKED = re.compile(rf"^- \[[xX]\] {re.escape(RERUN_MARKER)}", re.MULTILINE)


@dataclass(frozen=True, slots=True)
class Command:
    """A request from a person: ``override``, ``dispute`` or ``rerun``."""

    kind: str
    actor: str
    reason: str = ""
    parent: int | None = None
    """For a dispute, the line comment that was answered."""


def parse(name: str, event: dict[str, Any], bot: str) -> Command | None:
    """Return the command in a GitHub event, or ``None`` if there is none.

    Args:
        name: The event name, for example ``issue_comment``.
        event: The event payload.
        bot: Login of the account that posts the reviews.
    """
    actor = event["sender"]["login"]
    comment = event.get("comment") or {}
    body = comment.get("body") or ""
    if actor == bot:
        return None
    if name == "issue_comment" and "pull_request" in event["issue"]:
        ours = comment["user"]["login"] == bot and body.startswith(MARKER)
        if event["action"] == "edited":
            return Command("rerun", actor) if ours and _TICKED.search(body) else None
        match = _COMMAND.match(body)
        if match and match[1] == "override":
            return Command("override", actor, " ".join(match[2].split()))
    if name == "pull_request_review_comment" and event["action"] == "created":
        match = _COMMAND.match(body)
        parent = comment.get("in_reply_to_id")
        if match and match[1] == "dispute" and parent:
            return Command("dispute", actor, match[2].strip(), parent)
    return None
