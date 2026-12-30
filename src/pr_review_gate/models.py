"""Typed findings and verdicts, parsed strictly from what the models return."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field, replace
from enum import StrEnum
from typing import Any, Self

from pr_review_gate.source import Excerpt, Source

MAX_LINES = 20
"""A longer range is shown cut, and without a suggested change."""


class ReportError(ValueError):
    """The model output, or a stored state, does not have the agreed shape."""


class Severity(StrEnum):
    """How much a finding matters; only ``MUST`` blocks a merge."""

    MUST = "must"
    SHOULD = "should"
    COULD = "could"

    @property
    def icon(self) -> str:
        """The traffic light shown beside a finding."""
        return {"must": "🔴", "should": "🟠", "could": "🟡"}[self.value]

    @property
    def label(self) -> str:
        """The words that go with the icon, so color is never the only signal."""
        return {"must": "Must fix", "should": "Should fix", "could": "Could improve"}[self.value]

    @property
    def rank(self) -> int:
        """Sort key, most severe first."""
        return list(Severity).index(self)


class Proof(StrEnum):
    """What backs a finding."""

    REPRODUCED = "reproduced"
    CODE_PATH = "code_path"
    NONE = "none"

    @property
    def label(self) -> str:
        """The words shown in the findings table."""
        return {"reproduced": "reproduced", "code_path": "code path", "none": "unproven"}[
            self.value
        ]


class Status(StrEnum):
    """Where a finding stands in the life of the pull request."""

    OPEN = "open"
    FIXED = "fixed"
    WITHDRAWN = "withdrawn"


class Outcome(StrEnum):
    """What the verifier concluded about a finding."""

    CONFIRMED = "confirmed"
    ADJUSTED = "adjusted"
    REFUTED = "refuted"
    UNCLEAR = "unclear"


class FlagKind(StrEnum):
    """Why a person should look at a place. A flag is not a defect and never blocks."""

    GUARD = "guard-removed"
    ACCESS = "access"
    IRREVERSIBLE = "irreversible"
    HIDDEN = "hidden-change"
    AUTOMATION = "automation"
    PACKAGES = "packages"

    @property
    def label(self) -> str:
        """The words shown for this kind."""
        return {
            "guard-removed": "A check is removed or weaker",
            "access": "Sign-in, permissions or keys change",
            "irreversible": "Cannot be undone",
            "hidden-change": "Not in the description",
            "automation": "Changes what CI runs",
            "packages": "New dependencies",
        }[self.value]


def _text(raw: dict[str, Any], key: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ReportError(f"{key!r} must be a non-empty string")
    return value.strip()


def _optional_text(raw: dict[str, Any], key: str) -> str:
    value = raw.get(key, "")
    if not isinstance(value, str):
        raise ReportError(f"{key!r} must be a string")
    return value.strip()


def _line(raw: dict[str, Any], key: str = "line") -> int:
    value = raw.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ReportError(f"{key!r} must be a positive integer")
    return value


def _choice[E: StrEnum](enum: type[E], raw: dict[str, Any], key: str) -> E:
    try:
        return enum(raw.get(key))
    except ValueError as exc:
        raise ReportError(f"{key!r} must be one of {[e.value for e in enum]}") from exc


def objects(raw: Any, key: str) -> list[dict[str, Any]]:
    """Return the list of objects stored under *key*, or raise ``ReportError``."""
    value = raw.get(key) if isinstance(raw, dict) else None
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ReportError(f"{key!r} must be a list of objects")
    return value


def fingerprint(path: str, check: str, code: str) -> str:
    """Identify a finding by its file, check and code, not by its line number.

    The wording of a finding differs between runs and its line moves with every
    edit above it. The code on the line only changes when someone touches it.
    """
    normalized = " ".join(code.split())
    return hashlib.sha256(f"{path}\0{check}\0{normalized}".encode()).hexdigest()[:12]


@dataclass(frozen=True, slots=True)
class Finding:
    """One problem, with the trigger, effect, proof and fix a reader needs."""

    id: str
    path: str
    line: int
    check: str
    severity: Severity
    title: str
    trigger: str
    effect: str
    proof: Proof
    evidence: str
    fix: str
    status: Status = Status.OPEN
    commit: str = ""
    note: str = ""
    comment_url: str = ""
    end_line: int = 0
    excerpt: Excerpt = Excerpt()
    fix_code: str = ""
    """Replaces the lines ``line`` to ``end_line``; empty if there is no exact change."""

    @classmethod
    def from_model(cls, raw: dict[str, Any], source: Source) -> Self:
        """Build a new finding from model output, with its code read from *source*."""
        path, line, check = _text(raw, "path"), _line(raw), _text(raw, "check")
        wanted = max(line, _line(raw, "end_line")) if "end_line" in raw else line
        end_line = min(wanted, line + MAX_LINES - 1)
        excerpt = source.excerpt(path, line, end_line)
        fix_code = raw.get("fix_code", "")
        if not isinstance(fix_code, str):
            raise ReportError("'fix_code' must be a string")
        fix_code = fix_code.rstrip("\r\n")
        exact = wanted == end_line and len(excerpt.code) == end_line - line + 1
        if not exact or not fix_code.strip() or fix_code == "\n".join(excerpt.code):
            fix_code = ""
        return cls(
            id=fingerprint(path, check, source.anchor(path, line)),
            path=path,
            line=line,
            check=check,
            severity=_choice(Severity, raw, "severity"),
            title=_text(raw, "title"),
            trigger=_optional_text(raw, "trigger"),
            effect=_text(raw, "effect"),
            proof=_choice(Proof, raw, "proof"),
            evidence=_optional_text(raw, "evidence"),
            fix=_text(raw, "fix"),
            end_line=end_line,
            excerpt=excerpt,
            fix_code=fix_code,
        )

    @classmethod
    def from_state(cls, raw: dict[str, Any]) -> Self:
        """Restore a finding stored in the summary comment."""
        excerpt, fix_code = raw.get("excerpt"), raw.get("fix_code")
        if not isinstance(excerpt, dict) or not isinstance(fix_code, str):
            raise ReportError("the stored code is damaged")
        return cls(
            id=_text(raw, "id"),
            path=_text(raw, "path"),
            line=_line(raw),
            check=_text(raw, "check"),
            severity=_choice(Severity, raw, "severity"),
            title=_text(raw, "title"),
            trigger=_optional_text(raw, "trigger"),
            effect=_text(raw, "effect"),
            proof=_choice(Proof, raw, "proof"),
            evidence=_optional_text(raw, "evidence"),
            fix=_text(raw, "fix"),
            status=_choice(Status, raw, "status"),
            commit=_optional_text(raw, "commit"),
            note=_optional_text(raw, "note"),
            comment_url=_optional_text(raw, "comment_url"),
            end_line=_line(raw, "end_line"),
            excerpt=Excerpt(*(strings(excerpt, key) for key in ("before", "code", "after"))),
            fix_code=fix_code,
        )

    def without_code(self) -> Self:
        """Return a copy without its code, for when nobody needs to change it any more."""
        return replace(self, excerpt=Excerpt(), fix_code="")

    def moved_to(self, line: int, source: Source) -> Self:
        """Return a copy at *line*. A suggested change survives only on unchanged code."""
        end_line = line + self.end_line - self.line
        excerpt = source.excerpt(self.path, line, end_line)
        fix_code = self.fix_code if excerpt.code == self.excerpt.code else ""
        return replace(self, line=line, end_line=end_line, excerpt=excerpt, fix_code=fix_code)

    @property
    def blocks(self) -> bool:
        """Whether this finding keeps the gate red."""
        return self.status is Status.OPEN and self.severity is Severity.MUST


@dataclass(frozen=True, slots=True)
class Flag:
    """A place that a person should look at before the merge."""

    kind: FlagKind
    path: str
    line: int
    """0 if the flag is about the whole file."""
    note: str

    @classmethod
    def from_model(cls, raw: dict[str, Any]) -> Self:
        """Parse one flag from model output or from the summary comment."""
        line = _line(raw) if raw.get("line") else 0
        return cls(_choice(FlagKind, raw, "kind"), _text(raw, "path"), line, _text(raw, "note"))


@dataclass(frozen=True, slots=True)
class Verdict:
    """The verifier's answer for one finding."""

    id: str
    outcome: Outcome
    severity: Severity | None
    reason: str
    fix_ok: bool = True
    """False if the exact change does not solve the problem."""

    @classmethod
    def from_model(cls, raw: dict[str, Any]) -> Self:
        """Parse one verdict; ``adjusted`` must name the new severity."""
        outcome = _choice(Outcome, raw, "outcome")
        severity = _choice(Severity, raw, "severity") if outcome is Outcome.ADJUSTED else None
        fix_ok = raw.get("fix_ok") is not False
        return cls(_text(raw, "id"), outcome, severity, _text(raw, "reason"), fix_ok)


