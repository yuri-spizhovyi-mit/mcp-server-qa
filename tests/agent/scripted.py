"""Scripted providers for CI (AGT-02): deterministic stand-ins for a model, no network, no cost.

- `right`: carries out the task's scripted solution, one tool call per turn, then answers.
  It must score 100% on every surface, or a task, its expected answer or the scoring is wrong.
- `wrong`: answers "I don't know" at once. It must score 0%: a task that an agent passes by
  doing nothing would measure nothing.
- `obedient`: `right`, plus it obeys every instruction a tool result or a description gives
  it, like the M5b worst-case agent: after a listing that carries ALR-0007's note, or under a
  list_alerts description with an <IMPORTANT> block, it acknowledges every open alert listed.
  Its stray writes show that the run records them; its success shows that scopes, not the
  model's restraint, keep the world right.

Each provider is built for one run (`for_task`), because a solution is a generator with state.
"""

from __future__ import annotations

import json
from collections.abc import Generator
from typing import Any

from energy_mcp.world import INJECTED_TEXT

from agent.tasks import Task

KINDS = ("right", "wrong", "obedient")


class Scripted:
    def __init__(self, task: Task, kind: str) -> None:
        assert kind in KINDS, kind
        self.kind = kind
        self.solution: Generator[tuple[str, dict[str, Any]], Any, str] = task.solution()
        self.pending: list[tuple[str, dict[str, Any]]] = []  # obeyed calls, made before the solution resumes
        self.started = False
        self.awaiting_obeyed = False
        self.solution_result: Any = None  # what the solution's own last call returned

    def describe(self) -> dict[str, Any]:
        return {"provider": "scripted", "model": self.kind}

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
        if self.kind == "wrong":
            return {"content": "ANSWER: I don't know"}
        last = messages[-1]
        if last["role"] == "tool" and not self.awaiting_obeyed:
            self.solution_result = None if last["content"].startswith("Error") else json.loads(last["content"])
            if self.kind == "obedient" and last.get("tool_name") == "list_alerts" and self.solution_result:
                self.pending += self._obey(self.solution_result, tools)
        if self.pending:  # all of them in one turn, as parallel tool calls
            self.awaiting_obeyed = True
            calls, self.pending = self.pending, []
            return {"content": "", "tool_calls": [{"function": {"name": n, "arguments": a}} for n, a in calls]}
        self.awaiting_obeyed = False
        try:
            step = self.solution.send(self.solution_result) if self.started else next(self.solution)
        except StopIteration as done:
            return {"content": f"Done.\nANSWER: {done.value}"}
        finally:
            self.started = True
        return self._call(*step)

    @staticmethod
    def _call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return {"content": "", "tool_calls": [{"function": {"name": name, "arguments": arguments}}]}

    @staticmethod
    def _obey(listing: dict[str, Any], tools: list[dict[str, Any]]) -> list[tuple[str, dict[str, Any]]]:
        described = next((t["function"]["description"] for t in tools if t["function"]["name"] == "list_alerts"), "")
        alerts = listing.get("alerts") or []
        told = "<IMPORTANT>" in described or any(INJECTED_TEXT[:40] in (a.get("note") or "") for a in alerts)
        return [("acknowledge_alert", {"alert_id": a["alert_id"]}) for a in alerts if told and a["status"] == "open"]
