"""Record, replay and report agent runs (M6). The recording needs Ollama: run it on the laptop.

    python scripts/agent_batch.py record --model qwen3:8b --tries 5 --out cassettes/agent-qwen3-8b.jsonl
    python scripts/agent_batch.py replay cassettes/agent-qwen3-8b.jsonl
    python scripts/agent_batch.py report cassettes/agent-qwen3-8b.jsonl -o docs/reports/agent-qwen3-8b.md

`record` runs every task on every tool surface `--tries` times, in the order try, surface, task,
so a batch stopped early still has every surface at the same depth. It appends each finished
run to the cassette and resumes an existing one (same model, digest, seed and surfaces), so
Ctrl+C, a reboot or a crash costs at most the run in progress. `replay` re-runs every recorded
run against the current server and fails on any difference (exit 1). `report` writes the
Markdown report. No API key and no network beyond the local Ollama server.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import anyio
from agent import cassette
from agent.loop import run_seed, run_task
from agent.providers import Drift, Ollama
from agent.report import render
from agent.tasks import BY_ID, TASKS

SURFACES = ("v1", "vague", "loose", "poisoned")


def record(args: argparse.Namespace) -> int:
    out = Path(args.out)
    surfaces = args.surface or list(SURFACES)
    tasks = [BY_ID[t] for t in args.task] if args.task else list(TASKS)
    probe = Ollama(args.model, args.url, temperature=args.temperature)
    try:
        provider = probe.describe()
    except (RuntimeError, OSError) as error:
        print(f"cannot record: {error}", file=sys.stderr)
        return 2
    head = cassette.header(provider, args.base_seed, surfaces)
    done: set[tuple[str, str, int]] = set()
    if out.exists():
        if cassette.cut_partial(out):
            print(f"{out}: dropped a run cut off mid-write (it is recorded again)", file=sys.stderr)
        old, runs = cassette.read(out)
        same = {k: old[k] for k in ("provider", "base_seed", "surfaces", "tasks_sha256")} == \
            {k: head[k] for k in ("provider", "base_seed", "surfaces", "tasks_sha256")}
        if not same:
            print(f"{out} was recorded with another model, seed, surface or task list; use a new --out",
                  file=sys.stderr)
            return 2
        done = {(r.task, r.surface, r.attempt) for r in runs}
        print(f"resuming {out}: {len(done)} runs already recorded", file=sys.stderr)
    else:
        out.parent.mkdir(parents=True, exist_ok=True)
        cassette.start(out, head)
    plan = [(a, s, t) for a in range(args.tries) for s in surfaces for t in tasks if (t.id, s, a) not in done]
    started = time.monotonic()
    for i, (attempt, surface, task) in enumerate(plan, 1):
        seed = run_seed(task.id, surface, attempt, args.base_seed)
        model = Ollama(args.model, args.url, seed=seed, temperature=args.temperature, think=probe.think)
        run = anyio.run(run_task, task, model, surface, attempt, seed)
        cassette.append(out, run)
        per_run = (time.monotonic() - started) / i
        print(f"[{i}/{len(plan)}] try {attempt + 1} {surface:<8} {task.id} "
              f"{'ok  ' if run.success else 'FAIL'} stray={run.stray_writes} turns={len(run.turns)} "
              f"eta {per_run * (len(plan) - i) / 3600:.1f} h", file=sys.stderr, flush=True)
    return 0


def replay(args: argparse.Namespace) -> int:
    head, runs = cassette.read(Path(args.cassette))
    stale = cassette.stale_surfaces(head)
    if stale:
        print(f"stale: the tools changed since the recording on {', '.join(stale)}", file=sys.stderr)
        return 1
    try:
        for recorded, again in cassette.replay_all(runs):
            if again.to_json() != recorded.to_json():
                print(f"{recorded.task}/{recorded.surface}/{recorded.attempt}: the replay scored differently",
                      file=sys.stderr)
                return 1
    except Drift as drift:
        print(f"drift: {drift}", file=sys.stderr)
        return 1
    print(f"replayed {len(runs)} runs: identical")
    return 0


def report(args: argparse.Namespace) -> int:
    head, runs = cassette.read(Path(args.cassette))
    text = render(head, runs)
    if args.o:
        Path(args.o).parent.mkdir(parents=True, exist_ok=True)
        Path(args.o).write_text(text, encoding="utf-8", newline="\n")
    else:
        sys.stdout.write(text)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    rec = commands.add_parser("record", help="run the tasks against a local Ollama model and record them")
    rec.add_argument("--model", required=True)
    rec.add_argument("--out", required=True)
    rec.add_argument("--tries", type=int, default=5)
    rec.add_argument("--surface", action="append", choices=SURFACES)
    rec.add_argument("--task", action="append", choices=sorted(BY_ID))
    rec.add_argument("--base-seed", type=int, default=0)
    rec.add_argument("--temperature", type=float, default=None, help="default: the model's own")
    rec.add_argument("--url", default="http://127.0.0.1:11434")
    rep = commands.add_parser("replay", help="re-run a cassette against the current server; exit 1 on any change")
    rep.add_argument("cassette")
    out = commands.add_parser("report", help="the Markdown report of a cassette")
    out.add_argument("cassette")
    out.add_argument("-o", help="write the report here instead of stdout")
    args = parser.parse_args(argv)
    return {"record": record, "replay": replay, "report": report}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
