"""PROTO-13: a client we didn't write, the TypeScript SDK's `@modelcontextprotocol/client`
(pinned in `interop/package.json`), lists energy_mcp's tools and calls one over stdio, on both
revisions, and gets what the seeded world says.

It needs Node and `npm ci` in `interop/`; like PROTO-12 it skips without them, unless
`MCPQA_REQUIRE_INTEROP=1` (the `interop` CI job).
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from energy_mcp.server import TOOL_NAMES
from energy_mcp.world import build_world
from servers import INTEROP, node_or_skip

pytestmark = pytest.mark.req("PROTO-13")

SCRIPT = INTEROP / "ts" / "list-and-call.mjs"
CLIENT = INTEROP / "node_modules" / "@modelcontextprotocol" / "client" / "package.json"


@pytest.mark.parametrize(("mode", "negotiated"), [("legacy", "2025-11-25"), ("2026-07-28", "2026-07-28")])
def test_typescript_client_lists_and_calls_a_tool(mode: str, negotiated: str) -> None:
    node = node_or_skip()
    assert json.loads(CLIENT.read_text(encoding="utf-8"))["version"] == "2.4.0"
    run = subprocess.run([node, str(SCRIPT), mode, "list_meters", json.dumps({"site_id": "SITE-01"}), "--",
                          sys.executable, "-m", "energy_mcp"], cwd=INTEROP, capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr[-2000:]
    seen = json.loads(run.stdout)
    assert seen["protocolVersion"] == negotiated
    assert seen["server"] == "energy-mcp"
    assert seen["tools"] == list(TOOL_NAMES)
    assert seen["isError"] is False
    world = build_world()
    assert seen["structuredContent"] == {"meters": [m.model_dump() for m in world.meters if m.site_id == "SITE-01"]}
