"""Cassettes: recorded agent runs, one JSON object per line (AGT-05).

The first line is the header: the provider as `describe()` gave it (for Ollama: model, digest,
Ollama version, temperature), the base seed, the turn limit, the SHA-256 of each tool surface
as the model saw it, and of the task list. Every other line is one `Run`. A batch appends one
line per finished run and flushes, so an interrupted overnight batch resumes where it stopped
and loses at most the run in progress.

A recording is *fresh* for a surface only if that surface's hash is unchanged (the plan's gate
rule for M7); `replay_all` checks more than that: every turn's request must match.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import anyio
from energy_mcp.server import build_server
from mcp import Client
from mcpqa.surface import model_view_sha256

from agent.loop import MAX_TURNS, Run, run_task
from agent.providers import Drift, Replay
from agent.tasks import BY_ID, TASKS
from mcpqa import gate

FORMAT = 1
SURFACE_NAMES = {"clear": "v1", "vague": "vague", "loose": "loose", "poisoned": "poisoned"}


def _sha(value: Any) -> str:
    text = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def surface_sha256(surface: str) -> str:
    """What a model reads of the tools on this surface, hashed as `mcpqa gate` hashes a snapshot."""
    async def tools() -> list[dict[str, Any]]:
        async with Client(build_server(surface=surface, check_step_seconds=0), mode="2026-07-28") as client:
            return [{"name": t.name, "description": t.description, "inputSchema": t.input_schema}
                    for t in (await client.list_tools()).tools]
    return model_view_sha256(anyio.run(tools))


def tasks_sha256() -> str:
    return _sha([[t.id, t.prompt, sorted(t.targets), t.answer and [t.answer.kind, t.answer.value]] for t in TASKS])


def synthetic(head: dict[str, Any]) -> bool:
    """A recording from the fake Ollama: it shows the harness and measures no model (AGT-D8). The
    report says so, and `mcpqa gate` doesn't count it as fresh. One rule, the gate's."""
    return gate.synthetic(head)


def header(provider: dict[str, Any], base_seed: int, surfaces: list[str]) -> dict[str, Any]:
    return {"cassette": FORMAT, "provider": provider, "base_seed": base_seed, "max_turns": MAX_TURNS,
            "surfaces": {s: surface_sha256(s) for s in surfaces}, "tasks_sha256": tasks_sha256()}


def read(path: Path) -> tuple[dict[str, Any], list[Run]]:
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not lines or lines[0].get("cassette") != FORMAT:
        raise ValueError(f"{path} is not an agent cassette (format {FORMAT})")
    return lines[0], [Run.from_json(line["run"]) for line in lines[1:]]


def append(path: Path, run: Run) -> None:
    with path.open("a", encoding="utf-8", newline="\n") as out:
        out.write(json.dumps({"run": run.to_json()}, ensure_ascii=False, sort_keys=True) + "\n")
        out.flush()


def cut_partial(path: Path) -> bool:
    """Drop a last line cut off mid-write (the batch was stopped while appending). True if one was."""
    data = path.read_bytes()
    if not data or data.endswith(b"\n"):
        return False
    path.write_bytes(data[: data.rfind(b"\n") + 1])
    return True


def start(path: Path, head: dict[str, Any]) -> None:
    path.write_text(json.dumps(head, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def stale_surfaces(head: dict[str, Any]) -> list[str]:
    """Surfaces whose tools changed since the recording."""
    return [s for s, sha in head["surfaces"].items() if surface_sha256(s) != sha]


async def replay(run: Run) -> Run:
    """Run the task again, the model's replies taken from the recording; the tools run for real."""
    provider = Replay(run)
    try:
        again = await run_task(BY_ID[run.task], provider, run.surface, run.attempt, run.seed)
    except BaseExceptionGroup as group:  # the client's task group wraps what the model raised
        drift = group.subgroup(Drift)
        if drift is None:
            raise
        while isinstance(drift, BaseExceptionGroup):
            drift = drift.exceptions[0]
        raise drift from None
    if provider.at != len(run.turns):
        raise Drift(f"{run.task}/{run.surface}/{run.attempt}: finished after {provider.at} of {len(run.turns)} turns")
    return again


def replay_all(runs: list[Run]) -> Iterator[tuple[Run, Run]]:
    for run in runs:
        yield run, anyio.run(replay, run)
