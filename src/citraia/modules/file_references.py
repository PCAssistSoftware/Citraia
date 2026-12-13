"""``{{file:name}}``: hand a saved file to a tool without the model typing it out again.

A model that has written a long report to a file and now has to email it would otherwise generate the whole report a
second time, as an argument of the email tool. That costs as much time as writing it did, fills the context window
with a second copy, and the second copy can differ from the first. Instead the model gives ``{{file:report.html}}`` as
the argument, and the text of the file is put there just before the tool runs. The stored chat keeps the short
reference.

The reference has to be the **whole** value of an argument. One buried in a longer text would reach the tool as it is
written, so when it names a real file the call is refused instead.

Which files can be read is not decided here: the caller passes a function that reads one, inside the folders the model
is allowed to reach.

Python ideas used here:

* ``re.Pattern.fullmatch`` - the whole string must match, not just a part of it.
* A function that walks a parsed JSON value and calls itself for each list and object inside it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from citraia.modules.tool import ToolError

REFERENCE = re.compile(r"\{\{\s*file\s*:\s*([^{}\r\n]+?)\s*\}\}")

# Reads the whole text of a file the model names, or raises ToolError saying why it cannot.
ReadFile = Callable[[str], str]


def _arguments(arguments: str) -> Any:
    """The parsed arguments, or ``None`` when there is nothing to look through (the tool reports bad JSON itself)."""
    if "{{" not in arguments:
        return None
    try:
        return json.loads(arguments)
    except json.JSONDecodeError:
        return None


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in _strings(item)]
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    return []


def references(arguments: str) -> list[str]:
    """The files named by arguments that are nothing but a reference, in the order they appear."""
    found = []
    for text in _strings(_arguments(arguments)):
        match = REFERENCE.fullmatch(text.strip())
        if match and match.group(1) not in found:
            found.append(match.group(1))
    return found


def expand(arguments: str, read: ReadFile) -> str:
    """``arguments`` with every whole-value reference replaced by the file's text.

    Raises ``ToolError`` when a file cannot be read, or when a reference to a real file is only part of a value.
    Unchanged arguments are returned exactly as they came.
    """
    data = _arguments(arguments)
    if data is None:
        return arguments
    replaced = False

    def walk(value: Any) -> Any:
        nonlocal replaced
        if isinstance(value, dict):
            return {key: walk(item) for key, item in value.items()}
        if isinstance(value, list):
            return [walk(item) for item in value]
        if not isinstance(value, str):
            return value
        whole = REFERENCE.fullmatch(value.strip())
        if whole:
            replaced = True
            return read(whole.group(1))
        for part in REFERENCE.finditer(value):
            try:
                read(part.group(1))
            except ToolError:
                continue  # not a file: ordinary text that happens to look like a reference
            raise ToolError(
                f"{part.group(0)} only works as the whole value of an argument, with no other text around it."
            )
        return value

    result = walk(data)
    return json.dumps(result, ensure_ascii=False) if replaced else arguments
