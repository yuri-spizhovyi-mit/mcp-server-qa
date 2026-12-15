"""`mcpqa gate` (GATE-01..06): may this candidate replace the last release, and if not, why?

It compares a snapshot of the release with a live candidate, by the rules in `docs/gate.md`:

- contract: `mcpqa diff`. A breaking change blocks. A change that needs review blocks, unless it
  is to what a model reads (a tool's description or input schema): that one a recording measures.
- scan: a live `mcpqa scan` of the candidate. A high finding blocks.
- conformance and contracts: mcpqa's own checks run against the candidate. A failure blocks.
- measured: when what a model reads changed (`surface.model_view`), the candidate needs a
  **fresh** recording: one whose tool hash is the candidate's own and which isn't synthetic.
  Otherwise it is blocked as unmeasured: nobody has looked at what the change does to an agent.
- rate: with fresh recordings of both, a one-sided Fisher's exact test at p < 0.05 that the
  candidate's success rate is lower blocks.

Every check runs and every reason is listed: a reader fixes all of them in one go. An acceptance
file can turn "unmeasured" and "needs review" into ACCEPTED, with a written reason, for one
exact candidate surface; nothing else can be accepted.

A recording is a JSON-lines file: a header with `surfaces` ({name: tool hash}) and `provider`,
then one `{"run": {"surface": name, "success": bool, ...}}` per line. `tests/agent/cassette.py`
writes them. One whose provider is the fake Ollama is synthetic (AGT-D8): it measures no model,
so it counts only with `accept_synthetic`, and then the verdict says it is not a release decision.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from typing import Any

from mcpqa import compat, scan
from mcpqa.protocol import REVISIONS
from mcpqa.stats import fisher_worse, smallest_detectable_drop, wilson
from mcpqa.surface import model_view_sha256, sha256, tools_of
from mcpqa.target import Target

BLOCKED, ACCEPTED, PASSED, NOTE = "BLOCKED", "ACCEPTED", "PASSED", "NOTE"
STATUSES = (BLOCKED, ACCEPTED, PASSED, NOTE)
UNMEASURED, NEEDS_REVIEW = "unmeasured", "needs-review"
ACCEPTABLE = (UNMEASURED, NEEDS_REVIEW)
ALPHA = 0.05
ACCEPT_FORMAT = 1
CHECK_SUITES = (("conformance", "mcpqa.conformance"), ("contracts", "mcpqa.contracts"))


class GateError(Exception):
    """The gate couldn't decide: a bad input file, or a check that didn't run."""


@dataclass(frozen=True)
class Reason:
    status: str
    check: str  # contract, scan, conformance, contracts, measured, rate, recording, acceptance
    text: str
    rule: str = ""  # what an acceptance file may name: unmeasured or needs-review


@dataclass
class Result:
    reasons: list[Reason]
    candidate_surface: str  # the hash an acceptance file names
    candidate_tools: str  # the hash a fresh recording carries
    synthetic_accepted: bool = False
    verdict: str = field(init=False)

    def __post_init__(self) -> None:
        self.verdict = BLOCKED if any(r.status == BLOCKED for r in self.reasons) else "PASS"


# --- recordings ------------------------------------------------------------------------------

@dataclass
class Recording:
    source: str
    head: dict[str, Any]
    runs: list[dict[str, Any]]

    @property
    def synthetic(self) -> bool:
        return synthetic(self.head)

    def successes(self, tools_sha: str) -> list[bool]:
        """The outcome of every run recorded against tools with this hash."""
        names = {name for name, sha in (self.head.get("surfaces") or {}).items() if sha == tools_sha}
        return [bool(r.get("success")) for r in self.runs if r.get("surface") in names]


def synthetic(head: dict[str, Any]) -> bool:
    """A recording from the fake Ollama (its version ends in "-fake"), or one that says it is synthetic."""
    provider = head.get("provider") or {}
    return provider.get("synthetic") is True or str(provider.get("ollama") or "").endswith("-fake")


def read_recording(text: str, source: str) -> Recording:
    try:
        lines = [json.loads(line) for line in text.splitlines() if line.strip()]
    except ValueError as error:
        raise GateError(f"{source} is not JSON lines: {error}") from None
    if not lines or not isinstance(lines[0], dict) or not isinstance(lines[0].get("surfaces"), dict):
        raise GateError(f"{source} is not an agent recording (its first line has no 'surfaces')")
    runs = [line.get("run") for line in lines[1:]]
    if not all(isinstance(r, dict) for r in runs):
        raise GateError(f"{source}: every line after the first must be {{\"run\": {{...}}}}")
    return Recording(source, lines[0], runs)


# --- acceptance ------------------------------------------------------------------------------

def surface_sha256(snapshot: dict[str, Any]) -> str:
    """The candidate's whole surface on every revision: what an acceptance file is for."""
    return sha256(json.dumps(snapshot["revisions"], sort_keys=True, ensure_ascii=False, separators=(",", ":")))