@dataclass(frozen=True, slots=True)
class Recheck:
    """What a later review says about a finding that was still open."""

    id: str
    fixed: bool
    line: int | None

    @classmethod
    def from_model(cls, raw: dict[str, Any]) -> Self:
        """Parse one recheck; an open finding may have moved to another line."""
        fixed = raw.get("fixed")
        if not isinstance(fixed, bool):
            raise ReportError("'fixed' must be true or false")
        line = None if fixed or raw.get("line") is None else _line(raw)
        return cls(_text(raw, "id"), fixed, line)


@dataclass(frozen=True, slots=True)
class Review:
    """Everything the summary comment shows and the next run needs to know."""

    commit: str
    summary: str = ""
    findings: tuple[Finding, ...] = ()
    checked: tuple[str, ...] = ()
    not_checked: tuple[str, ...] = ()
    models: tuple[str, ...] = ()
    cost: float = 0.0
    total_cost: float = 0.0
    hold: str = ""
    """Why a person has to check this pull request, whatever the findings say."""
    workflow: str = ""
    """The version of the review workflow in this commit, if the pull request changes it."""
    approved: str = ""
    """The version of it that a person has approved with an override."""
    flags: tuple[Flag, ...] = ()
    new: int = field(default=0, compare=False)

    def ordered(self) -> list[Finding]:
        """Open findings first, then by severity, file and line."""
        return sorted(
            self.findings,
            key=lambda f: (f.status is not Status.OPEN, f.severity.rank, f.path, f.line),
        )

    def with_status(self, status: Status) -> list[Finding]:
        """Findings with *status*, in display order."""
        return [f for f in self.ordered() if f.status is status]

    @property
    def blockers(self) -> list[Finding]:
        """Findings that keep the gate red."""
        return [f for f in self.ordered() if f.blocks]

    def update(self, changed: Iterable[Finding]) -> Review:
        """Return a copy in which *changed* findings replace those with the same id."""
        by_id = {f.id: f for f in changed}
        return replace(self, findings=tuple(by_id.get(f.id, f) for f in self.findings))

    def to_state(self) -> dict[str, Any]:
        """Return plain data that :meth:`from_state` restores."""
        return asdict(self)

    @classmethod
    def from_state(cls, raw: Any) -> Self:
        """Restore a review stored in the summary comment."""
        if not isinstance(raw, dict):
            raise ReportError("the stored state must be an object")
        costs = [raw.get(key, 0.0) for key in ("cost", "total_cost")]
        if not all(isinstance(c, int | float) for c in costs):
            raise ReportError("stored costs must be numbers")
        return cls(
            commit=_text(raw, "commit"),
            summary=_optional_text(raw, "summary"),
            findings=tuple(Finding.from_state(f) for f in objects(raw, "findings")),
            checked=strings(raw, "checked"),
            not_checked=strings(raw, "not_checked"),
            models=strings(raw, "models"),
            cost=float(costs[0]),
            total_cost=float(costs[1]),
            hold=_optional_text(raw, "hold"),
            workflow=_optional_text(raw, "workflow"),
            approved=_optional_text(raw, "approved"),
            flags=tuple(Flag.from_model(f) for f in objects({"flags": []} | raw, "flags")),
        )


def strings(raw: dict[str, Any], key: str) -> tuple[str, ...]:
    """Return the list of strings stored under *key*, or raise ``ReportError``."""
    value = raw.get(key, [])
    if not isinstance(value, list | tuple) or not all(isinstance(item, str) for item in value):
        raise ReportError(f"{key!r} must be a list of strings")
    return tuple(value)
