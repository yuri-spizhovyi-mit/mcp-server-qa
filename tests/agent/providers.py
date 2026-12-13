"""The model providers that are not scripted (AGT-05): Ollama on the laptop, and its recordings.

- `Ollama`: POST /api/chat on a local Ollama server, `stream: false`, the tools in Ollama's
  function format, `options.seed` per run. Before a batch it reads the server version
  (/api/version), the model's digest (/api/tags) and capabilities (/api/show), and refuses a
  model that doesn't list "tools". Never used in CI: CI has no Ollama and no network.
- `Replay`: gives back the replies recorded in one run, in order, and checks that each request
  it is asked to answer has the recorded SHA-256. The tools run for real against the server,
  so a replay proves the recording still describes this server: if a tool result, a
  description or a schema changed, the request differs and the replay stops with `Drift`
  instead of reporting a number that no longer means anything.

Format of the request and reply: the Ollama API docs, "Generate a chat completion" (read from
the ollama/ollama repository, docs/api.md, 2026-12-13).
"""

from __future__ import annotations

import json
import urllib.request
from typing import Any

from agent.loop import Run, request_sha256

DEFAULT_URL = "http://127.0.0.1:11434"
# Ollama runs on this machine: never send its traffic through a system or environment proxy.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Drift(AssertionError):
    """A replayed run asked the model something the recording never saw."""


class Ollama:
    def __init__(self, model: str, url: str = DEFAULT_URL, *, seed: int = 0, temperature: float | None = None,
                 think: bool | None = False, timeout: float = 600.0) -> None:
        self.model, self.url, self.seed, self.temperature, self.think = model, url.rstrip("/"), seed, temperature, think
        self.timeout = timeout

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        request = urllib.request.Request(self.url + path, data=json.dumps(body).encode("utf-8"),
                                         headers={"content-type": "application/json"}, method="POST")
        with _OPENER.open(request, timeout=self.timeout) as response:
            return json.loads(response.read().decode("utf-8"))

    def _get(self, path: str) -> dict[str, Any]:
        with _OPENER.open(self.url + path, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))

    def describe(self) -> dict[str, Any]:
        """Who answered: recorded in every cassette (plan: model name and version, seed)."""
        version = self._get("/api/version").get("version")
        models = {m["name"]: m for m in self._get("/api/tags").get("models", [])}
        listed = models.get(self.model) or models.get(f"{self.model}:latest")
        if listed is None:
            raise RuntimeError(f"model {self.model} is not pulled on this Ollama server (ollama pull {self.model})")
        shown = self._post("/api/show", {"model": self.model})
        capabilities = shown.get("capabilities") or []
        if "tools" not in capabilities:
            raise RuntimeError(f"model {self.model} does not list tool calling among its capabilities")
        if "thinking" not in capabilities:
            self.think = None  # only a thinking model takes the "think" field
        return {"provider": "ollama", "model": self.model, "digest": listed.get("digest"), "ollama": version,
                "temperature": self.temperature, "think": self.think,
                "parameter_size": (listed.get("details") or {}).get("parameter_size"),
                "quantization": (listed.get("details") or {}).get("quantization_level")}

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
        options: dict[str, Any] = {"seed": self.seed}
        if self.temperature is not None:
            options["temperature"] = self.temperature
        body: dict[str, Any] = {"model": self.model, "messages": messages, "tools": tools, "stream": False,
                                "options": options}
        if self.think is not None:
            body["think"] = self.think
        message = self._post("/api/chat", body).get("message") or {}
        reply: dict[str, Any] = {"content": message.get("content") or ""}
        if message.get("tool_calls"):
            reply["tool_calls"] = [{"function": {"name": c.get("function", {}).get("name"),
                                                 "arguments": c.get("function", {}).get("arguments")}}
                                   for c in message["tool_calls"]]
        return reply


class Replay:
    def __init__(self, run: Run) -> None:
        self.turns = list(run.turns)
        self.at = 0

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
        if self.at >= len(self.turns):
            raise Drift(f"the run asked for turn {self.at + 1}; the recording has {len(self.turns)}")
        turn = self.turns[self.at]
        sha = request_sha256(messages, tools)
        if sha != turn.request_sha256:
            raise Drift(f"turn {self.at + 1}: the request differs from the recorded one "
                        f"(a tool result, description or schema changed since it was recorded)")
        self.at += 1
        return dict(turn.reply)
