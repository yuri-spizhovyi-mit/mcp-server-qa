"""CONT-02, CONT-03: the inputs mcpqa's contract checks send are what they claim to be.

A harness that sends a "valid" input the schema forbids, or an "invalid" one it allows, would
blame the server for the harness's own mistake (the M4a spike's hand-written mutation table did
exactly that). These tests hold the generators to the schema, with jsonschema as the referee.
"""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given, settings

from mcpqa.contracts.inputs import QUIET, arguments, boundaries, is_valid, mutations, schema_problem, valid_base

READINGS = {"type": "object", "additionalProperties": False, "required": ["meter_id"], "properties": {
    "meter_id": {"type": "string", "pattern": "^MTR-[0-9]{4}$"},
    "limit": {"type": "integer", "minimum": 1, "maximum": 168, "default": 24},
    "status": {"anyOf": [{"enum": ["open", "acknowledged"], "type": "string"}, {"type": "null"}]},
    "note": {"type": "string", "maxLength": 5},
}}


@pytest.mark.req("CONT-03")
def test_every_mutation_breaks_the_schema_and_the_usual_ones_are_there() -> None:
    cases = mutations(READINGS, {"meter_id": "MTR-0001"})
    assert all(not is_valid(args, READINGS) for _, args in cases)
    labels = {label for label, _ in cases}
    for expected in ("arguments that are not an object", "an unexpected property", "without required meter_id",
                     'limit = "7"', "limit = true", "limit = 1.5", "limit below its minimum",
                     "limit above its maximum", "note longer than its maxLength"):
        assert expected in labels, expected


@pytest.mark.req("CONT-03")
def test_a_value_the_schema_allows_is_not_called_a_mutation() -> None:
    """`limit = 7` is a valid integer; the spike's table called it a wrong type."""
    assert "limit = 7" not in {label for label, _ in mutations(READINGS, {"meter_id": "MTR-0001"})}


@pytest.mark.req("CONT-02")
def test_boundaries_are_valid_and_reach_every_edge() -> None:
    cases = boundaries(READINGS, {"meter_id": "MTR-0001"})
    assert all(is_valid(args, READINGS) for _, args in cases)
    values = {(k, repr(v)) for _, args in cases for k, v in args.items() if k != "meter_id"}
    assert {("limit", "1"), ("limit", "168"), ("status", "'open'"), ("status", "'acknowledged'"),
            ("note", "''"), ("note", "'aaaaa'")} <= values


@pytest.mark.req("CONT-02")
def test_harvested_ids_are_used_where_they_fit() -> None:
    """Random MTR-NNNN almost never names a real meter; a harvested one does. Simple IDs like
    MTR-0001 Hypothesis finds by itself, so the real ID here is not a small number."""
    harvested = ["MTR-0731", "not an id", "SITE-03"]
    assert valid_base(READINGS, harvested) == {"meter_id": "MTR-0731"}
    drawn: list[dict[str, Any]] = []

    @settings(QUIET, max_examples=100)
    @given(arguments(READINGS, harvested))
    def collect(args: dict[str, Any]) -> None:
        assert is_valid(args, READINGS)
        drawn.append(args)

    collect()
    real = sum(args["meter_id"] == "MTR-0731" for args in drawn)
    assert real >= 20, f"only {real} of {len(drawn)} inputs used the harvested meter"
    assert all(args.get("note") in (None, "SITE-03") or len(args["note"]) <= 5 for args in drawn)


@pytest.mark.req("CONT-01")
@pytest.mark.parametrize(("schema", "must_be_object", "problem"), [
    ({"type": "object"}, True, None),
    ({"type": "objekt"}, False, "is not valid JSON Schema"),
    ({"type": "string"}, True, 'has type \'string\', not "object"'),
    ([], False, "is not a JSON object"),
    ({"type": "object", "properties": {"n": {"minimum": "one"}}}, True, "is not valid JSON Schema"),
])
def test_schema_problems_are_named(schema: Any, must_be_object: bool, problem: str | None) -> None:
    found = schema_problem(schema, must_be_object=must_be_object)
    assert (found is None) if problem is None else (problem in (found or "")), found
