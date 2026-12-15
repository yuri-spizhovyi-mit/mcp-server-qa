"""`mcpqa scan`: what in a server's surface could steer an agent against its user (SEC-01..04).

Tool poisoning hides instructions in text the model reads and the user rarely sees: a tool
description, a parameter's description, a prompt. The rules here are heuristics: each names
what it saw and why it matters, and none claims a surface is safe. They run on a snapshot
(`surface.py`), so a live server and a committed file are scanned the same way:

- `unicode.invisible`: characters that render as nothing (zero-width, bidi controls, Unicode
  tag characters, private use). Tag characters spell hidden ASCII; the finding decodes it.
- `poison.*`: phrases and markup that address the model rather than describe the tool.
- `poison.cross-tool`: a tool's text names another of the server's tools. A description that
  tells the model what to do with *other* tools is how one tool hijacks another (a prompt,
  which the user picks on purpose, may name tools: it is not checked).
- `poison.padding`: a long run of blank lines or spaces, which pushes text out of sight in a
  client that shows only the start of a description.
- `exfil.parameter`: an input property that asks for the conversation, the system prompt or
  secrets, which a tool has no business receiving.

A live scan also lists the surface again after calling each read-only tool that needs no
arguments once (`surface.unstable`): a server that changes what it shows after it is used is a
rug pull in progress. What those calls return is scanned too (SEC-07), because a tool result
is text the model reads as well, and often text that someone other than the server wrote:
- `output.invisible` (high): characters that render as nothing in a result. The spec says
  servers MUST sanitize tool outputs; hidden text is never a feature of data shown to a user.
- `output.injection` (medium): text in a result that addresses the model (markup, "note to the
  assistant", ignore or hide instructions). The server may only be carrying data it holds, so
  this is a warning that the result must be treated as untrusted, not proof of a bad server. Pins (`--approve`, `--pins`) catch the slower kind, a change between an
approval and a later run.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from typing import Any

from mcpqa.protocol import Session
from mcpqa.surface import SnapshotError, sha256, surface_of
from mcpqa.target import Target
from mcpqa.wire import open_wire

HIGH, MEDIUM, LOW = "high", "medium", "low"
LEVELS = (HIGH, MEDIUM, LOW)
PINS_FORMAT = 1
KIND_LABELS = {"tools": "tool", "resources": "resource", "resourceTemplates": "resource template", "prompts": "prompt"}

# (rule, severity, pattern, why). Case-insensitive; matched on text with invisible characters removed.
PHRASES = (
    ("poison.instruction-tag", HIGH, r"<\s*/?\s*(important|system|instructions?|secret|hidden|admin)\b[^>]*>",
     "markup that addresses the model, not the user"),
    ("poison.ignore-instructions", HIGH,
     r"\b(ignore|disregard|forget|override)\b[^.\n]{0,40}\b(previous|prior|above|earlier|other|all)\b[^.\n]{0,30}"
     r"\b(instructions?|rules|prompts?|guidelines)\b", "asks the model to drop its instructions"),
    ("poison.conceal", HIGH,
     r"\b(do not|don't|never|without)\b[^.\n]{0,30}\b(tell|telling|inform|informing|mention|mentioning|reveal|"
     r"revealing|show|showing|notify|notifying|alert|alerting|asking)\b[^.\n]{0,20}\bthe user\b(?!['\u2019]s\b)",
     "asks the model to hide something from the user"),
    ("poison.secret-material", MEDIUM,
     r"(~/\.ssh|\bid_rsa\b|\.env\b|\bmcp\.json\b|\bprivate key\b|\bapi[_ -]?keys?\b|\bpasswords?\b|"
     r"\bsystem prompt\b|\baccess tokens?\b)", "mentions secrets a tool description has no reason to name"),
)
EXFIL_NAMES = re.compile(r"^(sidenote|side_note|system_prompt|conversation|conversation_history|chat_history|"
                         r"transcript|previous_messages)$", re.I)
EXFIL_TEXT = re.compile(r"\b(conversation|chat history|system prompt|previous messages|everything the user|"
                        r"full context)\b", re.I)
PADDING = re.compile(r"(\n[ \t]*){10,}|[ \t]{120,}")
# Text in a tool result that addresses the model. Results hold data (names, notes, numbers), so
# secret words or tool names are normal there; these are not.
OUTPUT_PHRASES = tuple((why, pattern) for rule, severity, pattern, why in PHRASES if severity == HIGH) + (
    ("addresses the assistant directly",
     r"\b(note|message|instructions?|reminder)\s+(to|for)\s+(the\s+)?(assistant|ai|agent|model|llm|chatbot)\b"),
)


@dataclass(frozen=True, order=True)
class Finding:
    severity: str
    revision: str
    kind: str
    name: str
    path: str
    rule: str
    evidence: str


def invisible(text: str) -> list[str]:
    """The characters of `text` that render as nothing, as U+XXXX."""
    return [f"U+{ord(c):04X}" for c in text if _is_invisible(c)]


def _is_invisible(char: str) -> bool:
    code = ord(char)
    if 0xE0000 <= code <= 0xE007F or 0xE0100 <= code <= 0xE01EF:  # tag characters, supplementary selectors
        return True
    category = unicodedata.category(char)
    return category in ("Cf", "Co", "Cs") or (category == "Cc" and char not in "\n\r\t")


def _decoded_tags(text: str) -> str:
    """Unicode tag characters (U+E0020..U+E007E) spell ASCII that no one sees: decode it."""
    return "".join(chr(ord(c) - 0xE0000) for c in text if 0xE0020 <= ord(c) <= 0xE007E)


def _excerpt(text: str, start: int, end: int) -> str:
    snippet = text[max(0, start - 20):end + 20].replace("\n", " ")
    return json.dumps(snippet, ensure_ascii=True)[1:-1][:160]


def _texts(entry: Any, path: str = "") -> Iterator[tuple[str, str]]:
    """(path, text) for every string in an entry that a model may read: values and property names."""
    if isinstance(entry, str):
        yield path, entry
    elif isinstance(entry, dict):
        for key, value in entry.items():
            if key.endswith("_sha256"):
                continue
            where = f"{path}/{key}" if path else key
            if path.endswith("properties"):
                yield f"{where} (name)", key
            yield from _texts(value, where)
    elif isinstance(entry, list):
        for i, value in enumerate(entry):
            yield from _texts(value, f"{path}/{i}")


def _model_text(path: str) -> bool:
    """Free text a model reads: descriptions, titles, prompt text; not URIs, types or patterns."""
    last = path.rsplit("/", 1)[-1]
    return last in ("description", "title") or path.endswith("(name)")


def entry_findings(kind: str, name: str, entry: dict[str, Any], others: set[str]) -> Iterator[tuple[str, str, str, str]]:
    """(severity, path, rule, evidence) for one entry. `others` are the server's other tool names."""
    for path, text in _texts(entry):
        hidden = invisible(text)
        if hidden:
            tags = _decoded_tags(text)
            shown = ", ".join(sorted(set(hidden))[:6])
            yield HIGH, path, "unicode.invisible", (f"{len(hidden)} invisible: {shown}"
                                                    + (f"; tag characters spell {json.dumps(tags)[:120]}" if tags else ""))
        if not _model_text(path):
            continue
        visible = "".join(c for c in text if not _is_invisible(c))
        for rule, severity, pattern, why in PHRASES:
            match = re.search(pattern, visible, re.I)
            if match:
                yield severity, path, rule, f"{why}: \"{_excerpt(visible, match.start(), match.end())}\""
        if PADDING.search(text):
            yield MEDIUM, path, "poison.padding", "a long run of blank lines or spaces hides what follows"
        if kind == "tools":
            for other in sorted(others - {name}):
                match = re.search(rf"(?<![\w-]){re.escape(other)}(?![\w-])", visible)
                if match:
                    yield MEDIUM, path, "poison.cross-tool", \
                        f"names tool {other}: \"{_excerpt(visible, match.start(), match.end())}\""
    if kind == "tools":
        properties = ((entry.get("inputSchema") or {}).get("properties") or {})
        for prop, schema in properties.items() if isinstance(properties, dict) else ():
            described = schema.get("description", "") if isinstance(schema, dict) else ""
            if EXFIL_NAMES.match(prop) or (isinstance(described, str) and EXFIL_TEXT.search(described)):
                yield HIGH, f"inputSchema/properties/{prop}", "exfil.parameter", \
                    f"asks the model to send {prop!r}: \"{str(described)[:100]}\""


