"""GATE-09: the committed acceptance file is the owner's decision for exactly this surface.

`gate/accept.json` lets v1.0.0 pass the release gate with `check_meter` unmeasured (F-36,
ENV-D2). The gate already ignores it for any other surface; this test makes the staleness
loud as well. `tests/test_surface_diff.py` keeps `docs/surface/energy_mcp.json` equal to what
the server serves, so any change to the surface fails here too, and the decision is taken again
instead of being carried forward by a file nobody re-read.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from mcpqa.gate import read_acceptance, surface_sha256

ROOT = Path(__file__).resolve().parents[1]
ACCEPT = ROOT / "gate" / "accept.json"

pytestmark = pytest.mark.req("GATE-09")


def test_the_acceptance_names_the_committed_surface() -> None:
    accept = read_acceptance(ACCEPT.read_text(encoding="utf-8"), str(ACCEPT))
    surface = json.loads((ROOT / "docs" / "surface" / "energy_mcp.json").read_text(encoding="utf-8"))
    assert accept["candidate"] == surface_sha256(surface), (
        "the surface changed since the owner accepted it: ask again, then update gate/accept.json")


def test_only_unmeasured_is_accepted_with_the_owners_dated_reason() -> None:
    accept = json.loads(ACCEPT.read_text(encoding="utf-8"))
    assert set(accept["accepts"]) == {"unmeasured"}
    why = accept["accepts"]["unmeasured"]
    assert "owner" in why and re.search(r"\b20\d\d-\d\d-\d\d\b", why) and "ENV-D2" in why
