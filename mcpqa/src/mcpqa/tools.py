"""The target's tools as it lists them, shared by the conformance and contract checks."""

from __future__ import annotations

from typing import Any

from mcpqa.expect import result_of
from mcpqa.protocol import Session

MAX_PAGES = 100


def listed_tools(session: Session) -> list[dict[str, Any]]:
    """Every tool on every page of `tools/list` (at most MAX_PAGES pages)."""
    tools, cursor = [], None
    for _ in range(MAX_PAGES):
        page = result_of(session.request("tools/list", {"cursor": cursor} if cursor else None))
        tools += [t for t in page.get("tools") or [] if isinstance(t, dict)]
        cursor = page.get("nextCursor")
        if not cursor:
            break
    return tools


def is_read_only(tool: dict[str, Any]) -> bool:
    return (tool.get("annotations") or {}).get("readOnlyHint") is True