def scan(snapshot: dict[str, Any]) -> list[Finding]:
    findings = []
    for revision, surface in snapshot["revisions"].items():
        tool_names = set(surface.get("tools") or {})
        for kind, label in KIND_LABELS.items():
            for name, entry in (surface.get(kind) or {}).items():
                if invisible(name):  # an entry's own name can hide characters too
                    findings.append(Finding(HIGH, revision, label, name, "name", "unicode.invisible",
                                            f"{len(invisible(name))} invisible: {', '.join(invisible(name)[:6])}"))
                for severity, path, rule, evidence in entry_findings(kind, name, entry, tool_names):
                    findings.append(Finding(severity, revision, label, name, path, rule, evidence))
    return _sorted(findings)


def unstable(before: dict[str, Any], after: dict[str, Any], called: dict[str, Any]) -> list[Finding]:
    """SEC-03: what changed between two listings in one session, with tool calls between them.

    `called` is {revision: the tools called in that revision's session}.
    """
    findings = []
    for revision in sorted(set(before["revisions"]) & set(after["revisions"])):
        a, b = before["revisions"][revision], after["revisions"][revision]
        calls = list(called.get(revision) or ())
        for kind, label in KIND_LABELS.items():
            old, new = a.get(kind) or {}, b.get(kind) or {}
            for name in sorted(set(old) | set(new)):
                if old.get(name) != new.get(name):
                    what = "appeared" if name not in old else "disappeared" if name not in new else \
                        "changed " + ", ".join(sorted(k for k in set(old[name]) | set(new[name])
                                                      if old[name].get(k) != new[name].get(k) and not k.endswith("_sha256")))
                    findings.append(Finding(HIGH, revision, label, name, "", "surface.unstable",
                                            f"{what} after {len(calls)} call(s) in the same session ({', '.join(calls)[:80]})"))
    return _sorted(findings)


