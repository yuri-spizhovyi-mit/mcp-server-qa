"""The target's lists as it serves them, shared by the conformance and contract checks and the snapshot."""

from __future__ import annotations

from typing import Any

from mcpqa.expect import result_of
from mcpqa.protocol import Session

MAX_PAGES = 100


def listed(session: Session, method: str, key: str) -> list[dict[str, Any]]:
    """Every entry of `key` on every page of `method` (at most MAX_PAGES pages)."""
    entries, cursor = [], None
    for _ in range(MAX_PAGES):
        page = result_of(session.request(method, {"cursor": cursor} if cursor else None))
        entries += [e for e in page.get(key) or [] if isinstance(e, dict)]
        cursor = page.get("nextCursor")
        if not cursor:
            break
    return entries


def listed_tools(session: Session) -> list[dict[str, Any]]:
    """Every tool on every page of `tools/list`."""
    return listed(session, "tools/list", "tools")


def is_read_only(tool: dict[str, Any]) -> bool:
    return (tool.get("annotations") or {}).get("readOnlyHint") is True
