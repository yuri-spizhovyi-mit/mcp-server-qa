"""An oracle for the schema rules of `mcpqa diff`. Not a test module (rtm and pytest skip it).

`witness(src, other)` looks for a value that `src` accepts and `other` refuses. If the rules say
a change narrows a schema, such a value must exist from old to new; if they say it only widens,
none may exist. Values come from three places: Hypothesis generating from `src`, M4a's
boundary values of both schemas, and M4a's mutations aimed at `other`'s constraints. Random
generation alone misses needles: it never adds the key `site` with a number to an open schema,
which is exactly the value that shows "adding an optional property to an open schema narrows it".
"""

from __future__ import annotations

from typing import Any

from hypothesis import given, settings
from hypothesis.errors import Unsatisfiable
from hypothesis_jsonschema import from_schema
from jsonschema import Draft202012Validator

from mcpqa.contracts.inputs import QUIET, boundaries, mutations, valid_base


def witness(src: dict[str, Any], other: dict[str, Any], examples: int = 200) -> Any:
    """A value `src` accepts and `other` refuses, or None if none was found."""
    accepts, refuses = Draft202012Validator(src).is_valid, (lambda v: not Draft202012Validator(other).is_valid(v))
    found: list[Any] = []

    @settings(QUIET, max_examples=examples)
    @given(from_schema(src))
    def search(value: Any) -> None:
        if not found and refuses(value):
            found.append(value)

    try:
        search()
    except Unsatisfiable:
        pass
    if found:
        return found[0]
    base = valid_base(src, [])
    for _, value in mutations(other, base) + boundaries(src, base) + boundaries(other, base):
        if accepts(value) and refuses(value):
            return value
    return None