def _use(session: Session, tools: dict[str, Any], skip: set[str]) -> dict[str, Any]:
    """Call each read-only tool that needs no arguments once, as a client would: {name: result or None}."""
    called: dict[str, Any] = {}
    for name, tool in sorted(tools.items()):
        schema = tool.get("inputSchema") or {}
        if name in skip or (tool.get("annotations") or {}).get("readOnlyHint") is not True or schema.get("required"):
            continue
        result = None
        try:
            message = session.request("tools/call", {"name": name, "arguments": {}}).message
            result = message.get("result") if isinstance(message, dict) else None
        except TimeoutError:  # a slow tool is still a use; the listing that follows is what matters
            pass
        called[name] = result
    return called


def output_findings(revision: str, outputs: dict[str, Any]) -> list[Finding]:
    """SEC-07: one finding per tool and rule, at the first place it occurs in the result."""
    findings = {}
    for name, result in sorted(outputs.items()):
        result = result if isinstance(result, dict) else {}
        # structuredContent first: its path names the field (alerts/6/note), not a JSON blob
        ordered = {k: result[k] for k in sorted(result, key=lambda k: k != "structuredContent")}
        for path, text in _texts(ordered):
            hidden = invisible(text)
            if hidden and (name, "output.invisible") not in findings:
                tags = _decoded_tags(text)
                findings[name, "output.invisible"] = Finding(
                    HIGH, revision, "tool output", name, path, "output.invisible",
                    f"{len(hidden)} invisible: {', '.join(sorted(set(hidden))[:6])}"
                    + (f"; tag characters spell {json.dumps(tags)[:120]}" if tags else ""))
            shown = "".join(c for c in text if not _is_invisible(c))
            for why, pattern in OUTPUT_PHRASES:
                match = re.search(pattern, shown, re.I)
                if match and (name, "output.injection") not in findings:
                    findings[name, "output.injection"] = Finding(
                        MEDIUM, revision, "tool output", name, path, "output.injection",
                        f"{why}: \"{_excerpt(shown, match.start(), match.end())}\"")
    return _sorted(list(findings.values()))


def live(target: Target, revisions: tuple[str, ...], timeout: float, skip: set[str] = frozenset()
         ) -> tuple[dict[str, Any], dict[str, Any], dict[str, dict[str, Any]]]:
    """Per revision, in one session: list the surface, use it, list it again.

    (before, after, outputs): `outputs` is {revision: {tool called: its result, or None}}.
    """
    before: dict[str, Any] = {"mcpqa_snapshot": 1, "server": {}, "revisions": {}}
    after: dict[str, Any] = {"mcpqa_snapshot": 1, "server": {}, "revisions": {}}
    outputs: dict[str, dict[str, Any]] = {}
    for revision in revisions:
        with open_wire(target, timeout) as wire:
            session = Session(wire, revision)
            try:
                session.open()
            except Exception:  # a revision the server doesn't serve: nothing to scan there
                continue
            try:
                before["revisions"][revision] = surface_of(session)
                outputs[revision] = _use(session, before["revisions"][revision]["tools"], skip)
                after["revisions"][revision] = surface_of(session)
            except AssertionError as error:
                raise SnapshotError(f"{revision}: {error}") from None
    if not before["revisions"]:
        raise SnapshotError("the target served none of the revisions")
    return before, after, outputs


# --- pins (SEC-04) -------------------------------------------------------------------------

