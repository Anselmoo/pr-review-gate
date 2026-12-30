"""Model runs against a small stand-in for the ``claude`` command."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from pr_review_gate import claude as module
from pr_review_gate.claude import Claude, ModelError

GOOD = {"subtype": "success", "structured_output": {"a": 1}, "total_cost_usd": 0.5}
NO_ANSWER = {"subtype": "error_max_structured_output_retries", "total_cost_usd": 0.5}


@pytest.fixture
def fake(tmp_path: Path) -> Any:
    """Return a function that lines up answers and gives the client that gets them."""

    def answers(*results: Any, budget: float = 2.0) -> Claude:
        for number, result in enumerate(results):
            text = result if isinstance(result, str) else json.dumps(result)
            (tmp_path / f"answer{number}").write_text(text)
        script = tmp_path / "claude"
        script.write_text(
            f"#!{sys.executable}\n"
            "import json, os, pathlib, sys\n"
            f"here = pathlib.Path({str(tmp_path)!r})\n"
            "n = len(list(here.glob('call*')))\n"
            "call = [sys.argv[1:], dict(os.environ), sys.stdin.read(), os.getcwd()]\n"
            "(here / f'call{n}').write_text(json.dumps(call))\n"
            "print((here / f'answer{n}').read_text())\n"
        )
        script.chmod(0o755)
        (tmp_path / "work").mkdir()
        return Claude(tmp_path / "work", budget, command=str(script))

    return answers


def call(tmp_path: Path, number: int = 0) -> list[Any]:
    return json.loads((tmp_path / f"call{number}").read_text())


def test_run_has_no_shell_no_github_token_and_no_project_settings(
    fake: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "secret")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "token")
    client = fake(GOOD)
    assert client.ask("prompt", "{}", "sonnet", share=0.5) == {"a": 1}
    assert client.spent == 0.5
    args, env, prompt, folder = call(tmp_path)
    assert {"--restricted", "--safe-mode", "--strict-mcp-config"} <= set(args)
    assert args[args.index("--tools") + 1] == "Read,Grep,Glob"
    assert args[args.index("--max-budget-usd") + 1] == "1.00"
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "token"
    assert not {"GITHUB_TOKEN", "ANTHROPIC_API_KEY"} & set(env)
    assert prompt == "prompt"
    assert folder == str(tmp_path / "work")


def test_second_attempt_stays_in_the_share(fake: Any, tmp_path: Path) -> None:
    fake(NO_ANSWER, GOOD, budget=2.0).ask("prompt", "{}", "sonnet", share=0.5)
    args = call(tmp_path, 1)[0]
    assert args[args.index("--max-budget-usd") + 1] == "0.50"


def test_second_attempt_stays_in_the_budget(fake: Any, tmp_path: Path) -> None:
    client = fake(NO_ANSWER, GOOD, budget=0.8)
    assert client.ask("p", "{}", "m") == {"a": 1}
    args = call(tmp_path, 1)[0]
    assert args[args.index("--max-budget-usd") + 1] == "0.30"


@pytest.mark.parametrize(
    ("results", "budget", "message"),
    [
        ([NO_ANSWER, NO_ANSWER], 2.0, "no usable result"),
        ([{"subtype": "success", "stop_reason": "refusal"}] * 2, 2.0, "no usable result"),
        ([NO_ANSWER], 0.5, r"cost limit \(`max_budget_usd`\) was reached"),
        (
            [{"subtype": "error_max_budget_usd", "total_cost_usd": 2}],
            2.0,
            r"cost limit \(`max_budget_usd`\) was reached",
        ),
        (
            [{"subtype": "success", "is_error": True, "api_error": "no_credential"}],
            2.0,
            r"could not be reached \(no_credential\)",
        ),
        (
            [
                {
                    "subtype": "success",
                    "is_error": True,
                    "result": "API Error: Token exchange failed",
                }
            ],
            2.0,
            r"could not be reached \(the workload identity was refused\)",
        ),
        (["boom"], 2.0, "stopped without an answer"),
        (["[]"], 2.0, "stopped without an answer"),
    ],
)
def test_no_answer(fake: Any, results: list[Any], budget: float, message: str) -> None:
    with pytest.raises(ModelError, match=message):
        fake(*results, budget=budget).ask("p", "{}", "m")


def test_the_error_says_that_only_a_share_ran_out(fake: Any) -> None:
    used_up = {"subtype": "error_max_budget_usd", "total_cost_usd": 1.2}
    with pytest.raises(ModelError, match="used up its share of the cost limit"):
        fake(used_up, budget=2.0).ask("p", "{}", "m", share=0.6)


def test_missing_and_slow_command(fake: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    client = fake(GOOD)
    monkeypatch.setattr(module, "TIMEOUT", 0)
    with pytest.raises(ModelError, match="too long"):
        client.ask("p", "{}", "m")
    client.command = "/does/not/exist"
    with pytest.raises(ModelError, match="could not be started"):
        client.ask("p", "{}", "m")
