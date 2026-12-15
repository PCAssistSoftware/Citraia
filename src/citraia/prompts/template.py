"""Placeholders in a saved prompt: ``{{name}}`` (must be filled in) and ``{{name:default}}`` (optional).

A prompt such as ``Summarise {{text}} for {{audience:a busy manager}}`` has two variables. Before it is used, the person
fills them in (or the text typed after ``/name`` fills the first one). The same name used twice is asked for once.

Python ideas used here:

* A compiled regular expression with named groups, and ``re.sub`` given a function so each match is replaced by looking
  its value up (a single pass, so a value that itself contains ``{{...}}`` is never expanded again).
* ``dict.setdefault`` to keep the first default seen for a name.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

_PLACEHOLDER = re.compile(
    r"\{\{\s*(?P<name>[A-Za-z][A-Za-z0-9_-]*)\s*(?::(?P<default>[^{}]*))?\}\}"
)


@dataclass(frozen=True, slots=True)
class Variable:
    name: str
    default: str | None  # None: the person must give a value

    @property
    def required(self) -> bool:
        return self.default is None


def variables(body: str) -> list[Variable]:
    """The distinct variables of a prompt, in the order they first appear."""
    found: dict[str, str | None] = {}
    for match in _PLACEHOLDER.finditer(body):
        default = match.group("default")
        found.setdefault(match.group("name"), default.strip() if default is not None else None)
    return [Variable(name, default) for name, default in found.items()]


def fill(body: str, values: Mapping[str, str]) -> str:
    """The prompt with every placeholder replaced: the given value, else the default, else nothing."""
    defaults = {v.name: v.default for v in variables(body)}

    def replace(match: re.Match[str]) -> str:
        name = match.group("name")
        value = values.get(name, "")
        if value.strip():
            return value.strip()
        return defaults.get(name) or ""

    return _PLACEHOLDER.sub(replace, body)


def missing(body: str, values: Mapping[str, str]) -> list[Variable]:
    """The required variables that have no value yet."""
    return [v for v in variables(body) if v.required and not values.get(v.name, "").strip()]
