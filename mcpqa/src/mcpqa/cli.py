"""The `mcpqa` command: `mcpqa snapshot` writes a server's surface, `mcpqa diff` compares two.

    mcpqa snapshot --target stdio:python -m server [-o surface.json]
    mcpqa diff old.json new.json [--fail-on breaking|needs-review] [--format text|json]
    mcpqa scan (--target ... | --snapshot surface.json) [--pins pins.json] [--approve pins.json]
    mcpqa gate --release release.json --target ... [--recording run.jsonl] [--accept accept.json]

Exit codes: 0 no change at or above --fail-on (gate: nothing blocks), 1 at least one, 2 a usage
or input error.
The checks themselves run under pytest (`pytest --pyargs mcpqa.conformance --target ...`).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from mcpqa import compat, gate, scan
from mcpqa.protocol import REVISIONS
from mcpqa.surface import SnapshotError, dumps, load, take
from mcpqa.target import parse_target


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mcpqa", description="Snapshot an MCP server's surface and compare two.")
    commands = parser.add_subparsers(dest="command", required=True)
    snap = commands.add_parser("snapshot", help="write the surface of a server (CONT-06)")
    snap.add_argument("--target", required=True, help='stdio:["cmd", "arg"], stdio:cmd arg, or http://host:port/mcp')
    snap.add_argument("--token-env", help="environment variable holding a bearer token for an HTTP target")
    snap.add_argument("--protocol-version", action="append", choices=REVISIONS,
                      help="revision to snapshot (repeatable; default: both)")
    snap.add_argument("--mcpqa-timeout", type=float, default=10.0, help="upper bound for any wait, seconds")
    snap.add_argument("-o", "--output", help="file to write (default: standard output)")
    cmp_ = commands.add_parser("diff", help="classify the changes between two snapshots (CONT-07)")
    cmp_.add_argument("old")
    cmp_.add_argument("new")
    cmp_.add_argument("--fail-on", choices=(compat.BREAKING, compat.REVIEW), default=compat.BREAKING,
                      help="exit 1 when a change is this severe or worse (default: breaking)")
    cmp_.add_argument("--format", choices=("text", "json"), default="text")
    sc = commands.add_parser("scan", help="look for tool poisoning and rug pulls (SEC-01..04)")
    source = sc.add_mutually_exclusive_group(required=True)
    source.add_argument("--target", help="scan a live server: also lists it again after using it")
    source.add_argument("--snapshot", help="scan a snapshot file from `mcpqa snapshot`")
    sc.add_argument("--token-env", help="environment variable holding a bearer token for an HTTP target")
    sc.add_argument("--protocol-version", action="append", choices=REVISIONS,
                    help="revision to scan (repeatable; default: both)")
    sc.add_argument("--mcpqa-timeout", type=float, default=10.0, help="upper bound for any wait, seconds")
    sc.add_argument("--skip-tool", action="append", default=[],
                    help="a read-only tool not to call while using the server (a slow one; repeatable)")
    sc.add_argument("--pins", help="an approval file from --approve: flag every change since then")
    sc.add_argument("--approve", help="write the approval file (pins) for what this scan saw")
    sc.add_argument("--fail-on", choices=scan.LEVELS, default=scan.HIGH,
                    help="exit 1 when a finding is this severe or worse (default: high)")
    sc.add_argument("--format", choices=("text", "json"), default="text")
    gt = commands.add_parser("gate", help="may the candidate replace the release? (GATE-01..06, docs/gate.md)")
    gt.add_argument("--release", required=True, help="the release's snapshot, from `mcpqa snapshot`")
    gt.add_argument("--target", required=True, help="the candidate, as for snapshot")
    gt.add_argument("--recording", action="append", default=[],
                    help="an agent recording (JSON lines) of the release or the candidate (repeatable)")
    gt.add_argument("--accept", help="an acceptance file for this candidate (unmeasured, needs-review only)")
    gt.add_argument("--accept-synthetic-recordings", action="store_true",
                    help="count recordings from the fake model: for demonstrations, never a release decision")
    gt.add_argument("--token-env", help="environment variable holding a bearer token for an HTTP target")
    gt.add_argument("--mcpqa-timeout", type=float, default=10.0, help="upper bound for any wait, seconds")
    gt.add_argument("--skip-tool", action="append", default=[],
                    help="a read-only tool the scan should not call (a slow one; repeatable)")
    gt.add_argument("--format", choices=("text", "json"), default="text")
    return parser


def _gate(args: argparse.Namespace) -> int:
    release = load(Path(args.release).read_text(encoding="utf-8"), args.release)
    recordings = [gate.read_recording(Path(r).read_text(encoding="utf-8"), r) for r in args.recording]
    accept = gate.read_acceptance(Path(args.accept).read_text(encoding="utf-8"), args.accept) if args.accept else None
    target = parse_target(args.target, token_env=args.token_env)
    result = gate.run(release, target, args.target, recordings, accept=accept,
                      accept_synthetic=args.accept_synthetic_recordings, timeout=args.mcpqa_timeout,
                      token_env=args.token_env, skip_tools=frozenset(args.skip_tool))
    sys.stdout.write(gate.as_json(result) if args.format == "json" else gate.report(result))
    return 1 if result.verdict == gate.BLOCKED else 0


def _scan(args: argparse.Namespace) -> int:
    pins = scan.load_pins(Path(args.pins).read_text(encoding="utf-8"), args.pins) if args.pins else None
    if args.target:
        target = parse_target(args.target, token_env=args.token_env)
        before, after, outputs = scan.live(target, tuple(args.protocol_version or REVISIONS), args.mcpqa_timeout,
                                           set(args.skip_tool))
        snapshots = [before, after]
        findings = scan.live_findings(before, after, outputs)
    else:
        snapshots = [load(Path(args.snapshot).read_text(encoding="utf-8"), args.snapshot)]
        findings = scan.scan(snapshots[0])
    for snapshot in snapshots:  # the surface as first listed, and as listed after use
        findings += scan.check_pins(pins, snapshot) if pins else []
    findings = scan.ordered(findings)
    if args.approve:
        text = json.dumps(scan.pins_of(snapshots[-1]), indent=2, sort_keys=True) + "\n"
        Path(args.approve).write_text(text, encoding="utf-8", newline="\n")
    sys.stdout.write(scan.as_json(findings) if args.format == "json" else scan.report(findings))
    failing = scan.LEVELS[:scan.LEVELS.index(args.fail_on) + 1]
    return 1 if any(f.severity in failing for f in findings) else 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "scan":
            return _scan(args)
        if args.command == "gate":
            return _gate(args)
        if args.command == "snapshot":
            target = parse_target(args.target, token_env=args.token_env)
            text = dumps(take(target, args.protocol_version or REVISIONS, args.mcpqa_timeout))
            if args.output:
                Path(args.output).write_text(text, encoding="utf-8", newline="\n")
            else:
                sys.stdout.write(text)
            return 0
        old = load(Path(args.old).read_text(encoding="utf-8"), args.old)
        new = load(Path(args.new).read_text(encoding="utf-8"), args.new)
    except (SnapshotError, gate.GateError, ValueError, OSError) as error:
        print(f"mcpqa: {error}", file=sys.stderr)
        return 2
    changes = compat.diff(old, new)
    sys.stdout.write(compat.as_json(changes) if args.format == "json" else compat.report(changes))
    failing = compat.SEVERITIES[:compat.SEVERITIES.index(args.fail_on) + 1]
    return 1 if any(c.severity in failing for c in changes) else 0


if __name__ == "__main__":
    sys.exit(main())
