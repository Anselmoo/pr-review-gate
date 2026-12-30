"""The prompts, and the one way to fill them in."""

from __future__ import annotations

import re
import secrets
from importlib.resources import files


def load(name: str) -> str:
    """Return a file of this package, for example ``prompts/find.md``."""
    return files("pr_review_gate").joinpath(name).read_text(encoding="utf-8")


def fill(name: str, **values: str) -> str:
    """Fill in ``prompts/<name>.md``.

    Every value is data that someone else may have written. Each is fenced with a tag
    that cannot be guessed, and is never searched for further placeholders.
    """
    tag = f"data-{secrets.token_hex(8)}"

    def value(match: re.Match[str]) -> str:
        return f"<{tag}>\n{values[match[1]] or '(none)'}\n</{tag}>"

    text = load(f"prompts/{name}.md").replace("{{tag}}", tag)
    return re.sub(r"\{\{(\w+)\}\}", value, text)
