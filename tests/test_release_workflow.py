"""ENV-06: the release workflow publishes only a passing tag from main, with its evidence."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
TEXT = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
WORKFLOW = yaml.safe_load(TEXT)
JOBS = WORKFLOW["jobs"]
CI = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))["jobs"]

pytestmark = pytest.mark.req("ENV-06")


def _step(job: str, text: str) -> dict:
    return next(s for s in JOBS[job]["steps"] if text in s.get("run", "") or text in s.get("uses", ""))


def test_it_runs_for_a_version_tag_or_by_hand_and_only_the_release_job_can_write() -> None:
    assert WORKFLOW[True] == {"push": {"tags": ["v*"]}, "workflow_dispatch": None}  # PyYAML reads `on:` as True
    assert WORKFLOW["permissions"] == {"contents": "read"}
    writers = {name for name, job in JOBS.items() if "permissions" in job}
    assert writers == {"release"} and JOBS["release"]["permissions"] == {"contents": "write"}
    assert "secrets." not in TEXT, "the run's own token only (ENV-D3)"


def test_the_release_needs_the_full_suite_on_both_oses_interop_and_the_gate() -> None:
    release = JOBS["release"]
    assert set(release["needs"]) == {"tests", "interop", "gate"}
    assert "if" not in release, "a job condition could run it after a failure"
    assert JOBS["tests"]["strategy"] == CI["tests"]["strategy"]
    assert _step("tests", "python -m pytest")["run"].startswith("python -m pytest --junitxml=")
    assert _step("interop", "pytest")["env"] == {"MCPQA_REQUIRE_INTEROP": "1"}
    assert JOBS["gate"]["uses"] == "./.github/workflows/release-gate.yml"


def test_it_checks_the_tag_is_on_main_builds_the_pack_then_publishes() -> None:
    steps = JOBS["release"]["steps"]
    names = [s.get("name", s.get("uses", "")) for s in steps]
    on_main = _step("release", "merge-base --is-ancestor")
    pack = _step("release", "evidence_pack.py")
    publish = _step("release", "gh release create")
    assert names.index(on_main["name"]) < names.index(pack["name"]) < names.index(publish["name"])
    assert on_main["if"] == publish["if"] == "github.event_name == 'push'"
    assert "if" not in pack, "the dry run builds the pack too"
    assert "dist/*.zip" in publish["run"] and "--notes-file dist/release-notes.md" in publish["run"]
    assert "--verify-tag" in publish["run"]
    assert publish["env"]["GH_TOKEN"] == "${{ github.token }}"


def test_a_dry_run_keeps_the_pack_and_publishes_nothing() -> None:
    keep = _step("release", "actions/upload-artifact@")
    assert keep["if"] == "github.event_name != 'push'" and keep["with"]["path"] == "dist/"


def test_every_report_the_pack_needs_is_uploaded() -> None:
    import evidence_pack  # scripts/ is on the path (pytest.ini)

    gate = yaml.safe_load((ROOT / ".github" / "workflows" / "release-gate.yml").read_text(encoding="utf-8"))
    uploads = [s for job in [*JOBS.values(), *gate["jobs"].values()] for s in job.get("steps", [])
               if s.get("uses", "").startswith("actions/upload-artifact@") and s["with"]["name"].startswith("evidence-")]
    files = {Path(s["with"]["path"].replace("${{ matrix.os }}", os)).name
             for s in uploads for os in CI["tests"]["strategy"]["matrix"]["os"]}
    assert set(evidence_pack.JUNIT) | {evidence_pack.GATE} <= files
    download = _step("release", "actions/download-artifact@")["with"]
    assert download == {"pattern": "evidence-*", "path": "reports", "merge-multiple": True}
