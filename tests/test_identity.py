from __future__ import annotations

import io
import json
import time
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from pr_review_gate import identity as module
from pr_review_gate.claude import Claude, ModelError
from pr_review_gate.identity import IdentityError, identity

NAME = "ANTHROPIC_IDENTITY_TOKEN_FILE"


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """A runner that hands out numbered tokens; an exception in the list is raised."""
    monkeypatch.setenv("ANTHROPIC_FEDERATION_RULE_ID", "fdrl_1")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", "https://runner.example/token?v=1")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "runner")
    answers: list[Any] = []

    def urlopen(request: urllib.request.Request, timeout: float) -> io.BytesIO:
        assert request.full_url.endswith("?v=1&audience=https://api.anthropic.com")
        assert request.get_header("Authorization") == "Bearer runner"
        answer = answers.pop(0) if answers else {"value": "last"}
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(json.dumps(answer).encode())

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return answers


def test_token_is_replaced_and_then_removed(
    github: list[Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(module, "REFRESH", 0.01)
    github += [{"value": "first"}, OSError("down"), {"value": "second"}]
    with identity() as env:
        path = Path(env[NAME])
        assert path.stat().st_mode & 0o077 == 0
        end = time.monotonic() + 10
        while path.read_text() != "last" and time.monotonic() < end:
            time.sleep(0.01)
        assert path.read_text() == "last"
    assert not path.exists()
    out = capsys.readouterr().out
    assert "::add-mask::first" in out
    assert "::warning::GitHub gave no identity token" in out


def test_identity_wins_over_a_stored_key(
    github: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    with identity() as env:
        assert env["ANTHROPIC_API_KEY"] == env["CLAUDE_CODE_OAUTH_TOKEN"] == ""
    monkeypatch.delenv("ANTHROPIC_FEDERATION_RULE_ID")
    with identity() as env:
        assert env == {}


def test_missing_permission_and_bad_answer(
    github: list[Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    github.append({"message": "no"})
    with pytest.raises(IdentityError, match="gave no"), identity():
        pass
    monkeypatch.delenv("ACTIONS_ID_TOKEN_REQUEST_URL")
    with pytest.raises(ModelError, match="id-token: write"):
        Claude(tmp_path, 1.0).ask("p", "{}", "m")