def read_acceptance(text: str, source: str) -> dict[str, Any]:
    try:
        accept = json.loads(text)
    except ValueError as error:
        raise GateError(f"{source} is not JSON: {error}") from None
    if not isinstance(accept, dict) or accept.get("mcpqa_accept") != ACCEPT_FORMAT \
            or not isinstance(accept.get("candidate"), str) or not isinstance(accept.get("accepts"), dict):
        raise GateError(f"{source} is not an acceptance file (format {ACCEPT_FORMAT}: candidate, accepts)")
    for rule, why in accept["accepts"].items():
        if rule not in ACCEPTABLE:
            raise GateError(f"{source}: {rule!r} can't be accepted; only {', '.join(ACCEPTABLE)} can")
        if not isinstance(why, str) or len(why.strip()) < 10:
            raise GateError(f"{source}: accepting {rule} needs a written reason")
    return accept


def apply_acceptance(reasons: list[Reason], accept: dict[str, Any] | None, candidate: str) -> list[Reason]:
    if accept is None:
        return reasons
    if accept["candidate"] != candidate:
        return [*reasons, Reason(NOTE, "acceptance", f"the acceptance file is for surface {accept['candidate'][:12]}, "
                                                     f"not this candidate's {candidate[:12]}: ignored")]
    out = []
    for r in reasons:
        why = accept["accepts"].get(r.rule) if r.status == BLOCKED else None
        out.append(Reason(ACCEPTED, r.check, f"{r.text}; accepted: {why}", r.rule) if why else r)
    return out


# --- the checks ------------------------------------------------------------------------------

def _measurable(change: compat.Change) -> bool:
    """A change to what a model reads, which a recording of the candidate can measure."""
    return change.kind == "tool" and (change.path == "description" or change.path.startswith("inputSchema"))


def _line(change: compat.Change, revisions: list[str]) -> str:
    where = f" {change.path}" if change.path else ""
    detail = f" ({change.detail})" if change.detail else ""
    return f"{change.kind} {change.name}{where}: {change.rule}{detail} [{', '.join(sorted(revisions))}]"


def contract_reasons(changes: list[compat.Change]) -> list[Reason]:
    reasons = []
    for change, revisions in compat.grouped(changes):
        if change.severity == compat.BREAKING:
            reasons.append(Reason(BLOCKED, "contract", f"breaking: {_line(change, revisions)}"))
        elif change.severity == compat.REVIEW and not _measurable(change):
            reasons.append(Reason(BLOCKED, "contract", f"needs review: {_line(change, revisions)}", NEEDS_REVIEW))
    if not reasons:
        compatible = sum(1 for _ in compat.grouped([c for c in changes if c.severity == compat.COMPATIBLE]))
        reasons.append(Reason(PASSED, "contract", f"nothing breaking; {compatible} compatible change(s)"))
    return reasons


