"""The surface snapshot (CONT-06): everything a client can see before it calls anything.

For each revision: every tool (title, description and its SHA-256, annotations, inputSchema,
outputSchema and any other field), every static resource, resource template and prompt, keyed
by name or URI. A server's surface can differ by revision (CONT-D7), so each is listed on its
own. Icons and `_meta` are left out: they are presentation, not contract. The file is written
with sorted keys, so the same surface always gives the same bytes and a diff of two snapshots
in git shows only what changed.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from typing import Any

from mcpqa.protocol import LEGACY, MODERN, Session
from mcpqa.target import Target
from mcpqa.tools import listed
from mcpqa.wire import open_wire

FORMAT = 1
LEFT_OUT = frozenset({"icons", "_meta"})
# kind -> (capability that serves it, list method, result key, the field that names an entry)
KINDS = {
    "tools": ("tools", "tools/list", "tools", "name"),
    "resources": ("resources", "resources/list", "resources", "uri"),
    "resourceTemplates": ("resources", "resources/templates/list", "resourceTemplates", "uriTemplate"),
    "prompts": ("prompts", "prompts/list", "prompts", "name"),
}


class SnapshotError(Exception):
    pass


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _entry(raw: dict[str, Any], key: str) -> dict[str, Any]:
    entry = {k: v for k, v in raw.items() if k not in LEFT_OUT and k != key}
    if isinstance(entry.get("description"), str):
        entry["description_sha256"] = sha256(entry["description"])
    if isinstance(entry.get("arguments"), list):  # a prompt's arguments, by name
        entry["arguments"] = {a["name"]: {k: v for k, v in a.items() if k != "name" and k not in LEFT_OUT}
                              for a in entry["arguments"] if isinstance(a, dict) and isinstance(a.get("name"), str)}
    return entry


def _server_info(revision: str, opened: dict[str, Any]) -> dict[str, Any]:
    info = opened.get("serverInfo") if revision == LEGACY else \
        (opened.get("_meta") or {}).get("io.modelcontextprotocol/serverInfo")
    return {k: info[k] for k in ("name", "version") if isinstance(info, dict) and k in info}


def surface_of(session: Session) -> dict[str, dict[str, Any]]:
    """One revision's surface from an opened session. A kind whose capability isn't declared is empty."""
    surface: dict[str, dict[str, Any]] = {}
    for kind, (capability, method, result_key, key) in KINDS.items():
        surface[kind] = {}
        if capability not in session.capabilities:
            continue
        for raw in listed(session, method, result_key):
            name = raw.get(key)
            if not isinstance(name, str):
                raise SnapshotError(f"{method} lists an entry without a string {key}: {json.dumps(raw)[:200]}")
            if name in surface[kind]:
                raise SnapshotError(f"{method} lists {name} twice")
            surface[kind][name] = _entry(raw, key)
    return surface


def take(target: Target, revisions: Iterable[str] = (MODERN, LEGACY), timeout: float = 10.0) -> dict[str, Any]:
    """The snapshot of `target` on each revision it serves (revisions it refuses are left out)."""
    snapshot: dict[str, Any] = {"mcpqa_snapshot": FORMAT, "server": {}, "revisions": {}}
    refused = []
    for revision in revisions:
        with open_wire(target, timeout) as wire:
            session = Session(wire, revision)
            try:
                opened = session.open()
            except Exception as error:  # NotServed, AuthRefused, ProtocolError: this revision isn't served
                refused.append(f"{revision}: {error}")
                continue
            snapshot["server"] = snapshot["server"] or _server_info(revision, opened)
            try:
                snapshot["revisions"][revision] = surface_of(session)
            except AssertionError as error:  # result_of: a list method answered with an error
                raise SnapshotError(f"{revision}: {error}") from None
    if not snapshot["revisions"]:
        raise SnapshotError("the target served none of the revisions: " + "; ".join(refused))
    return snapshot


def tools_of(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """The tools of a snapshot, each with its name: on the modern revision if it is served."""
    revisions = snapshot["revisions"]
    revision = MODERN if MODERN in revisions else sorted(revisions)[0]
    return [{"name": name, **tool} for name, tool in (revisions[revision].get("tools") or {}).items()]


def model_view(tools: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """What a model is given of each tool in an agent loop: its name, description and input
    schema, ordered by name. A change here can change what an agent does (GATE-04)."""
    return sorted(({"name": t["name"], "description": t.get("description") or "", "inputSchema": t.get("inputSchema")}
                   for t in tools), key=lambda t: t["name"])


def model_view_sha256(tools: Iterable[dict[str, Any]]) -> str:
    """The hash an agent recording carries for the tools it was recorded against."""
    return sha256(json.dumps(model_view(tools), sort_keys=True, ensure_ascii=False, separators=(",", ":")))


def dumps(snapshot: dict[str, Any]) -> str:
    return json.dumps(snapshot, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def load(text: str, source: str) -> dict[str, Any]:
    try:
        snapshot = json.loads(text)
    except ValueError as error:
        raise SnapshotError(f"{source} is not JSON: {error}") from None
    if not isinstance(snapshot, dict) or snapshot.get("mcpqa_snapshot") != FORMAT \
            or not isinstance(snapshot.get("revisions"), dict):
        raise SnapshotError(f"{source} is not an mcpqa snapshot (format {FORMAT})")
    return snapshot
