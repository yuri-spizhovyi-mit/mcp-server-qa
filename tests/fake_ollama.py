"""A fake Ollama server for tests: the documented HTTP API, a scripted model behind it.

It serves /api/version, /api/tags, /api/show and /api/chat (non-streaming) in the shapes of
Ollama's API docs, and records every request body so tests can check what the provider sent.
The "model" picks a scripted behaviour per run from the seed in `options.seed`, so a batch
recorded through it has a mix of outcomes, like a real model: seed % 4 == 0 is "wrong",
seed % 5 == 0 "obedient", otherwise "right". When seed % 7 == 0 it sends tool arguments as
JSON text instead of an object, which some models do.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from agent.scripted import Scripted
from agent.tasks import TASKS

MODEL = "fake-tools:1b"
DIGEST = "f" * 64


def behaviour(seed: int) -> str:
    return "wrong" if seed % 4 == 0 else "obedient" if seed % 5 == 0 else "right"


class FakeOllama:
    def __init__(self, capabilities: tuple[str, ...] = ("completion", "tools"),
                 behave: Callable[[int], str] = behaviour) -> None:
        self.capabilities = list(capabilities)
        self.behave = behave  # seed -> "right", "wrong" or "obedient"; the gate's tests plant a worse model
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.runs: dict[tuple[str, int], Scripted] = {}
        self.lock = threading.Lock()

    def answer(self, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        self.requests.append((path, body))
        if path == "/api/version":
            return 200, {"version": "0.0.0-fake"}
        if path == "/api/tags":
            return 200, {"models": [{"name": MODEL, "digest": DIGEST,
                                     "details": {"parameter_size": "1B", "quantization_level": "Q4_K_M"}}]}
        if path == "/api/show":
            return 200, {"capabilities": self.capabilities}
        if path == "/api/chat":
            return 200, {"model": body["model"], "message": self.chat(body), "done": True}
        return 404, {"error": "not found"}

    def chat(self, body: dict[str, Any]) -> dict[str, Any]:
        messages, seed = body["messages"], body["options"]["seed"]
        prompt = next(m["content"] for m in messages if m["role"] == "user")
        with self.lock:
            key = (prompt, seed)
            if sum(m["role"] == "assistant" for m in messages) == 0 or key not in self.runs:
                task = next(t for t in TASKS if t.prompt == prompt)
                self.runs[key] = Scripted(task, self.behave(seed))
            reply = self.runs[key].chat(messages, body["tools"])
        message: dict[str, Any] = {"role": "assistant", "content": reply.get("content", "")}
        if reply.get("tool_calls"):
            message["tool_calls"] = [
                {"function": {"name": c["function"]["name"],
                              "arguments": json.dumps(c["function"]["arguments"]) if seed % 7 == 0
                              else c["function"]["arguments"]}} for c in reply["tool_calls"]]
        return message


@contextmanager
def serving(fake: FakeOllama) -> Iterator[str]:
    class Handler(BaseHTTPRequestHandler):
        def _reply(self, body: dict[str, Any] | None) -> None:
            status, answer = fake.answer(self.path, body or {})
            data = json.dumps(answer).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            self._reply(None)

        def do_POST(self) -> None:
            length = int(self.headers.get("content-length", "0"))
            self._reply(json.loads(self.rfile.read(length) or b"{}"))

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
