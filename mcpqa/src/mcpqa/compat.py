"""`mcpqa diff`: every change between two surface snapshots, classified by the rules in
`docs/compatibility.md` (CONT-07) as breaking, needs review or compatible.

The question behind every rule: can a client written against the old surface still work
against the new one? Schemas are compared by what they accept:

- a change *narrows* a schema when some value it accepted before is now refused, and *widens*
  it when some value refused before is now accepted;
- an **input** schema is written by the client, so narrowing it is breaking and widening it
  is compatible; an **output** schema is read by the client, so it is the other way round
  (inputs are contravariant, outputs covariant);
- a change these rules can't place (a new `pattern`, an `anyOf`, an unknown keyword) needs
  review: a rule mcpqa doesn't know is never reported as compatible.

Text a model reads (any description) needs review whatever it says: a changed description can
change what an agent does without any schema change.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from typing import Any

BREAKING, REVIEW, COMPATIBLE = "breaking", "needs-review", "compatible"
SEVERITIES = (BREAKING, REVIEW, COMPATIBLE)
NARROWS, WIDENS, UNKNOWN, TEXT = "narrows", "widens", "unknown", "text"
SCHEMA_SEVERITY = {
    "input": {NARROWS: BREAKING, WIDENS: COMPATIBLE, UNKNOWN: REVIEW, TEXT: REVIEW},
    "output": {NARROWS: COMPATIBLE, WIDENS: BREAKING, UNKNOWN: REVIEW, TEXT: REVIEW},
}
LOWER_BOUNDS = ("minimum", "exclusiveMinimum", "minLength", "minItems", "minProperties")
UPPER_BOUNDS = ("maximum", "exclusiveMaximum", "maxLength", "maxItems", "maxProperties")
HANDLED = frozenset({"type", "enum", "const", "properties", "required", "additionalProperties", "items", "pattern",
                     "description", "default", *LOWER_BOUNDS, *UPPER_BOUNDS})
IGNORED = frozenset({"title", "examples", "$comment", "$defs", "definitions"})
COMBINATORS = ("anyOf", "oneOf", "allOf", "not")
# Tool annotations with their default per the spec, and the value that is the safe side.
HINTS = {"readOnlyHint": (False, True), "destructiveHint": (True, False),
         "idempotentHint": (False, True), "openWorldHint": (True, False)}


@dataclass(frozen=True, order=True)
class Change:
    severity: str
    revision: str
    kind: str  # tool, resource, resource template, prompt, revision
    name: str
    path: str  # where in the entry, e.g. inputSchema/properties/limit/maximum; "" for the whole entry
    rule: str  # the rule's name in docs/compatibility.md
    detail: str


def _show(value: Any) -> str:
    text = json.dumps(value, sort_keys=True, ensure_ascii=False)
    return text if len(text) <= 80 else text[:77] + "..."


# --- schemas -------------------------------------------------------------------------------

def inline_refs(schema: Any) -> Any:
    """`schema` with each local `#/$defs/X` (or `#/definitions/X`) `$ref` replaced by its target,
    so a change inside a definition is seen where it is used. A recursive `$ref` stays as it is."""
    if not isinstance(schema, dict):
        return schema
    defs = {f"#/{section}/{name}": target for section in ("$defs", "definitions")
            for name, target in (schema.get(section) or {}).items()}

    def walk(node: Any, seen: tuple[str, ...]) -> Any:
        if isinstance(node, list):
            return [walk(n, seen) for n in node]
        if not isinstance(node, dict):
            return node
        ref = node.get("$ref")
        if isinstance(ref, str) and ref in defs and ref not in seen:
            rest = {k: v for k, v in node.items() if k != "$ref"}
            return walk({**defs[ref], **rest}, (*seen, ref))
        return {k: walk(v, seen) for k, v in node.items() if k not in ("$defs", "definitions")}

    return walk(schema, ())


def _types(schema: dict[str, Any]) -> set[str] | None:
    t = schema.get("type")
    if t is None:
        return None
    return {t} if isinstance(t, str) else set(t)


def _allowed(schema: dict[str, Any]) -> list[str] | None:
    """`const` or `enum` as canonical JSON texts (so 1 and true differ), or None."""
    if "const" in schema:
        return [json.dumps(schema["const"], sort_keys=True)]
    if isinstance(schema.get("enum"), list):
        return [json.dumps(v, sort_keys=True) for v in schema["enum"]]
    return None


def schema_changes(old: Any, new: Any, path: str = "") -> Iterator[tuple[str, str, str, str]]:
    """(path, effect, rule, detail) for each change from `old` to `new`; effect is NARROWS,
    WIDENS, UNKNOWN or TEXT. Call it on schemas with their `$ref`s inlined."""
    old = {} if old is True else old
    new = {} if new is True else new
    if old == new:
        return
    if old is False or new is False:
        yield (path, WIDENS if old is False else NARROWS, "schema.boolean",
               f"{_show(old if old is not False else 'nothing')} -> {_show(new if new is not False else 'nothing')}")
        return
    if not isinstance(old, dict) or not isinstance(new, dict):
        yield path, UNKNOWN, "schema.unreadable", f"{_show(old)} -> {_show(new)}"
        return
    at = f"{path}/" if path else ""

    # A combinator constrains a node without a `type` of its own, so with one changed the other
    # keywords here can't be compared on their own: anyOf [string, null] -> type [string, null]
    # would read as "any -> string or null", a narrowing, when nothing was narrowed (F-35).
    changed = [k for k in COMBINATORS if old.get(k) != new.get(k)]
    if changed:
        yield f"{at}{changed[0]}", UNKNOWN, "schema.other", \
            f"{_show({k: old[k] for k in COMBINATORS if k in old} or 'none')} -> " \
            f"{_show({k: new[k] for k in COMBINATORS if k in new} or 'none')}"
        return

    old_types, new_types = _types(old), _types(new)
    if old_types != new_types:
        if old_types is None:
            yield f"{at}type", NARROWS, "schema.type", f"any -> {sorted(new_types or ())}"
        elif new_types is None:
            yield f"{at}type", WIDENS, "schema.type", f"{sorted(old_types)} -> any"
        else:
            removed = {t for t in old_types - new_types if not (t == "integer" and "number" in new_types)}
            added = {t for t in new_types - old_types if not (t == "integer" and "number" in old_types)}
            if removed:
                yield f"{at}type", NARROWS, "schema.type", f"no longer {sorted(removed)}"
            if added:
                yield f"{at}type", WIDENS, "schema.type", f"now also {sorted(added)}"

    old_allowed, new_allowed = _allowed(old), _allowed(new)
    if old_allowed != new_allowed:
        where = f"{at}{'const' if 'const' in old or 'const' in new else 'enum'}"
        if old_allowed is None:
            yield where, NARROWS, "schema.enum", f"any -> {', '.join(new_allowed or ())}"
        elif new_allowed is None:
            yield where, WIDENS, "schema.enum", f"{', '.join(old_allowed)} -> any"
        else:
            if removed := [v for v in old_allowed if v not in new_allowed]:
                yield where, NARROWS, "schema.enum", f"removed {', '.join(removed)}"
            if added := [v for v in new_allowed if v not in old_allowed]:
                yield where, WIDENS, "schema.enum", f"added {', '.join(added)}"

    for keyword in LOWER_BOUNDS + UPPER_BOUNDS:
        a, b = old.get(keyword), new.get(keyword)
        if a == b:
            continue
        upper = keyword in UPPER_BOUNDS
        if a is None:
            effect = NARROWS
        elif b is None:
            effect = WIDENS
        elif not isinstance(a, (int, float)) or not isinstance(b, (int, float)):
            effect = UNKNOWN
        else:
            effect = NARROWS if (b < a if upper else b > a) else WIDENS
        yield f"{at}{keyword}", effect, f"schema.{'upper' if upper else 'lower'}-bound", \
            f"{_show(a) if a is not None else 'none'} -> {_show(b) if b is not None else 'none'}"

    if old.get("pattern") != new.get("pattern"):
        a, b = old.get("pattern"), new.get("pattern")
        effect = NARROWS if a is None else WIDENS if b is None else UNKNOWN
        yield f"{at}pattern", effect, "schema.pattern", f"{_show(a) if a else 'none'} -> {_show(b) if b else 'none'}"

    old_required, new_required = set(old.get("required") or ()), set(new.get("required") or ())
    for name in sorted(new_required - old_required):
        yield f"{at}required", NARROWS, "schema.required", f"{name} is now required"
    for name in sorted(old_required - new_required):
        yield f"{at}required", WIDENS, "schema.required", f"{name} is no longer required"

    # A property not listed in `properties` is governed by `additionalProperties`, so a property
    # added or removed is compared with what that keyword allowed for it before or after.
    old_props, new_props = old.get("properties") or {}, new.get("properties") or {}
    old_extra, new_extra = old.get("additionalProperties", True), new.get("additionalProperties", True)
    for name in sorted(set(old_props) | set(new_props)):
        where = f"{at}properties/{name}"
        if name in old_props and name in new_props:
            yield from schema_changes(old_props[name], new_props[name], where)
        elif name in new_props and old_extra in (True, {}, False) and new_props[name] not in (True, {}):
            # added: it was forbidden (now allowed: widens) or anything went (now constrained: narrows)
            yield where, WIDENS if old_extra is False else NARROWS, "schema.property-added", \
                "was not allowed" if old_extra is False else "any value was allowed"
        elif name in old_props and new_extra in (True, {}, False) and old_props[name] not in (True, {}):
            yield where, NARROWS if new_extra is False else WIDENS, "schema.property-removed", \
                "now not allowed" if new_extra is False else "now any value, or none"
        else:  # additionalProperties is a schema: compare the property with it
            yield from schema_changes(old_props.get(name, old_extra), new_props.get(name, new_extra), where)
    if old_extra != new_extra:
        yield from schema_changes(old_extra, new_extra, f"{at}additionalProperties")

    if "items" in old or "items" in new:
        yield from schema_changes(old.get("items", True), new.get("items", True), f"{at}items")

    if old.get("description") != new.get("description"):
        yield f"{at}description", TEXT, "text.description", "changed"
    if old.get("default") != new.get("default"):
        yield f"{at}default", UNKNOWN, "schema.default", \
            f"{_show(old.get('default', 'none'))} -> {_show(new.get('default', 'none'))}"

    for keyword in sorted((set(old) | set(new)) - HANDLED - IGNORED):
        if old.get(keyword) != new.get(keyword):
            yield f"{at}{keyword}", UNKNOWN, "schema.other", \
                f"{_show(old.get(keyword, 'none'))} -> {_show(new.get(keyword, 'none'))}"


# --- entries -------------------------------------------------------------------------------

def _text(field: str, old: dict[str, Any], new: dict[str, Any]) -> Iterator[tuple[str, str, str, str]]:
    if old.get(field) != new.get(field):
        yield REVIEW, field, "text.description", \
            f"sha256 {str(old.get('description_sha256', 'none'))[:12]} -> {str(new.get('description_sha256', 'none'))[:12]}"


def _schema(field: str, direction: str, old: dict[str, Any], new: dict[str, Any]) -> Iterator[tuple[str, str, str, str]]:
    a, b = old.get(field), new.get(field)
    if a == b:
        return
    if a is None:  # only an outputSchema can be added or removed: inputSchema is required
        yield COMPATIBLE, field, "tool.output-schema-added", "clients can now validate structuredContent"
        return
    if b is None:
        yield BREAKING, field, "tool.output-schema-removed", "structuredContent is no longer promised"
        return
    for path, effect, rule, detail in schema_changes(inline_refs(a), inline_refs(b)):
        where = f"{field}/{path}" if path else field
        if effect in (NARROWS, WIDENS):  # e.g. input.narrows (schema.upper-bound: 168 -> 96)
            rule, detail = f"{direction}.{effect}", f"{rule}: {detail}"
        yield SCHEMA_SEVERITY[direction][effect], where, rule, detail


def _hints(old: dict[str, Any], new: dict[str, Any]) -> Iterator[tuple[str, str, str, str]]:
    a, b = old.get("annotations") or {}, new.get("annotations") or {}
    for hint, (default, safe) in HINTS.items():
        was, now = a.get(hint, default), b.get(hint, default)
        if was != now:
            severity = REVIEW if was == safe else COMPATIBLE
            yield severity, f"annotations/{hint}", "tool.hint-riskier" if severity == REVIEW else "tool.hint-safer", \
                f"{_show(was)} -> {_show(now)}"
    for key in sorted((set(a) | set(b)) - set(HINTS)):
        if a.get(key) != b.get(key):
            yield COMPATIBLE, f"annotations/{key}", "presentation", f"{_show(a.get(key))} -> {_show(b.get(key))}"


def _rest(old: dict[str, Any], new: dict[str, Any], known: set[str]) -> Iterator[tuple[str, str, str, str]]:
    for key in sorted((set(old) | set(new)) - known - {"description_sha256"}):
        if old.get(key) != new.get(key):
            severity = COMPATIBLE if key in ("title", "name", "size") else REVIEW
            yield severity, key, "presentation" if severity == COMPATIBLE else "entry.other", \
                f"{_show(old.get(key, 'none'))} -> {_show(new.get(key, 'none'))}"


def tool_changes(old: dict[str, Any], new: dict[str, Any]) -> Iterator[tuple[str, str, str, str]]:
    yield from _text("description", old, new)
    yield from _schema("inputSchema", "input", old, new)
    yield from _schema("outputSchema", "output", old, new)
    yield from _hints(old, new)
    yield from _rest(old, new, {"description", "inputSchema", "outputSchema", "annotations"})


def resource_changes(old: dict[str, Any], new: dict[str, Any]) -> Iterator[tuple[str, str, str, str]]:
    yield from _text("description", old, new)
    if old.get("mimeType") != new.get("mimeType"):
        yield REVIEW, "mimeType", "resource.mime-type", f"{_show(old.get('mimeType'))} -> {_show(new.get('mimeType'))}"
    yield from _rest(old, new, {"description", "mimeType"})


def prompt_changes(old: dict[str, Any], new: dict[str, Any]) -> Iterator[tuple[str, str, str, str]]:
    yield from _text("description", old, new)
    a, b = old.get("arguments") or {}, new.get("arguments") or {}
    for name in sorted(set(a) | set(b)):
        where = f"arguments/{name}"
        if name not in b:
            yield BREAKING, where, "prompt.argument-removed", "a client that passes it may be refused"
        elif name not in a:
            required = b[name].get("required") is True
            yield (BREAKING, where, "prompt.required-argument-added", "old clients don't pass it") if required else \
                (COMPATIBLE, where, "prompt.optional-argument-added", "")
        else:
            was, now = a[name].get("required") is True, b[name].get("required") is True
            if was != now:
                yield (BREAKING, f"{where}/required", "prompt.argument-now-required", "") if now else \
                    (COMPATIBLE, f"{where}/required", "prompt.argument-now-optional", "")
            yield from ((s, f"{where}/{p}", r, d) for s, p, r, d in _text("description", a[name], b[name]))
            yield from ((s, f"{where}/{p}", r, d) for s, p, r, d in _rest(a[name], b[name], {"description", "required"}))
    yield from _rest(old, new, {"description", "arguments"})


KIND_NAMES = {"tools": "tool", "resources": "resource", "resourceTemplates": "resource template", "prompts": "prompt"}
ENTRY_CHANGES = {"tools": tool_changes, "resources": resource_changes, "resourceTemplates": resource_changes,
                 "prompts": prompt_changes}


def diff(old: dict[str, Any], new: dict[str, Any]) -> list[Change]:
    """Every change from snapshot `old` to snapshot `new`, sorted, breaking first."""
    changes = []
    old_revisions, new_revisions = old["revisions"], new["revisions"]
    for revision in sorted(set(old_revisions) - set(new_revisions)):
        changes.append(Change(BREAKING, revision, "revision", revision, "", "revision.removed", "no longer served"))
    for revision in sorted(set(new_revisions) - set(old_revisions)):
        changes.append(Change(COMPATIBLE, revision, "revision", revision, "", "revision.added", "now served"))
    for revision in sorted(set(old_revisions) & set(new_revisions)):
        for kind, label in KIND_NAMES.items():
            a, b = old_revisions[revision].get(kind) or {}, new_revisions[revision].get(kind) or {}
            for name in sorted(set(a) - set(b)):
                changes.append(Change(BREAKING, revision, label, name, "", f"{label.replace(' ', '-')}.removed",
                                      "no longer listed"))
            for name in sorted(set(b) - set(a)):
                changes.append(Change(COMPATIBLE, revision, label, name, "", f"{label.replace(' ', '-')}.added",
                                      "newly listed"))
            for name in sorted(set(a) & set(b)):
                for severity, path, rule, detail in ENTRY_CHANGES[kind](a[name], b[name]):
                    changes.append(Change(severity, revision, label, name, path, rule, detail))
    return sorted(changes, key=lambda c: (SEVERITIES.index(c.severity), c.kind, c.name, c.path, c.revision, c.rule))


def grouped(changes: list[Change]) -> list[tuple[Change, list[str]]]:
    """Changes that are the same on several revisions, once, with their revisions."""
    groups: dict[tuple[str, ...], tuple[Change, list[str]]] = {}
    for change in changes:
        key = (change.severity, change.kind, change.name, change.path, change.rule, change.detail)
        groups.setdefault(key, (change, []))[1].append(change.revision)
    return list(groups.values())


def report(changes: list[Change]) -> str:
    counts = {s: sum(1 for c in changes if c.severity == s) for s in SEVERITIES}
    lines = [f"mcpqa diff: {counts[BREAKING]} breaking, {counts[REVIEW]} need review, {counts[COMPATIBLE]} compatible"]
    for change, revisions in grouped(changes):
        where = f" {change.path}" if change.path else ""
        detail = f" ({change.detail})" if change.detail else ""
        lines.append(f"{change.severity.upper():<13} {change.kind} {change.name}{where}: {change.rule}{detail}"
                     f" [{', '.join(sorted(revisions))}]")
    return "\n".join(lines) + "\n"


def as_json(changes: list[Change]) -> str:
    return json.dumps([asdict(c) for c in changes], indent=2, ensure_ascii=False) + "\n"
