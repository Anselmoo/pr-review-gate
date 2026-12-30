from __future__ import annotations

from typing import Any

import pytest
from conftest import BOT

from pr_review_gate.commands import Command, parse
from pr_review_gate.render import MARKER, RERUN_MARKER

TICKED = f"{MARKER}\n- [x] {RERUN_MARKER} Run"


def event(
    body: str | None, action: str = "created", author: str = "dev", **extra: Any
) -> dict[str, Any]:
    return {
        "action": action,
        "sender": {"login": "dev"},
        "issue": {"number": 7, "pull_request": {}},
        "comment": {"body": body, "user": {"login": author}, **extra},
    }


@pytest.mark.parametrize(
    ("name", "payload", "expected"),
    [
        ("issue_comment", event("/override  hot\nfix"), Command("override", "dev", "hot fix")),
        ("issue_comment", event("/override"), Command("override", "dev")),
        ("issue_comment", event("please /override"), None),
        ("issue_comment", event("/overrides x"), None),
        ("issue_comment", event("/dispute x"), None),
        ("issue_comment", event(None), None),
        ("issue_comment", event(TICKED, "edited", BOT), Command("rerun", "dev")),
        ("issue_comment", event(TICKED, "edited"), None),
        ("issue_comment", event(TICKED.replace("[x]", "[ ]"), "edited", BOT), None),
        ("issue_comment", event("/override x", "edited"), None),
        ("issue_comment", event("/override x") | {"issue": {"number": 7}}, None),
        ("issue_comment", event("/override x") | {"sender": {"login": BOT}}, None),
        (
            "pull_request_review_comment",
            event("/dispute no", in_reply_to_id=5),
            Command("dispute", "dev", "no", 5),
        ),
        ("pull_request_review_comment", event("/dispute no"), None),
        ("pull_request_review_comment", event("/dispute no", "edited", in_reply_to_id=5), None),
        ("pull_request_review_comment", event("fine", in_reply_to_id=5), None),
    ],
)
def test_parse(name: str, payload: dict[str, Any], expected: Command | None) -> None:
    assert parse(name, payload, BOT) == expected
