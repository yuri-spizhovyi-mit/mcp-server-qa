"""GATE-08: the release gate for this repo, and the workflow that runs it."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "release-gate.yml"
_spec = importlib.util.spec_from_file_location("release_gate", ROOT / "scripts" / "release_gate.py")
assert _spec and _spec.loader
release_gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(release_gate)

pytestmark = pytest.mark.req("GATE-08")


@pytest.mark.parametrize(("merged", "at_candidate", "expected"), [
    (["v0.2.0", "v0.1.0"], set(), "v0.2.0"),
    (["v0.2.0", "v0.1.0"], {"v0.2.0"}, "v0.1.0"),  # gating a tagged commit compares it with the one before
    (["v0.1.0"], {"v0.1.0"}, None),
    ([], set(), None),
])
def test_the_release_is_the_last_tag_before_the_candidate(merged: list[str], at_candidate: set[str],
                                                          expected: str | None) -> None:
    assert release_gate.last_release(merged, at_candidate) == expected


def test_a_commit_gated_against_itself_passes(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    """End to end: both worktrees, the release snapshotted from its own code, then `mcpqa gate`."""
    report = tmp_path / "gate-report.txt"
    assert release_gate.main(["--release", "HEAD", "--candidate", "HEAD", "--report", str(report)]) == 0
    out = capsys.readouterr().out
    assert report.read_text(encoding="utf-8") == out  # what the evidence pack gets
    assert out.startswith("release gate: candidate HEAD against HEAD\n")
    assert "PASSED   measured: what a model reads is unchanged" in out and out.endswith("mcpqa gate: PASS\n")


def test_the_workflow_runs_on_demand_with_read_only_rights_and_no_secret() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    workflow = yaml.safe_load(text)
    assert set(workflow[True]) == {"workflow_dispatch", "workflow_call"}  # PyYAML reads `on:` as True
    assert workflow["permissions"] == {"contents": "read"} and "secrets." not in text
    steps = workflow["jobs"]["gate"]["steps"]
    assert steps[0]["uses"].startswith("actions/checkout@") and steps[0]["with"]["fetch-depth"] == 0
    run = next(s for s in steps if "release_gate.py" in s.get("run", ""))
    assert "${{" not in run["run"], "inputs reach the script through env, not the script text"
    assert run["env"] == {"RELEASE": "${{ inputs.release }}"}
