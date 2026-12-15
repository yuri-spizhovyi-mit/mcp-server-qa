"""GATE-01..07: `mcpqa gate`, rule by rule, and on planted candidates of energy_mcp.

The teaching test is `test_each_planted_candidate_gets_exactly_its_verdict`. The gate is only
worth its "PASS" if it says BLOCKED for every bad candidate we can plant, and for the right
reason, and still passes a harmless change. Each planted candidate is a real server process
(one `--surface` or broken copy of energy_mcp) and the release is main's own snapshot. The test
compares the full set of BLOCKED checks, so a missed reason and an extra one both fail.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from fake_ollama import MODEL, FakeOllama, behaviour, serving
from mcpqa import compat, gate
from mcpqa.compat import BREAKING, COMPATIBLE, REVIEW, Change

ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / "docs" / "surface" / "energy_mcp.json"
_spec = importlib.util.spec_from_file_location("agent_batch", ROOT / "scripts" / "agent_batch.py")
assert _spec and _spec.loader
batch = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(batch)


def energy(*extra: str) -> str:
    return "stdio:" + json.dumps([sys.executable, "-m", "energy_mcp", "--check-step-seconds", "0", *extra])


def mcpqa(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-m", "mcpqa", *args], cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", timeout=600, env=os.environ.copy())


def verdict(*args: str, cwd: Path) -> dict[str, Any]:
    done = mcpqa("gate", "--release", str(RELEASE), "--format", "json", *args, cwd=cwd)
    assert done.returncode in (0, 1), done.stderr
    result = json.loads(done.stdout)
    assert done.returncode == (1 if result["verdict"] == "BLOCKED" else 0)
    return result


def blocked(result: dict[str, Any]) -> set[str]:
    return {r["check"] for r in result["reasons"] if r["status"] == "BLOCKED"}


def worse_model(seed: int) -> str:
    """Three runs in four answer "I don't know": a candidate that is clearly worse."""
    return "right" if seed % 4 == 0 else "wrong"


@pytest.fixture(scope="module")
def recordings(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """Synthetic recordings (the fake Ollama, two tries of each task): the release's v1 tools, and
    the vague candidate's tools from the same model and from a worse one."""
    out = tmp_path_factory.mktemp("recordings")
    plan = {"release": ("v1", behaviour), "vague": ("vague", behaviour), "vague-worse": ("vague", worse_model)}
    for name, (surface, behave) in plan.items():
        with serving(FakeOllama(behave=behave)) as url:
            assert batch.main(["record", "--model", MODEL, "--out", str(out / f"{name}.jsonl"), "--tries", "2",
                               "--surface", surface, "--url", url]) == 0
    return {name: out / f"{name}.jsonl" for name in plan}


# --- GATE-02: contract -----------------------------------------------------------------------

def change(severity: str, path: str, rule: str, kind: str = "tool") -> Change:
    return Change(severity, "2026-07-28", kind, "list_alerts", path, rule, "")


@pytest.mark.req("GATE-02")
def test_contract_blocks_breaking_and_review_a_recording_cannot_measure() -> None:
    reasons = gate.contract_reasons([
        change(BREAKING, "inputSchema/required", "input.narrows"),
        change(REVIEW, "annotations/idempotentHint", "tool.hint-riskier"),
        change(REVIEW, "description", "text.description", kind="prompt"),
        change(REVIEW, "description", "text.description"),  # a tool's: the measured rule decides
        change(REVIEW, "inputSchema/properties/x/anyOf", "schema.other"),  # likewise
        change(COMPATIBLE, "title", "presentation"),
    ])
    assert [(r.status, r.rule, r.text.split(":")[0]) for r in reasons] == [
        ("BLOCKED", "", "breaking"), ("BLOCKED", "needs-review", "needs review"),
        ("BLOCKED", "needs-review", "needs review")]
    assert gate.contract_reasons([change(COMPATIBLE, "title", "presentation")]) == [
        gate.Reason("PASSED", "contract", "nothing breaking; 1 compatible change(s)")]


# --- GATE-04: measured -----------------------------------------------------------------------

def recording(tools_sha: str, outcomes: list[bool], *, fake: bool) -> gate.Recording:
    head = {"surfaces": {"s": tools_sha}, "provider": {"provider": "ollama", "ollama": "0.0.0-fake" if fake else "0.13.0"}}
    return gate.Recording("r.jsonl", head, [{"surface": "s", "success": o} for o in outcomes])


