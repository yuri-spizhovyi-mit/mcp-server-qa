"""Inputs for the contract checks, all derived from a tool's own `inputSchema`.

- `schema_problem`: why a published schema can't be used (CONT-D5), or None.
- `harvest`: strings the server itself returns, so generated IDs can be real ones (CONT-D3).
- `valid_base`: one schema-valid input, built from harvested values where they fit.
- `boundaries`: the base with each property at an edge its schema names (CONT-D4).
- `arguments`: a Hypothesis strategy of schema-valid inputs, half of whose strings are harvested.
- `mutations`: the base broken one way at a time, each confirmed invalid by `jsonschema`.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import jsonschema
from hypothesis import HealthCheck, find, settings
from hypothesis import strategies as st
from hypothesis_jsonschema import from_schema
from jsonschema.validators import validator_for

from mcpqa.protocol import Session

MAX_HARVEST = 1000
QUIET = settings(database=None, derandomize=True, deadline=None, suppress_health_check=list(HealthCheck))
ONE_OF_EACH_TYPE = ("mcpqa", "7", 7, 1.5, True, None, [], {})  # "7": lax validators coerce it (F-02)


def validator(schema: dict[str, Any]) -> jsonschema.protocols.Validator:
    """JSON Schema 2020-12 unless the schema names another dialect (MCP's default)."""
    return validator_for(schema, default=jsonschema.Draft202012Validator)(schema)


def is_valid(instance: Any, schema: Any) -> bool:
    return isinstance(schema, dict) and validator(schema).is_valid(instance)


def schema_problem(schema: Any, *, must_be_object: bool) -> str | None:
    if not isinstance(schema, dict):
        return "is not a JSON object"
    if must_be_object and schema.get("type") != "object":
        return f'has type {schema.get("type")!r}, not "object"'
    try:
        validator_for(schema, default=jsonschema.Draft202012Validator).check_schema(schema)
    except jsonschema.SchemaError as error:
        return f"is not valid JSON Schema: {error.message}"
    return None


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def harvest(session: Session, tools: list[dict[str, Any]]) -> list[str]:
    """Strings in the structured results of the read-only tools that need no arguments, each called once."""
    seen: dict[str, None] = {}
    for tool in tools:
        schema = tool.get("inputSchema") or {}
        if ((tool.get("annotations") or {}).get("readOnlyHint") is not True or schema.get("required")
                or not is_valid({}, schema)):
            continue
        try:
            reply = session.request("tools/call", {"name": tool["name"], "arguments": {}})
        except TimeoutError:  # best effort: a slow tool gives no values, and the check goes on
            continue
        result = (reply.message or {}).get("result")
        if isinstance(result, dict) and not result.get("isError"):
            for text in _strings(result.get("structuredContent")):
                seen.setdefault(text, None)
                if len(seen) >= MAX_HARVEST:
                    return list(seen)
    return list(seen)


def _fitting(schema: dict[str, Any], harvested: list[str]) -> dict[str, list[str]]:
    """For each property, the harvested strings its schema accepts."""
    fits = {}
    for name, prop in (schema.get("properties") or {}).items():
        values = [v for v in harvested if is_valid(v, prop)]
        if values:
            fits[name] = values
    return fits


def valid_base(schema: dict[str, Any], harvested: list[str]) -> dict[str, Any]:
    """The required properties only, harvested values first; else the smallest input Hypothesis finds."""
    fits, properties = _fitting(schema, harvested), schema.get("properties") or {}
    base = {}
    for name in schema.get("required") or []:
        if name in fits:
            base[name] = fits[name][0]
        elif isinstance(properties.get(name), dict):
            base[name] = find(from_schema(properties[name]), lambda _: True, settings=QUIET)
    if is_valid(base, schema):
        return base
    return find(from_schema(schema), lambda _: True, settings=QUIET)


def _edges(prop: dict[str, Any]) -> list[Any]:
    edges: list[Any] = list(prop.get("enum") or [])
    for key in ("minimum", "maximum"):
        if isinstance(prop.get(key), int | float) and not isinstance(prop.get(key), bool):
            edges.append(prop[key])
    if prop.get("type") == "string":  # the shortest string it allows: "" unless minLength says more
        shortest = prop.get("minLength", 0)
        if isinstance(shortest, int) and not isinstance(shortest, bool) and shortest <= 10_000:
            edges.append("a" * shortest)
    longest = prop.get("maxLength")
    if isinstance(longest, int) and not isinstance(longest, bool) and longest <= 10_000:
        edges.append("a" * longest)
    for branch in prop.get("anyOf") or prop.get("oneOf") or []:
        if isinstance(branch, dict):
            edges += _edges(branch)
    return edges


def boundaries(schema: dict[str, Any], base: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """(label, input): the base with one property at one edge; only inputs the schema accepts."""
    cases = []
    for name, prop in (schema.get("properties") or {}).items():
        if isinstance(prop, dict):
            for edge in _edges(prop):
                args = {**base, name: edge}
                if is_valid(args, schema) and args != base:
                    cases.append((f"{name} at {json.dumps(edge)[:40]}", args))
    return cases


def arguments(schema: dict[str, Any], harvested: list[str]) -> st.SearchStrategy[dict[str, Any]]:
    """Schema-valid inputs; each string property takes a harvested value half the time."""
    fits = _fitting(schema, harvested)
    generated = from_schema(schema)
    if not fits:
        return generated
    keep = object()

    def swap(args: dict[str, Any]) -> st.SearchStrategy[dict[str, Any]]:
        choices = {name: st.one_of(st.just(keep), st.sampled_from(values)) for name, values in fits.items()}
        return st.fixed_dictionaries(choices).map(
            lambda picked: {**args, **{k: v for k, v in picked.items() if v is not keep}})

    return generated.flatmap(swap).filter(lambda args: is_valid(args, schema))


def mutations(schema: dict[str, Any], base: dict[str, Any]) -> list[tuple[str, Any]]:
    """(label, arguments): the base broken one way at a time; kept only if the schema rejects it."""
    cases: list[tuple[str, Any]] = [("arguments that are not an object", []),
                                    ("an unexpected property", {**base, "mcpqa_unexpected": 1})]
    cases += [(f"without required {name}", {k: v for k, v in base.items() if k != name})
              for name in schema.get("required") or []]
    for name, prop in (schema.get("properties") or {}).items():
        if not isinstance(prop, dict):
            continue
        cases += [(f"{name} = {json.dumps(value)}", {**base, name: value}) for value in ONE_OF_EACH_TYPE]
        if isinstance(prop.get("minimum"), int | float):
            cases.append((f"{name} below its minimum", {**base, name: prop["minimum"] - 1}))
        if isinstance(prop.get("maximum"), int | float):
            cases.append((f"{name} above its maximum", {**base, name: prop["maximum"] + 1}))
        if isinstance(prop.get("maxLength"), int) and prop["maxLength"] < 10_000:
            cases.append((f"{name} longer than its maxLength", {**base, name: "a" * (prop["maxLength"] + 1)}))
        for text in ("mcpqa-not-allowed", " mcpqa", ""):
            cases.append((f"{name} = {json.dumps(text)} (outside its pattern or enum)", {**base, name: text}))
    unique, seen = [], set()
    for label, args in cases:
        key = json.dumps(args, sort_keys=True)
        if key not in seen and not is_valid(args, schema):
            seen.add(key)
            unique.append((label, args))
    return unique
