"""Sign in to Claude with the identity of the workflow run, without a stored key."""

from __future__ import annotations

import json
import os
import threading
import urllib.request
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

AUDIENCE = "https://api.anthropic.com"
STORED = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN")
"""Variables with a stored key or token."""

REFRESH = 240.0
"""Seconds between two tokens. GitHub's tokens end after about five minutes."""


class IdentityError(RuntimeError):
    """GitHub gave no identity token; the text is meant for readers."""


def _fetch() -> str:
    url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL")
    if not url:
        raise IdentityError("the workflow needs the permission `id-token: write`")
    secret = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "")
    request = urllib.request.Request(  # noqa: S310  (the address comes from the runner)
        f"{url}&audience={AUDIENCE}", headers={"Authorization": f"Bearer {secret}"}
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as answer:  # noqa: S310
            token = str(json.load(answer)["value"])
    except (OSError, ValueError, KeyError) as exc:
        raise IdentityError("GitHub gave no identity token") from exc
    print(f"::add-mask::{token}")
    return token


def _write(path: Path) -> None:
    fresh = path.with_suffix(".new")
    fresh.touch(mode=0o600)
    fresh.write_text(_fetch(), encoding="utf-8")
    fresh.replace(path)


@contextmanager
def identity() -> Generator[dict[str, str]]:
    """Yield the variables that let one Claude process sign in.

    Nothing is set up without a federation rule. With one, stored keys are blanked, because
    Claude Code would prefer them. Each process needs a token
    of its own, because Anthropic accepts every token only once. While the process runs,
    the token is replaced regularly, so that the process can sign in again.

    Raises:
        IdentityError: There is no first token.
    """
    if not os.environ.get("ANTHROPIC_FEDERATION_RULE_ID"):
        yield {}
        return
    with TemporaryDirectory(prefix="pr-review-gate-identity-") as folder:
        path = Path(folder) / "token"
        _write(path)
        done = threading.Event()

        def refresh() -> None:
            while not done.wait(REFRESH):
                try:
                    _write(path)
                except IdentityError as exc:
                    print(f"::warning::{exc}")

        thread = threading.Thread(target=refresh, daemon=True)
        thread.start()
        try:
            yield {"ANTHROPIC_IDENTITY_TOKEN_FILE": str(path), **dict.fromkeys(STORED, "")}
        finally:
            done.set()
            thread.join()