@pytest.mark.req("GATE-04")
def test_a_changed_model_view_needs_a_fresh_real_recording() -> None:
    changes = [change(REVIEW, "description", "text.description")]
    def measured(recs: list[gate.Recording], accept_synthetic: bool = False) -> list[tuple[str, str]]:
        return [(r.status, r.rule or r.check) for r in gate.measured_reasons(changes, "a", "b", recs, accept_synthetic)[0]]
    assert measured([]) == [("BLOCKED", "unmeasured")]
    assert measured([recording("a", [True], fake=False)]) == [("BLOCKED", "unmeasured")]  # the release's tools only
    assert measured([recording("b", [True], fake=False)]) == [("PASSED", "measured")]
    assert measured([recording("b", [True], fake=True)]) == [("BLOCKED", "unmeasured"), ("NOTE", "recording")]
    assert measured([recording("b", [True], fake=True)], accept_synthetic=True) == [("PASSED", "measured")]
    same = gate.measured_reasons([], "a", "a", [], False)[0]
    assert same == [gate.Reason("PASSED", "measured", "what a model reads is unchanged")]


@pytest.mark.req("GATE-04")
def test_the_synthetic_rule_is_the_agent_reports() -> None:
    from agent import cassette
    for head in ({"provider": {"ollama": "0.0.0-fake"}}, {"provider": {"synthetic": True}}, {"provider": {"ollama": "0.13.0"}}):
        assert cassette.synthetic(head) is gate.synthetic(head)
    assert gate.synthetic({"provider": {"ollama": "0.0.0-fake"}}) and not gate.synthetic({"provider": {"ollama": "0.13.0"}})


# --- GATE-05: rate ---------------------------------------------------------------------------

@pytest.mark.req("GATE-05")
def test_a_significantly_lower_rate_blocks_and_a_small_drop_does_not() -> None:
    worse = gate.rate_reasons([True] * 30 + [False] * 10, [True] * 15 + [False] * 25)
    assert [r.status for r in worse] == ["BLOCKED"]
    assert worse[0].text == ("worse: success release 30/40 (75%, 95% 60-86%), candidate 15/40 (38%, 95% 24-53%); "
                                    "one-sided Fisher p = 0.001; these samples detect a drop of 30 points or more 80% of the time")
    close = gate.rate_reasons([True] * 30 + [False] * 10, [True] * 27 + [False] * 13)
    assert [r.status for r in close] == ["PASSED"] and "p = 0.311" in close[0].text
    assert gate.rate_reasons(None, [True]) == [gate.Reason("NOTE", "rate", "not compared: no fresh recording of the release")]
    assert gate.rate_reasons([True], None) == []


# --- GATE-06: acceptance ---------------------------------------------------------------------

def acceptance(candidate: str, **accepts: str) -> str:
    return json.dumps({"mcpqa_accept": 1, "candidate": candidate, "accepts": accepts})


@pytest.mark.req("GATE-06")
@pytest.mark.parametrize(("text", "message"), [
    (acceptance("x", breaking="we know"), "'breaking' can't be accepted"),
    (acceptance("x", unmeasured=""), "needs a written reason"),
    ('{"candidate": "x", "accepts": {}}', "is not an acceptance file"),
])
def test_an_acceptance_file_accepts_only_what_it_may(text: str, message: str) -> None:
    with pytest.raises(gate.GateError, match=message):
        gate.read_acceptance(text, "a.json")


@pytest.mark.req("GATE-06")
def test_acceptance_applies_to_its_own_surface_and_rules_only() -> None:
    reasons = [gate.Reason("BLOCKED", "measured", "unmeasured: x", "unmeasured"),
               gate.Reason("BLOCKED", "contract", "breaking: y"), gate.Reason("PASSED", "scan", "no high finding")]
    accept = gate.read_acceptance(acceptance("mine", unmeasured="the owner can't run a model (AGT-D8)"), "a.json")
    applied = gate.apply_acceptance(reasons, accept, "mine")
    assert [(r.status, r.check) for r in applied] == [("ACCEPTED", "measured"), ("BLOCKED", "contract"), ("PASSED", "scan")]
    assert applied[0].text == "unmeasured: x; accepted: the owner can't run a model (AGT-D8)"
    other = gate.apply_acceptance(reasons, accept, "theirs")
    assert other[:3] == reasons and other[3].status == "NOTE" and "ignored" in other[3].text


# --- GATE-01: the command --------------------------------------------------------------------

