"""Run Claude Code without a shell, on a copy of the reviewed files."""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pr_review_gate.identity import IdentityError, identity

TOOLS = "Read,Grep,Glob"
TIMEOUT = 1500
"""Seconds before a single model run is given up."""

_PASSED_ON = (
    "PATH",
    "HOME",
    "LANG",
    "TMPDIR",
    "ANTHROPIC_",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "NODE_EXTRA_CA_CERTS",
    "SSL_CERT_",
)
"""Start of each environment variable the model run gets. No GitHub token is among them."""


class ModelError(RuntimeError):
    """A model run ended without a usable answer; the text is meant for readers."""


@dataclass(slots=True)
class Claude:
    """Model runs that share one budget."""

    folder: Path
    budget: float
    effort: str = "high"
    command: str = "claude"
    spent: float = field(default=0.0, init=False)

    def ask(self, prompt: str, schema: str, model: str, *, share: float = 1.0) -> Any:
        """Return the answer to *prompt*, in the shape of *schema*.

        Args:
            prompt: The full prompt.
            schema: A JSON schema as text.
            model: The model id.
            share: Part of the remaining budget this question may use.

        Raises:
            ModelError: There is no answer, for example because the budget is used up.
        """
        before, limit = self.spent, (self.budget - self.spent) * share
        for _ in range(2):
            left = limit - (self.spent - before)
            if left < 0.01:
                break
            result = self._run(prompt, schema, model, left)
            self.spent += float(result.get("total_cost_usd") or 0.0)
            if result.get("is_error") and result.get("subtype") == "success":
                print(f"::error::{' '.join(str(result.get('result')).split())[:500]}")
                raise ModelError(f"Claude could not be reached ({_cause(result)})")
            if result.get("subtype") == "error_max_budget_usd":
                break
            if result.get("subtype") == "success" and result.get("structured_output") is not None:
                return result["structured_output"]
            print(f"::warning::{model} gave no usable answer ({_cause(result)})")
        else:
            raise ModelError("the review returned no usable result")
        if share < 1:
            raise ModelError("one step used up its share of the cost limit (`max_budget_usd`)")
        raise ModelError("the cost limit (`max_budget_usd`) was reached")

    def _run(self, prompt: str, schema: str, model: str, limit: float) -> dict[str, Any]:
        command = [
            *(self.command, "--print", "--output-format", "json", "--no-session-persistence"),
            # The files come from a pull request: load no settings, hooks or servers from them.
            *("--restricted", "--safe-mode", "--strict-mcp-config"),
            *("--tools", TOOLS, "--allowedTools", TOOLS, "--permission-mode", "dontAsk"),
            *("--model", model, "--effort", self.effort),
            *("--max-budget-usd", f"{limit:.2f}", "--json-schema", schema),
        ]
        env = {k: v for k, v in os.environ.items() if k.upper().startswith(_PASSED_ON)}
        try:
            with identity() as sign_in:
                env = {k: v for k, v in (env | sign_in).items() if v}
                done = subprocess.run(
                    command,
                    input=prompt,
                    cwd=self.folder,
                    env=env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=TIMEOUT,
                    check=False,
                )
        except IdentityError as exc:
            raise ModelError(str(exc)) from exc
        except subprocess.TimeoutExpired as exc:
            raise ModelError("the review took too long") from exc
        except OSError as exc:
            raise ModelError("Claude Code could not be started") from exc
        try:
            result = json.loads(done.stdout)
        except ValueError:
            result = None
        if not isinstance(result, dict):
            print(f"::error::Claude Code exited with {done.returncode}")
            print(done.stderr[-2000:])
            raise ModelError("Claude Code stopped without an answer")
        return result


def _cause(result: dict[str, Any]) -> str:
    if "Token exchange failed" in str(result.get("result")):
        return "the workload identity was refused"
    cause = result.get("api_error") or result.get("stop_reason") or result.get("subtype")
    return " ".join(str(cause).split())[:80]
