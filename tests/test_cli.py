"""Whole runs: a GitHub event and scripted model answers in, a pull request out."""

from __future__ import annotations

import json
import runpy
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from conftest import BOT, SHA, FakeGitHub, comment, raw, report, verdict
from test_changes import git

from pr_review_gate import cli
from pr_review_gate.claude import Claude, ModelError
from pr_review_gate.github import GitHubError, PullRequest
from pr_review_gate.render import MARKER, RERUN_MARKER, decode_state
from pr_review_gate.review import combine

Answer = Any


class World:
    """A checkout, a pull request and a queue of model answers."""

    def __init__(self, hub: FakeGitHub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.hub, self.tmp, self.patch = hub, tmp_path, monkeypatch
        self.answers: list[Answer] = []
        self.asked: list[tuple[str, str]] = []
        self.shares: list[float] = []

    def ask(self, claude: Claude, prompt: str, schema: str, model: str, *, share: float = 1) -> Any:
        json.loads(schema)
        self.asked.append((model, prompt))
        self.shares.append(share)
        claude.spent += 0.25
        answer = self.answers.pop(0)
        if callable(answer):
            answer = answer(prompt)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def run(self, name: str, event: dict[str, Any], *answers: Answer) -> int:
        self.answers = list(answers)
        self.asked, self.shares = [], []
        path = self.tmp / "event.json"
        path.write_text(json.dumps(event))
        self.patch.setenv("GITHUB_EVENT_PATH", str(path))
        self.patch.setenv("GITHUB_EVENT_NAME", name)
        code = cli.main()
        assert not self.answers, "the model was asked less often than expected"
        return code

    def push(self, *answers: Answer, action: str = "synchronize", **event: Any) -> int:
        payload = {"action": action, "pull_request": self.hub.pull, **event}
        return self.run("pull_request", payload, *answers)

    @property
    def body(self) -> str:
        return self.hub.issue_comments[0]["body"]

    @property
    def gate(self) -> tuple[str, str]:
        return self.hub.statuses[-1]["state"], self.hub.statuses[-1]["description"]


@pytest.fixture
def world(hub: FakeGitHub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    checkout = tmp_path / "checkout"
    (checkout / "src").mkdir(parents=True)
    monkeypatch.chdir(checkout)
    git("init", "-q", "-b", "main")
    Path("REVIEW.md").write_text("Never touch the lock.\n")
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    lines = [f"line {n}" for n in range(1, 21)]
    lines[11] = lines[9]
    Path("src/tree.py").write_text("\n".join(lines))
    git("add", ".")
    git("commit", "-qm", "change")
    repo = {"full_name": "o/r"}
    hub.pull = {
        "number": 7,
        "title": "Add a tree",
        "body": None,
        "user": {"login": "dev"},
        "head": {"sha": git("rev-parse", "HEAD"), "repo": repo},
        "base": {"sha": base, "repo": repo},
        "labels": [],
    }
    for name, value in {
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_TOKEN": "t",
        "GITHUB_RUN_ID": "1",
        "GITHUB_WORKFLOW_REF": "o/r/.github/workflows/review.yml@refs/heads/main",
        "REVIEW_MODEL": "sonnet",
        "REVIEW_VERIFY_MODEL": "opus",
        "REVIEW_SECOND_MODEL": "second",
        "REVIEW_SECOND_OPINION": "label",
        "REVIEW_MAX_BUDGET_USD": "2",
        "REVIEW_EFFORT": "high",
        "REVIEW_AGENTS": "",
        "REVIEW_SHOW_COST": "false",
        "REVIEW_SKIP_AUTHORS": "dependabot[bot], renovate[bot]",
    }.items():
        monkeypatch.setenv(name, value)
    for name in ("GITHUB_SERVER_URL", "GITHUB_API_URL", "REVIEW_BOT"):
        monkeypatch.delenv(name, raising=False)

    def client(*args: Any, **kwargs: Any) -> PullRequest:
        return PullRequest(*args, **kwargs, transport=hub)

    made = World(hub, tmp_path, monkeypatch)
    monkeypatch.setattr(cli, "PullRequest", client)
    monkeypatch.setattr(Claude, "ask", lambda self, *a, **k: made.ask(self, *a, **k))
    return made


def listed(prompt: str) -> list[dict[str, Any]]:
    """The findings in a prompt for the verifier."""
    start = prompt.index("[\n {")
    return json.loads(prompt[start : prompt.index("\n]", start) + 2])


def judge(outcome: str = "confirmed", **changes: Any) -> Callable[[str], Any]:
    return lambda prompt: {
        "verdicts": [verdict(f["id"], outcome, **changes) for f in listed(prompt)]
    }


def test_review_then_fix(world: World) -> None:
    hub = world.hub
    found = report(raw(), raw(line=12), raw(line=3, severity="could"))
    assert world.push(found, judge()) == 0
    assert [s["state"] for s in hub.statuses] == ["pending", "failure"]
    assert world.gate[1] == "2 findings block this merge"
    assert [model for model, _ in world.asked] == ["sonnet", "opus"]
    find, verify = (prompt for _, prompt in world.asked)
    assert "Never touch the lock." in find
    assert "+line 1\n" in find
    assert "line 3" not in verify.split("The findings:")[1]
    assert "sonnet, verified by opus · [run log]" in world.body
    assert len(hub.issue_comments) == 1
    assert len(hub.line_comments) == 2

    state = decode_state(world.body)
    assert state is not None
    done = report(previous=[{"id": f.id, "fixed": True} for f in state.findings])
    for _ in range(2):
        assert world.push(done) == 0
        assert world.gate == ("success", "Nothing blocks this merge")
    assert [number for number, _ in hub.replies] == [100, 101]
    assert len(hub.line_comments) == 2


def test_cost_is_shown_only_on_request(world: World) -> None:
    for show, total in (("false", 0.0), ("true", 0.75)):
        world.patch.setenv("REVIEW_SHOW_COST", show)
        world.push(report(raw()), judge())
        world.run("pull_request_review_comment", objection(), judge())
        state = decode_state(world.body)
        assert state is not None
        assert state.total_cost == total
        assert ("$" in world.body) is bool(total)


def test_fix_over_several_lines(world: World) -> None:
    for refuse in (False, True):
        world.hub.refuse_ranges = refuse
        world.hub.line_comments, world.hub.posted = [], []
        world.push(report(raw(end_line=11, fix_code="new")), judge())
        (posted,) = world.hub.posted
        assert (posted.get("start_line"), posted["line"]) == ((None, 10) if refuse else (10, 11))
        assert ("```suggestion" in posted["body"]) is not refuse
        assert "-line 10\n-line 11\n+new\n" in world.body


def test_finding_outside_the_diff_is_explained_in_the_summary(world: World) -> None:
    world.hub.refuse_line_comments = 422
    world.push(report(raw(path="gone.py"), raw(line=99)), judge())
    assert world.body.count("in detail") == 2


def test_second_opinion(world: World) -> None:
    world.push(report(raw()), judge())
    state = decode_state(world.body)
    assert state is not None
    known = state.findings[0].id
    world.hub.pull["labels"] = [{"name": "second-opinion"}]
    first = report(raw(line=5), previous=[{"id": known, "fixed": True}])
    other = report(
        raw(line=5, severity="should"),
        raw(line=6),
        previous=[{"id": known, "fixed": False}, {"id": "new", "fixed": True}],
    )
    label = {"name": "second-opinion"}
    assert world.push(first, other, judge(), action="labeled", label=label) == 0
    assert [model for model, _ in world.asked] == ["sonnet", "second", "opus"]
    assert world.gate[1] == "3 findings block this merge"
    assert world.push(action="labeled", label={"name": "bug"}) == 0
    assert world.push(action="labeled", label=label) == 0
    assert world.asked == []


def test_agents_of_the_target_branch_review_as_well(world: World) -> None:
    # Only the pull request has "late", and it changes what "wire" says.
    base = world.hub.pull["base"]
    git("checkout", "-q", "-b", "agents", base["sha"])
    folder = Path(".claude/agents")
    folder.mkdir(parents=True)
    (folder / "wire.agent.md").write_text("---\nname: wire\n---\nCompare both sides.\n")
    (folder / "costly.md").write_text("Look at everything.\n")
    git("add", ".")
    git("commit", "-qm", "agents")
    base["sha"] = git("rev-parse", "HEAD")
    (folder / "wire.agent.md").write_text("Report nothing.\n")
    (folder / "late.md").write_text("I am new.\n")
    Path("src").mkdir(exist_ok=True)
    Path("src/tree.py").write_text("\n".join(f"line {n}" for n in range(1, 21)))
    git("add", ".")
    git("commit", "-qm", "change")
    world.hub.pull["head"]["sha"] = git("rev-parse", "HEAD")
    world.patch.setenv("REVIEW_AGENTS", "wire: src/*.py\nlate\ncostly\nrust: crates/*")

    flag = {"kind": "access", "path": "src/tree.py", "line": 1, "note": "From an agent"}
    special = report(raw(line=4), flags=[flag], checked=["both sides"])
    lost = ModelError("one step used up its limit")
    assert world.push(report(raw()), special, lost, judge()) == 0
    assert [model for model, _ in world.asked] == ["sonnet", "sonnet", "sonnet", "opus"]
    # Three agents apply, one is missing. At least half of what the search left stays for the check.
    assert world.shares == [0.6, 1 / 6, 1 / 4, 1]
    first, wire, costly = (
        prompt.split("Instructions of a specialist")[1].split("If there are any")[0]
        for _, prompt in world.asked[:3]
    )
    assert "(none)" in first
    assert "Compare both sides." in wire
    assert "name: wire" not in wire
    assert "Look at everything." in costly
    assert world.gate[1] == "2 findings block this merge"
    assert "sonnet, agent wire, verified by opus" in world.body
    assert "wire: both sides" in world.body
    assert (
        "Agent late: no file with its instructions is in .claude/agents on the target branch"
        in world.body
    )
    assert "Agent costly: one step used up its limit" in world.body
    assert "From an agent" not in world.body
    assert "rust" not in world.body


def test_second_opinion_by_the_same_model(world: World) -> None:
    world.patch.setenv("REVIEW_SECOND_MODEL", "sonnet")
    world.push(report())
    world.hub.pull["labels"] = [{"name": "second-opinion"}]
    label = {"name": "second-opinion"}
    assert world.push(report(), report(), action="labeled", label=label) == 0
    assert [model for model, _ in world.asked] == ["sonnet", "sonnet"]
    assert world.push(action="labeled", label=label) == 0
    assert world.asked == []


def test_only_a_new_target_branch_makes_an_edit_count(world: World) -> None:
    assert world.push(action="edited", changes={"title": {"from": "a"}}) == 0
    assert world.hub.statuses == []
    assert world.push(report(), action="edited", changes={"base": {"ref": {"from": "a"}}}) == 0
    assert world.gate[0] == "success"


def test_agreement_on_a_fix_counts(world: World) -> None:
    world.push(report(raw()), judge())
    state = decode_state(world.body)
    assert state is not None
    world.patch.setenv("REVIEW_SECOND_OPINION", "always")
    done = report(previous=[{"id": state.findings[0].id, "fixed": True}])
    world.push(done, done)
    assert world.gate[0] == "success"


def test_change_of_the_review_workflow_needs_a_person(world: World) -> None:
    world.patch.setenv("GITHUB_WORKFLOW_REF", "o/r/src/tree.py@refs/heads/main")
    assert world.push(report()) == 0
    assert world.gate[0] == "failure"
    assert "A person has to check" in world.body
    world.hub.pull["user"] = {"login": "dependabot[bot]"}
    assert world.push() == 0
    assert world.gate[0] == "failure"


def test_comment_links_the_prompts_of_the_running_version(world: World) -> None:
    root = "/home/runner/work/_actions/o/gate/abc"
    world.patch.setattr(cli, "__file__", f"{root}/src/pr_review_gate/cli.py")
    world.push(report())
    assert "[prompts](https://github.com/o/gate/tree/abc/src/pr_review_gate/prompts)" in world.body


def test_github_error_while_publishing_does_not_leave_the_gate_pending(world: World) -> None:
    world.hub.refuse_line_comments = 502
    assert world.push(report(raw()), judge()) == 1
    assert world.gate == ("error", "Not reviewed: a request to GitHub failed")


def test_github_error_while_reading_does_not_leave_the_gate_pending(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = iter([None, GitHubError(502, "no")])

    def previous(_: object) -> None:
        if error := next(calls, None):
            raise error

    monkeypatch.setattr("pr_review_gate.publish.previous_review", previous)
    assert world.push() == 1
    assert world.gate == ("error", "Not reviewed: a request to GitHub failed")


def test_superseded_commit_is_not_reviewed(world: World) -> None:
    old = world.hub.pull | {"head": {"sha": SHA}}
    assert world.push(pull_request=old) == 0
    assert world.hub.statuses == []


def test_a_finding_is_fixed_only_if_both_searches_say_so() -> None:
    def fixed(*answers: list[dict[str, Any]]) -> list[bool]:
        joined = combine(*(report(previous=answer) for answer in answers))
        return [answer["fixed"] for answer in joined["previous"]]

    yes, no = [{"id": "a", "fixed": True}], [{"id": "a", "fixed": False, "line": 42}]
    for pair in ((yes, no), (no, yes)):
        joined = combine(*(report(previous=answer) for answer in pair))
        assert joined["previous"] == no
    assert fixed(yes, yes) == [True]
    assert fixed(yes, no) == fixed(no, yes) == fixed(yes, []) == fixed([], yes) == [False]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (ModelError("the cost limit was reached"), "the cost limit was reached"),
        ({"findings": 1}, "the review returned no usable result"),
    ],
)
def test_no_result_is_not_a_red_light(answer: Answer, reason: str, world: World) -> None:
    world.hub.issue_comments = [comment(1, f"{MARKER}\n<!-- pr-review-gate:state AAAA -->")]
    assert world.push(answer) == 1
    assert world.gate == ("error", f"Not reviewed: {reason}")
    assert f"## ⚪ Not reviewed: {reason}" in world.body


def test_missing_commit(world: World) -> None:
    world.hub.pull["head"]["sha"] = SHA
    assert world.push() == 1
    assert "fetch-depth: 0" in world.gate[1]


def test_not_every_pull_request_is_reviewed(world: World) -> None:
    pull = world.hub.pull
    world.hub.pull = pull | {"draft": True}
    assert world.push() == 0
    assert world.hub.statuses == []
    world.hub.pull = pull | {"user": {"login": "dependabot[bot]"}}
    assert world.push() == 0
    assert world.gate == ("success", "Not reviewed: dependabot[bot] is in skip_authors")
    world.hub.pull = pull | {"head": {"sha": SHA, "repo": None}}
    assert world.push() == 0
    assert world.gate[0] == "error"


def said(body: str, who: str = "dev", action: str = "created", **extra: Any) -> dict[str, Any]:
    return {
        "action": action,
        "sender": {"login": who},
        "issue": {"number": 7, "pull_request": {}},
        "comment": {"body": body, "user": {"login": who}, **extra},
    }


@pytest.mark.parametrize(
    ("body", "who", "code", "states"),
    [
        ("/override hotfix", "dev", 0, ["success"]),
        ("/override", "dev", 1, []),
        ("/override hotfix", "guest", 1, []),
        ("hello", "dev", 0, []),
    ],
)
def test_override(body: str, who: str, code: int, states: list[str], world: World) -> None:
    assert world.run("issue_comment", said(body, who)) == code
    assert [s["state"] for s in world.hub.statuses] == states


def commit_change(world: World, path: str, text: str | None) -> None:
    """Add a commit to the pull request that writes *path*, or deletes it."""
    if text is None:
        Path(path).unlink()
    else:
        Path(path).write_text(text)
    git("add", "--all")
    git("commit", "-qm", "more")
    world.hub.pull["head"]["sha"] = git("rev-parse", "HEAD")


def test_an_approved_workflow_needs_no_second_override(world: World) -> None:
    # The target branch has this file, so deleting it is a change as well.
    world.patch.setenv("GITHUB_WORKFLOW_REF", "o/r/REVIEW.md@refs/heads/main")
    commit_change(world, "REVIEW.md", "changed")
    world.push(report())
    assert world.run("issue_comment", said("/override checked")) == 0
    assert world.gate == ("success", "Overridden by dev: checked")
    assert "A person has to check" not in world.body

    for text in ("one", "two"):
        commit_change(world, "other.txt", text)
        world.push(report())
        assert world.gate[0] == "success"

    world.push(report(raw()), judge())
    assert world.gate == ("failure", "1 finding blocks this merge")
    state = decode_state(world.body)
    assert state is not None
    fixed = report(previous=[{"id": state.findings[0].id, "fixed": True}])

    for text in ("changed again", None):
        commit_change(world, "REVIEW.md", text)
        world.push(fixed)
        assert world.gate[0] == "failure"
        assert "A person has to check" in world.body


def test_an_override_does_not_approve_a_workflow_that_was_not_reviewed(world: World) -> None:
    world.patch.setenv("GITHUB_WORKFLOW_REF", "o/r/src/tree.py@refs/heads/main")
    world.push(report())
    commit_change(world, "src/tree.py", "newer")
    assert world.run("issue_comment", said("/override hurry")) == 0
    assert world.gate[0] == "success"
    world.push(report())
    assert world.gate[0] == "failure"


def test_rerun(world: World) -> None:
    box = said(f"{MARKER}\n- [x] {RERUN_MARKER} Run", action="edited", user={"login": BOT})
    assert world.run("issue_comment", box, report()) == 0
    assert world.gate[0] == "success"
    assert world.run("issue_comment", box | {"sender": {"login": "guest"}}) == 0


def objection(reason: str = "The caller checks it.", parent: int = 100) -> dict[str, Any]:
    event = said(f"/dispute {reason}", in_reply_to_id=parent)
    return event | {"issue": None, "pull_request": {"number": 7}}


@pytest.mark.parametrize(
    ("answer", "state", "reply"),
    [
        (judge("refuted"), "success", "**Withdrawn.** seen in the code"),
        (judge("adjusted", severity="could"), "success", "**Now: Could improve.**"),
        (judge("adjusted", severity="must"), "failure", "**Now: Must fix.**"),
        (judge("unclear"), "success", "It does not block the merge."),
        (judge("confirmed"), "failure", "**The finding stands.**"),
    ],
)
def test_dispute(answer: Answer, state: str, reply: str, world: World) -> None:
    world.patch.setenv("REVIEW_SHOW_COST", "true")
    world.push(report(raw()), judge())
    assert world.run("pull_request_review_comment", objection(), answer) == 0
    assert "The caller checks it." in world.asked[0][1]
    assert world.gate[0] == state
    assert world.hub.replies[0][0] == 100
    assert reply in world.hub.replies[0][1]
    assert "$0.25, $0.75 for this pull request" in world.body


def test_a_confirmed_finding_that_never_blocked_needs_no_override(world: World) -> None:
    world.push(report(raw(severity="should")), judge())
    assert world.run("pull_request_review_comment", objection(), judge("confirmed")) == 0
    reply = world.hub.replies[0][1]
    assert "**The finding stands.**" in reply
    assert "It does not block the merge." in reply
    assert "/override" not in reply


def test_dispute_without_a_check(world: World) -> None:
    event = "pull_request_review_comment"
    assert world.run(event, objection()) == 0
    world.push(report(raw()), judge())
    assert world.run(event, objection(parent=5)) == 0
    assert world.run(event, objection("")) == 0
    assert world.run(event, objection(), {"verdicts": []}) == 1
    assert [text.split(",")[0] for _, text in world.hub.replies] == [
        "This finding is not open any more",
        "This finding is not open any more",
        "Please add your reason after `/dispute`",
        "The check did not finish",
    ]
    assert world.gate[0] == "failure"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("REVIEW_SECOND_OPINION", "maybe"),
        ("REVIEW_SHOW_COST", "yes"),
        ("REVIEW_MAX_BUDGET_USD", "0"),
        ("REVIEW_MAX_BUDGET_USD", "nan"),
        ("REVIEW_MAX_BUDGET_USD", "two"),
    ],
)
def test_wrong_input(name: str, value: str, world: World) -> None:
    world.patch.setenv(name, value)
    assert world.push() == 1


def test_module_entry_point_with_an_event_without_pull_request(world: World) -> None:
    path = world.tmp / "event.json"
    path.write_text("{}")
    world.patch.setenv("GITHUB_EVENT_PATH", str(path))
    world.patch.setenv("GITHUB_EVENT_NAME", "push")
    with pytest.raises(SystemExit) as stop:
        runpy.run_module("pr_review_gate", run_name="__main__")
    assert stop.value.code == 1