def scan_reasons(findings: list[scan.Finding]) -> list[Reason]:
    reasons = [Reason(BLOCKED, "scan", f"{f.severity} {f.kind} {f.name}{' ' + f.path if f.path else ''}: "
                                       f"{f.rule} ({f.evidence}) [{', '.join(sorted(revisions))}]")
               for f, revisions in scan.grouped(findings) if f.severity == scan.HIGH]
    others = sum(1 for f, _ in scan.grouped(findings) if f.severity != scan.HIGH)
    if not reasons:
        reasons.append(Reason(PASSED, "scan", "no high finding"))
    if others:
        reasons.append(Reason(NOTE, "scan", f"{others} medium or low finding(s); run `mcpqa scan` to see them"))
    return reasons


def _view_changes(changes: list[compat.Change]) -> str:
    seen = []
    for c in changes:
        if c.kind == "tool" and (c.path == "" or _measurable(c)):
            what = f"{c.name} {c.rule.split('.')[-1]}" if c.path == "" else f"{c.name} {c.path.split('/')[0]}"
            if what not in seen:
                seen.append(what)
    return ", ".join(sorted(seen))


def _fresh(recordings: list[Recording], tools_sha: str, accept_synthetic: bool, who: str
           ) -> tuple[list[bool] | None, list[Reason]]:
    outcomes: list[bool] = []
    notes = []
    for rec in recordings:
        runs = rec.successes(tools_sha)
        if not runs:
            continue
        if rec.synthetic and not accept_synthetic:
            notes.append(Reason(NOTE, "recording", f"{rec.source} matches the {who}'s tools but is synthetic "
                                                   "(the fake model): not a measurement"))
            continue
        outcomes += runs
    return (outcomes or None), notes


def measured_reasons(changes: list[compat.Change], release_tools: str, candidate_tools: str,
                     recordings: list[Recording], accept_synthetic: bool
                     ) -> tuple[list[Reason], list[bool] | None, list[bool] | None]:
    """Whether the candidate's tools were measured, and the outcomes of both, if any."""
    release_runs, _ = _fresh(recordings, release_tools, accept_synthetic, "release")
    candidate_runs, notes = _fresh(recordings, candidate_tools, accept_synthetic, "candidate")
    if release_tools == candidate_tools:
        return [Reason(PASSED, "measured", "what a model reads is unchanged"), *notes], release_runs, None
    changed = _view_changes(changes) or "the tools"
    if candidate_runs is None:
        return [Reason(BLOCKED, "measured", f"unmeasured: what a model reads changed ({changed}) and no recording of "
                                            f"the candidate's tools (hash {candidate_tools[:12]}) is fresh",
                       UNMEASURED), *notes], release_runs, None
    return [Reason(PASSED, "measured", f"what a model reads changed ({changed}); {len(candidate_runs)} runs are "
                                       "recorded against the candidate's tools"), *notes], release_runs, candidate_runs


def _rate(k: int, n: int) -> str:
    low, high = wilson(k, n)
    return f"{k}/{n} ({100 * k / n:.0f}%, 95% {100 * low:.0f}-{100 * high:.0f}%)"


def rate_reasons(release_runs: list[bool] | None, candidate_runs: list[bool] | None) -> list[Reason]:
    if candidate_runs is None:
        return []
    if release_runs is None:
        return [Reason(NOTE, "rate", "not compared: no fresh recording of the release")]
    k0, n0, k1, n1 = sum(release_runs), len(release_runs), sum(candidate_runs), len(candidate_runs)
    p = fisher_worse(k0, n0, k1, n1)
    drop = smallest_detectable_drop(k0 / n0, n0, n1)
    text = (f"success release {_rate(k0, n0)}, candidate {_rate(k1, n1)}; one-sided Fisher p = {p:.3f}; "
            f"these samples detect a drop of {100 * drop:.0f} points or more 80% of the time")
    return [Reason(BLOCKED if p < ALPHA else PASSED, "rate", ("worse: " if p < ALPHA else "") + text)]