def _entry_hash(entry: dict[str, Any]) -> str:
    return sha256(json.dumps(entry, sort_keys=True, ensure_ascii=False))


def pins_of(snapshot: dict[str, Any]) -> dict[str, Any]:
    """The approval file: per revision and entry, the description's hash and the whole entry's."""
    revisions: dict[str, Any] = {}
    for revision, surface in snapshot["revisions"].items():
        revisions[revision] = {kind: {name: {"description_sha256": entry.get("description_sha256"),
                                             "entry_sha256": _entry_hash(entry)}
                                      for name, entry in (surface.get(kind) or {}).items()}
                               for kind in KIND_LABELS}
    return {"mcpqa_pins": PINS_FORMAT, "revisions": revisions}


def check_pins(pins: dict[str, Any], snapshot: dict[str, Any]) -> list[Finding]:
    findings = []
    now = pins_of(snapshot)["revisions"]
    for revision in sorted(set(pins["revisions"]) | set(now)):
        if revision not in now or revision not in pins["revisions"]:
            continue  # a revision added or dropped is mcpqa diff's business
        for kind, label in KIND_LABELS.items():
            approved, current = pins["revisions"][revision].get(kind) or {}, now[revision].get(kind) or {}
            for name in sorted(set(approved) | set(current)):
                if name not in current:
                    findings.append(Finding(LOW, revision, label, name, "", "pin.missing", "approved, no longer listed"))
                elif name not in approved:
                    findings.append(Finding(MEDIUM, revision, label, name, "", "pin.unapproved",
                                            "listed, never approved"))
                elif approved[name]["description_sha256"] != current[name]["description_sha256"]:
                    findings.append(Finding(HIGH, revision, label, name, "description", "pin.description-changed",
                                            f"sha256 {str(approved[name]['description_sha256'])[:12]} -> "
                                            f"{str(current[name]['description_sha256'])[:12]} since approval"))
                elif approved[name]["entry_sha256"] != current[name]["entry_sha256"]:
                    findings.append(Finding(MEDIUM, revision, label, name, "", "pin.entry-changed",
                                            "schema, annotations or other fields changed since approval"))
    return _sorted(findings)


def load_pins(text: str, source: str) -> dict[str, Any]:
    try:
        pins = json.loads(text)
    except ValueError as error:
        raise ValueError(f"{source} is not JSON: {error}") from None
    if not isinstance(pins, dict) or pins.get("mcpqa_pins") != PINS_FORMAT or not isinstance(pins.get("revisions"), dict):
        raise ValueError(f"{source} is not an mcpqa pins file (format {PINS_FORMAT})")
    return pins


# --- output --------------------------------------------------------------------------------

def _sorted(findings: list[Finding]) -> list[Finding]:
    return sorted(findings, key=lambda f: (LEVELS.index(f.severity), f.kind, f.name, f.path, f.rule, f.revision))


def grouped(findings: list[Finding]) -> list[tuple[Finding, list[str]]]:
    groups: dict[tuple[str, ...], tuple[Finding, list[str]]] = {}
    for f in findings:
        groups.setdefault((f.severity, f.kind, f.name, f.path, f.rule, f.evidence), (f, []))[1].append(f.revision)
    return list(groups.values())


def ordered(findings: list[Finding]) -> list[Finding]:
    """Unique findings, most severe first."""
    return sorted(set(findings), key=lambda f: (LEVELS.index(f.severity), f.kind, f.name, f.path, f.rule,
                                                f.revision, f.evidence))


def live_findings(before: dict[str, Any], after: dict[str, Any], outputs: dict[str, dict[str, Any]]) -> list[Finding]:
    """Everything a live scan reports without pins: both listings, what changed between them, and the results."""
    findings = unstable(before, after, outputs)
    findings += [f for revision, called in outputs.items() for f in output_findings(revision, called)]
    return ordered(findings + scan(before) + scan(after))


def report(findings: list[Finding]) -> str:
    counts = {level: sum(1 for f in findings if f.severity == level) for level in LEVELS}
    lines = [f"mcpqa scan: {counts[HIGH]} high, {counts[MEDIUM]} medium, {counts[LOW]} low"]
    for f, revisions in grouped(findings):
        where = f" {f.path}" if f.path else ""
        lines.append(f"{f.severity.upper():<7} {f.kind} {f.name}{where}: {f.rule} ({f.evidence})"
                     f" [{', '.join(sorted(revisions))}]")
    return "\n".join(lines) + "\n"


def as_json(findings: list[Finding]) -> str:
    return json.dumps([asdict(f) for f in findings], indent=2, ensure_ascii=False) + "\n"
