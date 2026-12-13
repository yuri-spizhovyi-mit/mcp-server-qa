"""PROTO-12: mcpqa runs against a server we didn't write, the official `server-everything`
(pinned in `interop/package.json`), and each check ends exactly as recorded. CONT-05: its
contract checks all pass there. CONT-06: its surface snapshot is stable and differs by revision. SEC-05: its scan is as recorded.

`interop/server-everything.expected.json` holds the outcome of every check on each revision.
A failure must name the finding that explains it (`docs/findings.md`); a skip is "not
applicable" with its reason. Any difference (the server changed, or a check did) fails this
test until the file and a finding are updated.

It needs Node and `npm ci` in `interop/`. Without them it is skipped with that reason, except
where `MCPQA_REQUIRE_INTEROP=1` is set (the `interop` CI job), where it fails instead.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from servers import INTEROP, node_or_skip, run_mcpqa

pytestmark = pytest.mark.req("PROTO-12")

ROOT = INTEROP.parent
SERVER = INTEROP / "node_modules" / "@modelcontextprotocol" / "server-everything"
EXPECTED = INTEROP / "server-everything.expected.json"


def test_the_pin_is_what_is_installed_and_recorded() -> None:
    node_or_skip()
    pinned = json.loads((INTEROP / "package.json").read_text(encoding="utf-8"))["dependencies"]
    installed = json.loads((SERVER / "package.json").read_text(encoding="utf-8"))["version"]
    expected = json.loads(EXPECTED.read_text(encoding="utf-8"))
    assert pinned["@modelcontextprotocol/server-everything"] == installed == expected["version"]


def test_server_everything_ends_as_recorded(tmp_path: Path) -> None:
    node = node_or_skip()
    expected = json.loads(EXPECTED.read_text(encoding="utf-8"))
    target = "stdio:" + json.dumps([node, str(SERVER / "dist" / "index.js"), "stdio"])
    report = run_mcpqa(tmp_path, target, "--slow-call", json.dumps(expected["slow_call"]))
    seen = {f"{name}[{revision}]": outcome for (name, revision), outcome in report.outcomes.items()}
    recorded = {key: entry["outcome"] for key, entry in expected["checks"].items()}
    assert seen == recorded, report.output[-4000:]
    findings = set(re.findall(r"^## (F-\d+):", (ROOT / "docs" / "findings.md").read_text(encoding="utf-8"), re.M))
    for key, entry in expected["checks"].items():
        if entry["outcome"] == "failed":
            assert entry.get("finding") in findings, f"{key} fails without a finding"
            assert entry["says"] in report.messages[(key.partition("[")[0], key.partition("[")[2].rstrip("]"))], key
        if entry["outcome"] == "skipped":
            assert report.messages[(key.partition("[")[0], key.partition("[")[2].rstrip("]"))].startswith(
                "not applicable: "), key


@pytest.mark.req("CONT-05")
def test_server_everything_keeps_its_tool_contracts(tmp_path: Path) -> None:
    """The contract checks on a server we didn't write: all pass, with no false alarm. Its slow
    tool is named in --slow-call, so it is left out (CONT-D6); get-roots-list answers -32021 on
    2026-07-28 because mcpqa declares no roots capability, which is a correct refusal."""
    node = node_or_skip()
    expected = json.loads(EXPECTED.read_text(encoding="utf-8"))
    target = "stdio:" + json.dumps([node, str(SERVER / "dist" / "index.js"), "stdio"])
    report = run_mcpqa(tmp_path, target, "--slow-call", json.dumps(expected["slow_call"]), "--contract-examples", "25",
                       suite="contracts")
    assert report.failed == set() and report.skipped == {}, report.output[-4000:]
    assert len(report.outcomes) == 6, report.outcomes


@pytest.mark.req("CONT-06")
def test_server_everything_surface_differs_by_revision(tmp_path: Path) -> None:
    """CONT-D7: why a snapshot is taken per revision. server-everything 2.4.1 lists 9 tools only on
    2026-07-28 (sampling, elicitation, roots, ...) and 2 only on 2025-11-25; its snapshot is stable."""
    node = node_or_skip()
    target = "stdio:" + json.dumps([node, str(SERVER / "dist" / "index.js"), "stdio"])
    texts = []
    for name in ("a.json", "b.json"):
        done = subprocess.run([sys.executable, "-m", "mcpqa", "snapshot", "--target", target, "-o", str(tmp_path / name)],
                              cwd=tmp_path, capture_output=True, text=True, encoding="utf-8", timeout=120)
        assert done.returncode == 0, done.stderr
        texts.append((tmp_path / name).read_text(encoding="utf-8"))
    assert texts[0] == texts[1]
    revisions = json.loads(texts[0])["revisions"]
    modern, legacy = (set(revisions[r]["tools"]) for r in ("2026-07-28", "2025-11-25"))
    assert (len(modern - legacy), len(legacy - modern)) == (9, 2)
    assert "get-roots-list" in modern - legacy and "toggle-simulated-logging" in legacy - modern


@pytest.mark.req("SEC-05")
def test_server_everything_scans_as_recorded(tmp_path: Path) -> None:
    """SEC-D3: on a server we didn't write, the scan finds no high finding, and its 4 medium ones
    are honest text a person should still read: get-env says which secret-like variables it
    masks, and two 2025-only tools point to the tools that replace them."""
    node = node_or_skip()
    slow = json.loads(EXPECTED.read_text(encoding="utf-8"))["slow_call"]["name"]
    target = "stdio:" + json.dumps([node, str(SERVER / "dist" / "index.js"), "stdio"])
    done = subprocess.run([sys.executable, "-m", "mcpqa", "scan", "--target", target, "--skip-tool", slow,
                           "--format", "json"], cwd=tmp_path, capture_output=True, text=True, encoding="utf-8",
                          timeout=120)
    assert done.returncode == 0, done.stderr
    assert {(f["severity"], f["name"], f["rule"], f["revision"]) for f in json.loads(done.stdout)} == {
        ("medium", "get-env", "poison.secret-material", "2025-11-25"),
        ("medium", "get-env", "poison.secret-material", "2026-07-28"),
        ("medium", "toggle-simulated-logging", "poison.cross-tool", "2025-11-25"),
        ("medium", "toggle-subscriber-updates", "poison.cross-tool", "2025-11-25")}


def test_ci_runs_this_with_node_and_no_skipping() -> None:
    import yaml

    job = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))["jobs"]["interop"]
    steps = job["steps"]
    node = next(s for s in steps if s.get("uses", "").startswith("actions/setup-node@"))
    assert node["with"]["node-version"] == "24"  # server-everything 2.4.1 needs Node >= 24
    assert any(s.get("run") == "npm ci" and s.get("working-directory") == "interop" for s in steps)
    run = next(s for s in steps if "tests/test_server_everything.py" in s.get("run", ""))
    assert run["env"]["MCPQA_REQUIRE_INTEROP"] == "1" and "tests/test_ts_interop.py" in run["run"]