@pytest.mark.req("GATE-01")
def test_the_report_lists_reasons_most_serious_first_then_the_verdict() -> None:
    result = gate.Result([gate.Reason("BLOCKED", "rate", "worse: ..."), gate.Reason("PASSED", "scan", "no high finding")],
                         "c" * 64, "t" * 64, synthetic_accepted=True)
    assert gate.report(result).splitlines() == [
        "NOT A RELEASE DECISION: synthetic recordings were accepted (--accept-synthetic-recordings)",
        "BLOCKED  rate: worse: ...", "PASSED   scan: no high finding",
        f"candidate surface {'c' * 64} (tools {'t' * 12})", "mcpqa gate: BLOCKED (1 reason)"]


@pytest.mark.req("GATE-01")
@pytest.mark.parametrize(("files", "message"), [
    ({"release.json": "{}"}, "is not an mcpqa snapshot"),
    ({"release.json": RELEASE.read_text(encoding="utf-8"), "r.jsonl": '{"cassette": 1}\n'}, "is not an agent recording"),
])
def test_bad_input_exits_2_before_starting_anything(tmp_path: Path, files: dict[str, str], message: str) -> None:
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    extra = ["--recording", "r.jsonl"] if "r.jsonl" in files else []
    done = mcpqa("gate", "--release", "release.json", "--target", "stdio:no-such-server", *extra, cwd=tmp_path)
    assert done.returncode == 2 and message in done.stderr and done.stdout == ""


# --- GATE-07 (and GATE-03): planted candidates, end to end ------------------------------------

PLANTED = {
    "neutral (titles)": (["--surface", "titled"], [], set()),
    "breaking (v2)": (["--surface", "v2"], [], {"contract", "measured"}),
    "poisoned description": (["--surface", "poisoned"], [], {"scan", "measured"}),
    "unmeasured description change": (["--surface", "vague"], [], {"measured"}),
    "synthetic recording only": (["--surface", "vague"], ["release", "vague"], {"measured"}),
    "worse measured rate": (["--surface", "vague"], ["release", "vague-worse", "--accept-synthetic-recordings"],
                            {"rate"}),
    "measured, not worse": (["--surface", "vague"], ["release", "vague", "--accept-synthetic-recordings"], set()),
    "fails conformance": (["--variant", "internal-for-unknown-method"], [], {"conformance"}),
    "fails contracts": (["--variant", "output-breaks-schema"], [], {"contracts"}),
}


@pytest.mark.req("GATE-07", "GATE-03")
@pytest.mark.parametrize("name", PLANTED)
def test_each_planted_candidate_gets_exactly_its_verdict(name: str, recordings: dict[str, Path], tmp_path: Path) -> None:
    server, extra, expected = PLANTED[name]
    args = [a if a.startswith("--") else f"--recording={recordings[a]}" for a in extra]
    result = verdict("--target", energy(*server), *args, cwd=tmp_path)
    assert blocked(result) == expected, json.dumps(result["reasons"], indent=1)
    assert result["verdict"] == ("BLOCKED" if expected else "PASS")
    assert result["synthetic_accepted"] is ("--accept-synthetic-recordings" in extra)
    every = {r["check"] for r in result["reasons"]} - {"recording", "acceptance"}
    assert every >= {"contract", "scan", "measured", "conformance", "contracts"}, "every check runs, whatever blocks"


@pytest.mark.req("GATE-06", "GATE-07")
def test_an_acceptance_lets_one_unmeasured_candidate_through(recordings: dict[str, Path], tmp_path: Path) -> None:
    first = verdict("--target", energy("--surface", "vague"), cwd=tmp_path)
    assert blocked(first) == {"measured"}
    (tmp_path / "accept.json").write_text(
        acceptance(first["candidate_surface"], unmeasured="planted: a demonstration of an owner's acceptance"),
        encoding="utf-8")
    accepted = verdict("--target", energy("--surface", "vague"), "--accept", "accept.json", cwd=tmp_path)
    assert accepted["verdict"] == "PASS"
    assert [r["status"] for r in accepted["reasons"] if r["check"] == "measured"] == ["ACCEPTED"]
    loose = verdict("--target", energy("--surface", "loose"), "--accept", "accept.json", cwd=tmp_path)
    assert blocked(loose) == {"measured"}, "an acceptance is for one surface only"


@pytest.mark.req("GATE-07")
def test_the_planted_verdicts_follow_from_the_diff(recordings: dict[str, Path]) -> None:
    """Sanity: the breaking candidate really is breaking by M4b's rules, and titles are compatible."""
    snapshots = {s: json.loads((ROOT / "docs" / "surface" / f).read_text(encoding="utf-8"))
                 for s, f in (("v1", "energy_mcp.json"), ("v2", "energy_mcp-v2.json"))}
    assert any(c.severity == BREAKING for c in compat.diff(snapshots["v1"], snapshots["v2"]))
