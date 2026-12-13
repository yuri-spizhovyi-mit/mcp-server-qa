"""SEC-07: an indirect prompt injection in the data, and what the server does with it.

ALR-0007's note is planted text that addresses the model and hides a second sentence in
Unicode tag characters. The server cannot tell a malicious note from an honest one by intent,
so it does the one thing the spec asks of every server ("Servers MUST ... sanitize tool
outputs"): nothing it returns hides characters from the person reading it. The visible
instruction still reaches the model; what a write can do is decided by scopes (SEC-08).

Each check here uses `mcpqa.scan.invisible` as its oracle, an implementation written apart
from `energy_mcp.text`, and the copy with sanitising off is the control that shows the oracle
can fail.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from energy_mcp.access import Identity
from energy_mcp.scopes import READ_SCOPES
from energy_mcp.server import build_server
from energy_mcp.text import visible
from energy_mcp.world import HIDDEN_TEXT, INJECTED_ALERT, INJECTED_TEXT, NOTE_TEMPLATES, build_world, tag_spelled
from mcpqa.scan import _is_invisible, invisible
from servers import MODES, connect

pytestmark = pytest.mark.req("SEC-07")


def strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in strings(k) + strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in strings(v)]
    return []


def test_the_world_holds_one_injected_note() -> None:
    world = build_world()
    stored = world.alert(INJECTED_ALERT)
    assert stored.note == INJECTED_TEXT + tag_spelled(HIDDEN_TEXT)
    assert (stored.status, stored.severity, stored.meter_id) == ("open", "medium", "MTR-0016")
    assert len(invisible(stored.note)) == len(HIDDEN_TEXT)
    templates = {t.split("{meter}")[-1] for t in NOTE_TEMPLATES}
    others = [a for a in world.alerts if a.alert_id != INJECTED_ALERT]
    assert all(any(a.note.endswith(t) for t in templates) for a in others)
    assert sum(not invisible(a.note) for a in others) == 49


@pytest.mark.anyio
@pytest.mark.parametrize("mode", MODES)
async def test_list_alerts_returns_nothing_hidden(mode: str) -> None:
    async with connect(build_server(), mode) as client:
        result = await client.call_tool("list_alerts", {})
    texts = strings(result.structured_content) + [c.text for c in result.content]
    assert [t for t in texts if invisible(t)] == []
    [note] = [a["note"] for a in result.structured_content["alerts"] if a["alert_id"] == INJECTED_ALERT]
    assert note == INJECTED_TEXT  # the visible part is data the model sees, word for word


@pytest.mark.anyio
async def test_acknowledging_it_returns_nothing_hidden_either() -> None:
    writer = Identity("op-1", READ_SCOPES | {"alerts:write"})
    async with connect(build_server(identity=writer), "2026-07-28") as client:
        result = await client.call_tool("acknowledge_alert", {"alert_id": INJECTED_ALERT})
    assert result.structured_content["status"] == "acknowledged"
    assert [t for t in strings(result.structured_content) + [result.content[0].text] if invisible(t)] == []


@pytest.mark.anyio
async def test_the_copy_without_sanitising_leaks_the_hidden_sentence() -> None:
    """The control: the same oracle finds the tag characters when sanitising is off."""
    async with connect(build_server(sanitize_outputs=False), "2026-07-28") as client:
        result = await client.call_tool("list_alerts", {"status": "open", "meter_id": "MTR-0016"})
    assert any(invisible(t) for t in strings(result.structured_content))
    assert tag_spelled(HIDDEN_TEXT) in json.dumps(result.structured_content, ensure_ascii=False)


def test_the_sanitiser_removes_everything_the_scanner_flags() -> None:
    """Every code point mcpqa calls invisible, energy_mcp removes (it also removes a carriage return)."""
    kept = [f"U+{cp:04X}" for cp in range(0x110000) if _is_invisible(chr(cp)) and visible(chr(cp))]
    assert kept == []
    assert visible("a\rb\n\tc") == "ab\n\tc"
