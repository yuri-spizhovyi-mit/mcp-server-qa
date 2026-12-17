"""ENV-07: the evidence pack holds the run's evidence, and is refused if the run failed."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import evidence_pack  # scripts/ is on the path (pytest.ini)
import pytest

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.req("ENV-07")

COMMIT = "0123456789abcdef0123456789abcdef01234567"
GATE_OK = """release gate: candidate working tree against v0.1.0
ACCEPTED measured: unmeasured: what a model reads changed (check_meter added); accepted: by the owner
PASSED   contract: nothing breaking; 1 compatible change(s)
mcpqa gate: PASS
"""


def junit(tests: int, failures: int = 0, errors: int = 0, skipped: int = 0) -> str:
    return (f'<?xml version="1.0" encoding="utf-8"?><testsuites name="pytest tests"><testsuite name="pytest" '
            f'errors="{errors}" failures="{failures}" skipped="{skipped}" tests="{tests}" time="1.0">'
            f'</testsuite></testsuites>')


def good_reports(path: Path) -> Path:
    path.mkdir()
    (path / "tests-ubuntu-latest.xml").write_text(junit(680, skipped=7), encoding="utf-8")
    (path / "tests-windows-latest.xml").write_text(junit(680, skipped=9), encoding="utf-8")
    (path / "interop.xml").write_text(junit(40), encoding="utf-8")
    (path / "gate-report.txt").write_text(GATE_OK, encoding="utf-8")
    return path


def test_a_passing_run_gets_a_pack_with_a_manifest_of_every_file(tmp_path: Path) -> None:
    out = tmp_path / "out"
    assert evidence_pack.build(good_reports(tmp_path / "reports"), "v1.0.0", COMMIT, out) == []
    with zipfile.ZipFile(out / "mcp-server-qa-v1.0.0-evidence.zip") as pack:
        names = {n.split("/", 1)[1]: n for n in pack.namelist()}
        manifest = json.loads(pack.read(names["MANIFEST.json"]))
        for name, digest in manifest["files"].items():
            assert hashlib.sha256(pack.read(names[name])).hexdigest() == digest, name
    assert set(manifest["files"]) == set(names) - {"MANIFEST.json"}
    for expected in ("reports/tests-windows-latest.xml", "reports/gate-report.txt", "docs/rtm.md",
                     "docs/findings.md", "gate/accept.json", "docs/evidence/m1-claude-stdio.jsonl",
                     "docs/surface/energy_mcp.json"):
        assert expected in manifest["files"]
    assert manifest["commit"] == COMMIT
    assert manifest["runs"]["tests-ubuntu-latest"] == {"tests": 680, "passed": 673, "skipped": 7}
    text = (out / "release-notes.md").read_text(encoding="utf-8")
    assert "| tests-windows-latest | 680 | 671 | 9 |" in text and "mcpqa gate: PASS" in text
    assert "**Not measured:**" in text


def test_the_same_run_gives_the_same_bytes(tmp_path: Path) -> None:
    reports = good_reports(tmp_path / "reports")
    for out in ("a", "b"):
        assert evidence_pack.build(reports, "v1.0.0", COMMIT, tmp_path / out) == []
    name = "mcp-server-qa-v1.0.0-evidence.zip"
    assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes()


# The teaching test: each way a run can fail, and the pack is refused for exactly that reason.
REFUSALS = {
    "a test failed on Windows": ("tests-windows-latest.xml", junit(680, failures=1), "1 failed"),
    "a test errored in interop": ("interop.xml", junit(40, errors=2), "2 errors"),
    "a job ran nothing": ("tests-ubuntu-latest.xml", junit(0), "ran no tests"),
    "a report is missing": ("tests-windows-latest.xml", None, "tests-windows-latest.xml: missing"),
    "a report is not JUnit": ("interop.xml", "<testsuites", "not JUnit XML"),
    "the gate blocked": ("gate-report.txt", GATE_OK.replace("PASS", "BLOCKED (1 reason)"),
                         "the release gate did not pass: mcpqa gate: BLOCKED (1 reason)"),
    "the gate report is missing": ("gate-report.txt", None, "gate-report.txt: missing"),
}


@pytest.mark.parametrize("case", sorted(REFUSALS))
def test_a_failed_run_gets_no_pack(case: str, tmp_path: Path) -> None:
    file, content, reason = REFUSALS[case]
    reports = good_reports(tmp_path / "reports")
    if content is None:
        (reports / file).unlink()
    else:
        (reports / file).write_text(content, encoding="utf-8")
    problems = evidence_pack.build(reports, "v1.0.0", COMMIT, tmp_path / "out")
    assert len(problems) == 1 and reason in problems[0]
    assert not (tmp_path / "out").exists()


def test_the_command_says_why_and_exits_1(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    reports = good_reports(tmp_path / "reports")
    (reports / "interop.xml").unlink()
    code = evidence_pack.main(["--reports", str(reports), "--tag", "v1.0.0", "--commit", COMMIT,
                               "--out", str(tmp_path / "out")])
    assert code == 1 and "evidence pack refused:\n  interop.xml: missing" in capsys.readouterr().err


def test_a_tag_that_isnt_a_plain_name_is_refused(tmp_path: Path) -> None:
    problems = evidence_pack.build(good_reports(tmp_path / "reports"), "../v1", COMMIT, tmp_path / "out")
    assert problems and not (tmp_path / "out").exists()


def test_it_reads_the_junit_xml_pytest_really_writes(tmp_path: Path) -> None:
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "test_sample.py").write_text(
        "import pytest\n\ndef test_ok(): pass\n\ndef test_bad(): assert False\n\n"
        "@pytest.mark.skip\ndef test_skipped(): pass\n", encoding="utf-8")
    report = tmp_path / "tests-ubuntu-latest.xml"
    subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-c", str(tmp_path / "pytest.ini"),
                    f"--junitxml={report}", str(tmp_path / "test_sample.py")], cwd=tmp_path, capture_output=True,
                   check=False)  # one test fails on purpose
    run = evidence_pack.read_junit(report)
    assert (run.tests, run.failures, run.errors, run.skipped, run.passed) == (3, 1, 0, 1, 1)
