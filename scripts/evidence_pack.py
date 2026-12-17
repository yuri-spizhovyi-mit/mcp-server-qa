"""The evidence pack attached to a release (ENV-07), refused if the run behind it failed.

    python scripts/evidence_pack.py --reports DIR --tag TAG --commit SHA --out DIR

Runs in `.github/workflows/release.yml` after the tests, interop and gate jobs, or locally from
the repo folder (Windows PowerShell or WSL Ubuntu, venv active) on reports you made yourself.

`--reports` must hold what those jobs produced:

- `tests-ubuntu-latest.xml`, `tests-windows-latest.xml`, `interop.xml`: pytest's JUnit XML;
- `gate-report.txt`: `scripts/release_gate.py --report`.

If any is missing, ran no test, has a failure or an error, or the gate didn't say PASS, the pack
is refused: the reasons go to stderr, the exit code is 1 and nothing is written (ENV-D4). Else
`--out` gets `mcp-server-qa-<tag>-evidence.zip` and `release-notes.md`. The zip holds those
reports, the repo's own evidence (traceability matrix, findings, decisions, surfaces, the
recorded Claude run, the acceptance file) and `MANIFEST.json` with every file's SHA-256. The
same inputs give the same bytes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
JUNIT = ("tests-ubuntu-latest.xml", "tests-windows-latest.xml", "interop.xml")
GATE = "gate-report.txt"
GATE_PASS = "mcpqa gate: PASS"
REPO_FILES = ("README.md", "docs/plan.md", "docs/requirements.csv", "docs/rtm.md", "docs/rtm.csv",
              "docs/findings.md", "docs/decisions.md", "docs/gate.md", "docs/compatibility.md",
              "gate/accept.json", "interop/server-everything.expected.json")
REPO_GLOBS = ("docs/surface/*.json", "docs/evidence/*")
TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
EPOCH = (1980, 1, 1, 0, 0, 0)  # the earliest time a zip can hold: no build time in the bytes


@dataclass(frozen=True)
class Run:
    name: str
    tests: int
    failures: int
    errors: int
    skipped: int

    @property
    def passed(self) -> int:
        return self.tests - self.failures - self.errors - self.skipped


def read_junit(path: Path) -> Run:
    root = ElementTree.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    count = {k: sum(int(s.get(k, 0)) for s in suites) for k in ("tests", "failures", "errors", "skipped")}
    return Run(path.stem, **count)


def check(reports: Path) -> tuple[list[Run], str, list[str]]:
    """The runs, the gate report, and every reason to refuse (empty: the pack may be built)."""
    runs, problems = [], []
    for name in JUNIT:
        path = reports / name
        if not path.is_file():
            problems.append(f"{name}: missing")
            continue
        try:
            run = read_junit(path)
        except (ElementTree.ParseError, ValueError) as error:
            problems.append(f"{name}: not JUnit XML ({error})")
            continue
        runs.append(run)
        if run.tests == 0:
            problems.append(f"{name}: ran no tests")
        if run.failures or run.errors:
            problems.append(f"{name}: {run.failures} failed, {run.errors} errors")
    gate_path = reports / GATE
    gate = gate_path.read_text(encoding="utf-8") if gate_path.is_file() else ""
    if not gate:
        problems.append(f"{GATE}: missing")
    else:
        last = gate.strip().splitlines()[-1]
        if last != GATE_PASS:
            problems.append(f"the release gate did not pass: {last}")
    return runs, gate, problems


def repo_files(root: Path = ROOT) -> list[Path]:
    found = {root / f for f in REPO_FILES}
    for pattern in REPO_GLOBS:
        found.update(p for p in root.glob(pattern) if p.is_file())
    return sorted(found)


def notes(tag: str, commit: str, runs: list[Run], gate: str, root: Path = ROOT) -> str:
    requirements = sum(1 for line in (root / "docs" / "requirements.csv").read_text(encoding="utf-8").splitlines()[1:]
                       if line.strip())
    findings = len(re.findall(r"^## F-\d+", (root / "docs" / "findings.md").read_text(encoding="utf-8"), re.MULTILINE))
    decisions = len(re.findall(r"^## [A-Z]+-D\d+", (root / "docs" / "decisions.md").read_text(encoding="utf-8"), re.MULTILINE))
    rows = "\n".join(f"| {r.name} | {r.tests} | {r.passed} | {r.skipped} |" for r in runs)
    return f"""# mcp-server-qa {tag}

QA for the tool layer of AI agents: a small MCP server with synthetic data, and the tests that prove
it follows the protocol, keeps its tool contracts, resists attacks and works for an agent.
Built from commit `{commit}`.

| Run | Tests | Passed | Skipped |
|---|---|---|---|
{rows}

**Release gate** against the last release:

```
{gate.strip()}
```

- {requirements} requirements, each with at least one test (`docs/rtm.md` in the pack).
- {findings} findings (`docs/findings.md`) and {decisions} decisions (`docs/decisions.md`).
- **Not measured:** no real model has been run on these tools (AGT-D8). The agent harness and its
  statistics are proven on scripted agents and a fake model; the owner accepted releasing
  `check_meter` unmeasured in writing (`gate/accept.json`, ENV-D2).

Evidence: `mcp-server-qa-{tag}-evidence.zip`. `MANIFEST.json` in it lists every file's SHA-256.
"""


def _add(pack: zipfile.ZipFile, name: str, data: bytes) -> None:
    info = zipfile.ZipInfo(name, date_time=EPOCH)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    pack.writestr(info, data)


def build(reports: Path, tag: str, commit: str, out: Path, root: Path = ROOT) -> list[str]:
    """Write the pack and the notes, or nothing; returns the reasons it was refused."""
    if not TAG.fullmatch(tag):
        return [f"{tag!r} is not a tag name this script will put in a file name"]
    runs, gate, problems = check(reports)
    if problems:
        return problems
    files = {f"reports/{name}": (reports / name).read_bytes() for name in (*JUNIT, GATE)}
    files.update({p.relative_to(root).as_posix(): p.read_bytes() for p in repo_files(root)})
    manifest = {"tag": tag, "commit": commit,
                "runs": {r.name: {"tests": r.tests, "passed": r.passed, "skipped": r.skipped} for r in runs},
                "files": {name: hashlib.sha256(data).hexdigest() for name, data in sorted(files.items())}}
    files["MANIFEST.json"] = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    out.mkdir(parents=True, exist_ok=True)
    stem = f"mcp-server-qa-{tag}-evidence"
    with zipfile.ZipFile(out / f"{stem}.zip", "w") as pack:
        for name in sorted(files):
            _add(pack, f"{stem}/{name}", files[name])
    (out / "release-notes.md").write_text(notes(tag, commit, runs, gate, root), encoding="utf-8", newline="\n")
    return []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--reports", type=Path, required=True, help="the folder with the run's reports")
    parser.add_argument("--tag", required=True, help="the release tag, e.g. v1.0.0")
    parser.add_argument("--commit", required=True, help="the commit the run tested")
    parser.add_argument("--out", type=Path, required=True, help="where the zip and release-notes.md go")
    args = parser.parse_args(argv)
    problems = build(args.reports, args.tag, args.commit, args.out)
    if problems:
        print("evidence pack refused:", *(f"  {p}" for p in problems), sep="\n", file=sys.stderr)
        return 1
    print(f"evidence pack: {args.out / f'mcp-server-qa-{args.tag}-evidence.zip'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
