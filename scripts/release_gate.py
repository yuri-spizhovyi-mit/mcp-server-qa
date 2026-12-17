"""The release gate for this repo (GATE-08): may the candidate replace the last release?

    python scripts/release_gate.py [--release TAG] [--candidate REF] [--accept FILE] [--summary FILE]
                                   [--report FILE]

Runs in CI (`.github/workflows/release-gate.yml`) or locally, from the repo folder with the
venv active. It needs the repo's tags (a full clone, not a shallow one).

1. The release is the newest `v*` tag in the candidate's history that doesn't point at the
   candidate itself, unless `--release` names one.
2. The release's surface is snapshotted from the tag's own code, in a temporary worktree, so it
   is what that release really served, whether or not it had a snapshot file.
3. The candidate is this working tree, or `--candidate REF` in a second worktree.
4. Recordings: `cassettes/*.jsonl` of both. `mcpqa gate` keeps those whose tool hash matches.
5. An acceptance file: `--accept`, or `gate/accept.json` in the candidate if there is one.

`--report` writes the report to a file as well: the release workflow puts it in the evidence pack
(`scripts/evidence_pack.py`). The exit code is `mcpqa gate`'s: 0 pass, 1 blocked, 2 an input error (here: no release found).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def git(*args: str, cwd: Path = ROOT) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          check=True).stdout.strip()


def last_release(merged: list[str], at_candidate: set[str]) -> str | None:
    """The newest release tag before the candidate. `merged` is newest first (git's version sort)."""
    return next((tag for tag in merged if tag not in at_candidate), None)


@contextmanager
def worktree(ref: str) -> Iterator[Path]:
    with tempfile.TemporaryDirectory() as parent:
        path = Path(parent) / "tree"
        git("worktree", "add", "--detach", str(path), ref)
        try:
            yield path
        finally:
            git("worktree", "remove", "--force", str(path))


def env_for(tree: Path | None) -> dict[str, str]:
    """Run energy_mcp from `tree`'s source (None: the installed one, this working tree)."""
    env = os.environ.copy()
    if tree is not None:
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(tree / "energy_mcp" / "src"), env.get("PYTHONPATH")]))
    return env


def server(*extra: str) -> str:
    return "stdio:" + json.dumps([sys.executable, "-m", "energy_mcp", *extra])


def mcpqa(*args: str, env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-m", "mcpqa", *args], cwd=cwd, env=env, capture_output=True, text=True,
                          encoding="utf-8")


def recordings(tree: Path, out: Path, label: str) -> list[Path]:
    found = []
    for i, cassette in enumerate(sorted((tree / "cassettes").glob("*.jsonl"))):
        copy = out / f"{label}-{i}-{cassette.name}"
        copy.write_bytes(cassette.read_bytes())
        found.append(copy)
    return found


def gate(release: str, candidate: Path | None, accept: Path | None, label: str) -> tuple[int, str]:
    with tempfile.TemporaryDirectory() as scratch, worktree(release) as old:
        work = Path(scratch)
        snap = mcpqa("snapshot", "--target", server(), "-o", str(work / "release.json"), env=env_for(old), cwd=work)
        if snap.returncode != 0:
            return 2, f"could not snapshot release {release}: {snap.stderr.strip()}"
        tree = candidate or ROOT
        files = recordings(old, work, "release") + recordings(tree, work, "candidate")
        accept = accept or (tree / "gate" / "accept.json" if (tree / "gate" / "accept.json").exists() else None)
        args = ["gate", "--release", str(work / "release.json"), "--target", server("--check-step-seconds", "0"),
                *[f"--recording={f}" for f in files], *(["--accept", str(accept)] if accept else [])]
        done = mcpqa(*args, env=env_for(candidate), cwd=work)
        head = f"release gate: candidate {label} against {release}\n"
        return done.returncode, head + done.stdout + done.stderr


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--release", help="the release tag (default: the last v* tag before the candidate)")
    parser.add_argument("--candidate", help="a git ref to gate instead of the working tree")
    parser.add_argument("--accept", type=Path, help="an acceptance file (default: gate/accept.json if present)")
    parser.add_argument("--summary", type=Path, help="also append the report to this Markdown file (CI's step summary)")
    parser.add_argument("--report", type=Path, help="also write the report to this file (for the evidence pack)")
    args = parser.parse_args(argv)
    head = args.candidate or "HEAD"
    release = args.release or last_release(git("tag", "--merged", head, "--list", "v*", "--sort=-version:refname").split(),
                                           set(git("tag", "--points-at", head, "--list", "v*").split()))
    if release is None:
        print("release gate: no v* tag before the candidate; fetch tags (a full clone) or pass --release",
              file=sys.stderr)
        return 2
    if args.candidate:
        with worktree(args.candidate) as tree:
            code, text = gate(release, tree, args.accept, args.candidate)
    else:
        code, text = gate(release, None, args.accept, "working tree")
    sys.stdout.write(text)
    if args.report:
        args.report.write_text(text, encoding="utf-8", newline="\n")
    if args.summary:
        with args.summary.open("a", encoding="utf-8") as summary:
            summary.write(f"## Release gate\n\n```\n{text}```\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