_SUMMARY = re.compile(r"(\d+ (?:passed|failed|skipped|errors?|xfailed|xpassed))")


def check_reasons(target_text: str, *, token_env: str | None, timeout: float) -> list[Reason]:
    """mcpqa's conformance and contract checks against the candidate, each in a fresh pytest."""
    reasons = []
    for check, package in CHECK_SUITES:
        argv = [sys.executable, "-m", "pytest", "--pyargs", package, "--target", target_text, "-q", "-rf",
                "-p", "no:cacheprovider", "--mcpqa-timeout", str(timeout)]
        if token_env:
            argv += ["--token-env", token_env]
        with tempfile.TemporaryDirectory() as workdir:  # away from any project's conftest and pytest.ini
            done = subprocess.run(argv, cwd=workdir, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", env=os.environ.copy(), timeout=1800)
        summary = ", ".join(_SUMMARY.findall(done.stdout.strip().splitlines()[-1] if done.stdout.strip() else ""))
        if done.returncode == 0:
            reasons.append(Reason(PASSED, check, summary))
        elif done.returncode == 1:
            failed = [line.removeprefix("FAILED ").split(" - ")[0].split("::")[-1]
                      for line in done.stdout.splitlines() if line.startswith("FAILED ")]
            reasons.append(Reason(BLOCKED, check, f"{summary}: {', '.join(failed)}"))
        else:
            tail = (done.stdout + done.stderr).strip().splitlines()[-3:]
            raise GateError(f"the {check} checks didn't run (pytest exit {done.returncode}): {' | '.join(tail)}")
    return reasons


# --- the gate --------------------------------------------------------------------------------

def run(release: dict[str, Any], target: Target, target_text: str, recordings: list[Recording], *,
        accept: dict[str, Any] | None = None, accept_synthetic: bool = False, timeout: float = 10.0,
        token_env: str | None = None, skip_tools: frozenset[str] = frozenset(), checks: bool = True) -> Result:
    before, after, outputs = scan.live(target, REVISIONS, timeout, set(skip_tools))
    changes = compat.diff(release, before)
    release_tools, candidate_tools = model_view_sha256(tools_of(release)), model_view_sha256(tools_of(before))
    measured, release_runs, candidate_runs = measured_reasons(changes, release_tools, candidate_tools, recordings,
                                                              accept_synthetic)
    reasons = [*contract_reasons(changes), *scan_reasons(scan.live_findings(before, after, outputs)), *measured,
               *rate_reasons(release_runs, candidate_runs)]
    if checks:
        reasons += check_reasons(target_text, token_env=token_env, timeout=timeout)
    candidate = surface_sha256(before)
    reasons = apply_acceptance(reasons, accept, candidate)
    reasons = sorted(reasons, key=lambda r: STATUSES.index(r.status))
    return Result(reasons, candidate, candidate_tools, accept_synthetic)


def report(result: Result) -> str:
    lines = []
    if result.synthetic_accepted:
        lines.append("NOT A RELEASE DECISION: synthetic recordings were accepted (--accept-synthetic-recordings)")
    lines += [f"{r.status:<9}{r.check}: {r.text}" for r in result.reasons]
    blocked = sum(r.status == BLOCKED for r in result.reasons)
    lines.append(f"candidate surface {result.candidate_surface} (tools {result.candidate_tools[:12]})")
    lines.append(f"mcpqa gate: {result.verdict}" + (f" ({blocked} reason{'s' if blocked > 1 else ''})" if blocked else ""))
    return "\n".join(lines) + "\n"


def as_json(result: Result) -> str:
    return json.dumps({"verdict": result.verdict, "synthetic_accepted": result.synthetic_accepted,
                       "candidate_surface": result.candidate_surface, "candidate_tools": result.candidate_tools,
                       "reasons": [asdict(r) for r in result.reasons]}, indent=2, ensure_ascii=False) + "\n"
