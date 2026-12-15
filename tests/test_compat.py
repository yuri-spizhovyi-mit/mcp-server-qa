"""CONT-07: the compatibility rules of `mcpqa diff`, one case per rule, and the rules checked by an oracle.

A rule table written by hand is a harness bug waiting to happen (F-22), so every schema case is
also checked by `schema_oracle.witness`: where the rules say "narrows", a value the old schema
accepts and the new one refuses must exist, and where they don't, none may be found.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from mcpqa import compat
from mcpqa.cli import main
from mcpqa.compat import BREAKING, COMPATIBLE, NARROWS, REVIEW, TEXT, UNKNOWN, WIDENS, diff, schema_changes
from schema_oracle import witness

pytestmark = pytest.mark.req("CONT-07")

BASE = {"type": "object", "additionalProperties": False, "required": ["meter_id"], "properties": {
    "meter_id": {"type": "string", "pattern": "^MTR-[0-9]{4}$"},
    "limit": {"type": "integer", "minimum": 1, "maximum": 168},
    "status": {"type": "string", "enum": ["open", "acknowledged"]}}}


def changed(edit: Any, base: dict[str, Any] = BASE) -> dict[str, Any]:
    schema = copy.deepcopy(base)
    edit(schema)
    return schema


OPEN = changed(lambda s: s.pop("additionalProperties"))
P = BASE["properties"]

# id -> (old, new, {(path, effect, rule)})
CASES = {
    "maximum lowered": (BASE, changed(lambda s: s["properties"]["limit"].update(maximum=96)),
                        {("properties/limit/maximum", NARROWS, "schema.upper-bound")}),
    "maximum raised": (BASE, changed(lambda s: s["properties"]["limit"].update(maximum=500)),
                       {("properties/limit/maximum", WIDENS, "schema.upper-bound")}),
    "minimum added": (BASE, changed(lambda s: s["properties"]["status"].update(minLength=5)),
                      {("properties/status/minLength", NARROWS, "schema.lower-bound")}),
    "minimum removed": (BASE, changed(lambda s: s["properties"]["limit"].pop("minimum")),
                        {("properties/limit/minimum", WIDENS, "schema.lower-bound")}),
    "integer to number": (BASE, changed(lambda s: s["properties"]["limit"].update(type="number")),
                          {("properties/limit/type", WIDENS, "schema.type")}),
    "number to integer": (changed(lambda s: s["properties"]["limit"].update(type="number")), BASE,
                          {("properties/limit/type", NARROWS, "schema.type")}),
    "enum value added": (BASE, changed(lambda s: s["properties"]["status"]["enum"].append("resolved")),
                         {("properties/status/enum", WIDENS, "schema.enum")}),
    "enum value removed": (BASE, changed(lambda s: s["properties"]["status"].update(enum=["open"])),
                           {("properties/status/enum", NARROWS, "schema.enum")}),
    "required added": (BASE, changed(lambda s: s["required"].append("limit")),
                       {("required", NARROWS, "schema.required")}),
    "required removed": (BASE, changed(lambda s: s.update(required=[])),
                         {("required", WIDENS, "schema.required")}),
    "optional property added, closed schema": (
        BASE, changed(lambda s: s["properties"].update(site={"type": "string"})),
        {("properties/site", WIDENS, "schema.property-added")}),
    "optional property added, open schema": (
        OPEN, changed(lambda s: s["properties"].update(site={"type": "string"}), OPEN),
        {("properties/site", NARROWS, "schema.property-added")}),
    "property removed, closed schema": (BASE, changed(lambda s: s["properties"].pop("limit")),
                                        {("properties/limit", NARROWS, "schema.property-removed")}),
    "property removed, open schema": (OPEN, changed(lambda s: s["properties"].pop("limit"), OPEN),
                                      {("properties/limit", WIDENS, "schema.property-removed")}),
    "closed to open": (BASE, OPEN, {("additionalProperties", WIDENS, "schema.boolean")}),
    "open to closed": (OPEN, BASE, {("additionalProperties", NARROWS, "schema.boolean")}),
    "pattern added": (BASE, changed(lambda s: s["properties"]["status"].update(pattern="^o")),
                      {("properties/status/pattern", NARROWS, "schema.pattern")}),
    "pattern changed": (BASE, changed(lambda s: s["properties"]["meter_id"].update(pattern="^MTR-[0-9]{4,5}$")),
                        {("properties/meter_id/pattern", UNKNOWN, "schema.pattern")}),
    "unknown keyword": (BASE, changed(lambda s: s["properties"]["meter_id"].update({"x-mcp-header": "Meter"})),
                        {("properties/meter_id/x-mcp-header", UNKNOWN, "schema.other")}),
    "default changed": (BASE, changed(lambda s: s["properties"]["limit"].update(default=48)),
                        {("properties/limit/default", UNKNOWN, "schema.default")}),
    "description changed": (BASE, changed(lambda s: s["properties"]["limit"].update(description="Rows per page")),
                            {("properties/limit/description", TEXT, "text.description")}),
    "title only": (BASE, changed(lambda s: s.update(title="Arguments")), set()),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_each_schema_rule(case: str) -> None:
    old, new, expected = CASES[case]
    assert {(path, effect, rule) for path, effect, rule, _ in schema_changes(old, new)} == expected


@pytest.mark.parametrize("case", sorted(c for c, (_, _, e) in CASES.items() if e and all(x[1] in (NARROWS, WIDENS)
                                                                                          for x in e)))
def test_the_oracle_agrees_with_each_schema_rule(case: str) -> None:
    old, new, _ = CASES[case]
    effects = {effect for _, effect, _, _ in schema_changes(old, new)}  # what the code says, not the table
    narrowing, widening = witness(old, new), witness(new, old)
    assert (narrowing is not None) == (NARROWS in effects), f"value old accepts and new refuses: {narrowing}"
    assert (widening is not None) == (WIDENS in effects), f"value new accepts and old refuses: {widening}"


def surface(**tools: dict[str, Any]) -> dict[str, Any]:
    return {"mcpqa_snapshot": 1, "server": {}, "revisions": {"2026-07-28": {
        "tools": tools, "resources": {}, "resourceTemplates": {}, "prompts": {}}}}


def rows(old: dict[str, Any], new: dict[str, Any]) -> set[tuple[str, str, str]]:
    return {(c.severity, c.path, c.rule) for c in diff(old, new)}


def test_input_and_output_schemas_are_judged_in_opposite_directions() -> None:
    lowered = changed(lambda s: s["properties"]["limit"].update(maximum=96))
    assert rows(surface(t={"inputSchema": BASE}), surface(t={"inputSchema": lowered})) == {
        (BREAKING, "inputSchema/properties/limit/maximum", "input.narrows")}
    assert rows(surface(t={"inputSchema": BASE, "outputSchema": BASE}),
                surface(t={"inputSchema": BASE, "outputSchema": lowered})) == {
        (COMPATIBLE, "outputSchema/properties/limit/maximum", "output.narrows")}
    assert rows(surface(t={"inputSchema": BASE, "outputSchema": lowered}),
                surface(t={"inputSchema": BASE, "outputSchema": BASE})) == {
        (BREAKING, "outputSchema/properties/limit/maximum", "output.widens")}


def test_a_change_inside_a_definition_is_seen_where_it_is_used() -> None:
    def page(kind: str) -> dict[str, Any]:
        return {"type": "object", "$defs": {"Reading": {"type": "object", "properties": {"kwh": {"type": kind}}}},
                "properties": {"readings": {"type": "array", "items": {"$ref": "#/$defs/Reading"}}}}
    assert rows(surface(t={"inputSchema": {}, "outputSchema": page("integer")}),
                surface(t={"inputSchema": {}, "outputSchema": page("number")})) == {
        (BREAKING, "outputSchema/properties/readings/items/properties/kwh/type", "output.widens")}


def test_a_recursive_definition_is_left_as_a_ref() -> None:
    tree = {"$defs": {"Node": {"type": "object", "properties": {"child": {"$ref": "#/$defs/Node"}}}},
            "$ref": "#/$defs/Node"}
    inlined = compat.inline_refs(tree)
    assert inlined["properties"]["child"] == {"$ref": "#/$defs/Node"}


def test_output_schema_added_and_removed() -> None:
    assert rows(surface(t={"inputSchema": BASE}), surface(t={"inputSchema": BASE, "outputSchema": BASE})) == {
        (COMPATIBLE, "outputSchema", "tool.output-schema-added")}
    assert rows(surface(t={"inputSchema": BASE, "outputSchema": BASE}), surface(t={"inputSchema": BASE})) == {
        (BREAKING, "outputSchema", "tool.output-schema-removed")}


def test_hints_moving_to_the_risky_side_need_review() -> None:
    safe = {"inputSchema": BASE, "annotations": {"readOnlyHint": True, "openWorldHint": False}}
    risky = {"inputSchema": BASE, "annotations": {"title": "Meters"}}  # defaults: not read-only, open world
    assert rows(surface(t=safe), surface(t=risky)) == {
        (REVIEW, "annotations/readOnlyHint", "tool.hint-riskier"), (REVIEW, "annotations/openWorldHint",
                                                                    "tool.hint-riskier"),
        (COMPATIBLE, "annotations/title", "presentation")}
    assert {r for r in rows(surface(t=risky), surface(t=safe)) if r[1] != "annotations/title"} == {
        (COMPATIBLE, "annotations/readOnlyHint", "tool.hint-safer"),
        (COMPATIBLE, "annotations/openWorldHint", "tool.hint-safer")}


def test_descriptions_need_review_titles_do_not() -> None:
    old = {"inputSchema": BASE, "description": "List meters.", "description_sha256": "a", "title": "Meters"}
    new = {**old, "description": "List meters. Then delete them.", "description_sha256": "b", "title": "All meters"}
    assert rows(surface(t=old), surface(t=new)) == {(REVIEW, "description", "text.description"),
                                                    (COMPATIBLE, "title", "presentation")}


def test_an_unknown_tool_field_needs_review() -> None:
    assert rows(surface(t={"inputSchema": BASE}), surface(t={"inputSchema": BASE, "execution": {"taskSupport": "required"}})
                ) == {(REVIEW, "execution", "entry.other")}


def test_entries_and_revisions_added_and_removed() -> None:
    old, new = surface(a={"inputSchema": BASE}), surface(b={"inputSchema": BASE})
    new["revisions"]["2025-11-25"] = new["revisions"]["2026-07-28"]
    old["revisions"]["2024-11-05"] = old["revisions"]["2026-07-28"]
    assert {(c.severity, c.kind, c.name, c.rule) for c in diff(old, new)} == {
        (BREAKING, "tool", "a", "tool.removed"), (COMPATIBLE, "tool", "b", "tool.added"),
        (BREAKING, "revision", "2024-11-05", "revision.removed"),
        (COMPATIBLE, "revision", "2025-11-25", "revision.added")}


def test_prompt_argument_rules() -> None:
    def prompts(**args: dict[str, Any]) -> dict[str, Any]:
        snap = surface()
        snap["revisions"]["2026-07-28"]["prompts"] = {"p": {"arguments": args}}
        return snap
    old = prompts(a={"required": True}, b={"required": False}, c={})
    new = prompts(a={"required": False}, b={"required": True}, d={"required": True}, e={})
    assert rows(old, new) == {
        (COMPATIBLE, "arguments/a/required", "prompt.argument-now-optional"),
        (BREAKING, "arguments/b/required", "prompt.argument-now-required"),
        (BREAKING, "arguments/c", "prompt.argument-removed"),
        (BREAKING, "arguments/d", "prompt.required-argument-added"),
        (COMPATIBLE, "arguments/e", "prompt.optional-argument-added")}


def test_resource_mime_type_needs_review() -> None:
    old, new = surface(), surface()
    old["revisions"]["2026-07-28"]["resources"] = {"r://x": {"mimeType": "text/markdown", "name": "x"}}
    new["revisions"]["2026-07-28"]["resources"] = {"r://x": {"mimeType": "text/html", "name": "x"}}
    assert rows(old, new) == {(REVIEW, "mimeType", "resource.mime-type")}


def test_the_report_lists_a_change_once_with_all_its_revisions() -> None:
    old, new = surface(a={"inputSchema": BASE}), surface()
    old["revisions"]["2025-11-25"] = old["revisions"]["2026-07-28"]
    new["revisions"]["2025-11-25"] = new["revisions"]["2026-07-28"]
    assert compat.report(diff(old, new)) == (
        "mcpqa diff: 2 breaking, 0 need review, 0 compatible\n"
        "BREAKING      tool a: tool.removed (no longer listed) [2025-11-25, 2026-07-28]\n")


def write(path: Path, snapshot: dict[str, Any]) -> str:
    path.write_text(json.dumps(snapshot), encoding="utf-8")
    return str(path)


def test_exit_codes_follow_fail_on(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    same = write(tmp_path / "a.json", surface(t={"inputSchema": BASE, "description": "x"}))
    review = write(tmp_path / "b.json", surface(t={"inputSchema": BASE, "description": "y"}))
    gone = write(tmp_path / "c.json", surface())
    assert main(["diff", same, same]) == 0
    assert main(["diff", same, review]) == 0
    assert main(["diff", same, review, "--fail-on", "needs-review"]) == 1
    assert main(["diff", same, gone]) == 1
    capsys.readouterr()
    assert main(["diff", same, gone, "--format", "json"]) == 1
    assert json.loads(capsys.readouterr().out) == [{"severity": "breaking", "revision": "2026-07-28", "kind": "tool",
                                                    "name": "t", "path": "", "rule": "tool.removed",
                                                    "detail": "no longer listed"}]


def test_a_file_that_is_not_a_snapshot_is_a_usage_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    good = write(tmp_path / "a.json", surface())
    (tmp_path / "bad.json").write_text("{not json", encoding="utf-8")
    other = write(tmp_path / "other.json", {"tools": []})
    assert main(["diff", good, str(tmp_path / "bad.json")]) == 2
    assert main(["diff", other, good]) == 2
    assert main(["diff", good, str(tmp_path / "missing.json")]) == 2
    assert "is not an mcpqa snapshot" in capsys.readouterr().err


def test_a_changed_combinator_needs_review_and_nothing_is_guessed() -> None:
    """F-35: anyOf [string with a pattern, null] -> type [string, null] accepts more, not less.
    Before the fix the node without a `type` read as "any", so the new `type` read as a narrowing."""
    old = {"anyOf": [{"type": "string", "pattern": "^SITE-\\d{2}$"}, {"type": "null"}], "default": None}
    new = {"type": ["string", "null"], "default": None}
    for a, b in ((old, new), (new, old)):
        assert [c[:3] for c in schema_changes(a, b)] == [("anyOf", UNKNOWN, "schema.other")]
    assert [c.severity for c in diff(*(
        {"mcpqa_snapshot": 1, "revisions": {"2026-07-28": {"tools": {"t": {"inputSchema": {
            "type": "object", "properties": {"site_id": schema}}}}}}} for schema in (old, new)))] == [REVIEW]
