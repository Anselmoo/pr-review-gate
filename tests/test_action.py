"""The action and its workflow, as GitHub reads them."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).parent.parent


def read(name: str) -> Any:
    return yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))


def test_inputs_match_their_use() -> None:
    inputs = set(read("action.yml")["inputs"])
    used = re.findall(r"\$\{\{ inputs\.(\w+) \}\}", (ROOT / "action.yml").read_text())
    assert set(used) == inputs
    steps = read(".github/workflows/review.yml")["jobs"]["review"]["steps"]
    (step,) = (s for s in steps if s["uses"].startswith("Anselmoo/pr-review-gate@"))
    assert set(step["with"]) <= inputs


def test_review_step_sets_every_variable_the_code_reads() -> None:
    env = read("action.yml")["runs"]["steps"][-1]["env"]
    code = (ROOT / "src/pr_review_gate/cli.py").read_text()
    assert set(re.findall(r"REVIEW_\w+", code)) <= set(env)


def test_workflows_name_actions_by_commit() -> None:
    # A tag can be moved to other code later. The version comment is what Dependabot updates.
    for workflow in (ROOT / ".github/workflows").glob("*.yml"):
        for used in re.findall(r"(?m)^[ -]*uses: (.+)", workflow.read_text(encoding="utf-8")):
            assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}  # v[\d.]+", used), (
                f"{workflow.name}: {used}"
            )
