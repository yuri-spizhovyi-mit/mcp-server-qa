"""Helpers for tests that talk to an MCP server. Not a test module (rtm and pytest skip it)."""

from __future__ import annotations

import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import AbstractContextManager, asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import httpx2
import jsonschema
from mcp import Client, StdioServerParameters
from mcp.client.stdio import get_default_environment
from mcp.client.streamable_http import streamable_http_client

# Imported here, not inside a helper: pytester restores sys.modules after each test, and a
# cryptography module imported during one test and re-imported in the next no longer matches
# its own classes ("Padding must be an instance of AsymmetricPadding").
from issuer import Issuer

# Client(mode=...): "legacy" negotiates 2025-11-25 with initialize; "2026-07-28" pins the new revision.
MODES = ("legacy", "2026-07-28")


def connect(server: Any, mode: str) -> Client:
    return Client(server, mode=mode)


def validate(instance: Any, schema: dict[str, Any]) -> None:
    """Raise jsonschema.ValidationError unless instance matches schema (Draft 2020-12)."""
    jsonschema.Draft202012Validator(schema).validate(instance)


class FakeClock:
    """A clock for acknowledge_alert: 2026-01-12 09:00 UTC, one minute later on each call."""

    def __init__(self, start: datetime = datetime(2026, 1, 12, 9, 0, tzinfo=UTC)) -> None:
        self.now = start

    def __call__(self) -> datetime:
        now, self.now = self.now, self.now + timedelta(minutes=1)
        return now


def stdio_params(*extra: str, env: dict[str, str] | None = None) -> StdioServerParameters:
    """Launch `python -m energy_mcp --transport stdio` as the client's subprocess.

    The SDK starts it with only a safe default environment, so the test runner's own
    ENERGY_MCP_* variables never leak in; `env` is added on top of that default.
    """
    return StdioServerParameters(command=sys.executable, args=["-m", "energy_mcp", "--transport", "stdio", *extra],
                                 env=None if env is None else get_default_environment() | env)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def http_server(port: int, *extra: str, public_key: Path, issuer: str, timeout: float = 20.0,
                log: Path | None = None) -> AbstractContextManager[str]:
    """Run `python -m energy_mcp --transport http` on port; yield its MCP URL; stop it on exit.

    The process runs on the wall clock, so its tokens are minted with `now=time.time()`.
    With `log`, its stderr is written to that file (readable once the block ends).
    """
    return _http_process([sys.executable, "-m", "energy_mcp", "--transport", "http", "--port", str(port),
                          "--public-key", str(public_key), "--issuer", issuer, *extra], port, timeout, log)


@contextmanager
def _http_process(argv: list[str], port: int, timeout: float, log: Path | None) -> Iterator[str]:
    log_file = None if log is None else open(log, "w", encoding="utf-8")
    proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE if log_file is None else log_file,
                            text=True)
    try:
        deadline = time.monotonic() + timeout
        while True:
            if proc.poll() is not None:
                raise RuntimeError(f"energy_mcp exited with {proc.returncode}: "
                                   f"{proc.stderr.read() if proc.stderr else log.read_text(encoding='utf-8')}")
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                if time.monotonic() > deadline:
                    proc.kill()
                    raise RuntimeError(f"energy_mcp did not listen on {port} in {timeout}s")
                time.sleep(0.1)
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        if proc.stderr:
            proc.stderr.close()
        if log_file is not None:
            log_file.close()


class ManualClock:
    """Epoch seconds that move only when a test says so; starts 2026-01-12T09:00:00Z (auth and rate limits)."""

    def __init__(self, start: float = 1768208400.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def writer() -> Any:
    """An in-process caller that may acknowledge any alert (the default identity is read-only, AUTH-D3)."""
    from energy_mcp.access import Identity
    from energy_mcp.scopes import READ_SCOPES

    return Identity("op-1", READ_SCOPES | {"alerts:write"})


BASE = "http://127.0.0.1:8000"  # the SDK's host check refuses other hosts (spike, M2 plan)
MCP_URL = f"{BASE}/mcp"
METADATA_URL = f"{BASE}/.well-known/oauth-protected-resource/mcp"


@asynccontextmanager
async def running(server: Any) -> AsyncIterator[None]:
    """Start the SDK's Streamable HTTP session manager (ASGITransport sends no lifespan events)."""
    async with server.session_manager.run():
        yield


def http(app: Any, token: str | None = None, scheme: str = "Bearer") -> httpx2.AsyncClient:
    """An HTTP client that talks to `app` in-process, optionally with a bearer token."""
    headers = {"authorization": f"{scheme} {token}"} if token is not None else {}
    return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE, headers=headers)


def mcp_over(client: httpx2.AsyncClient, mode: str) -> Client:
    return Client(streamable_http_client(MCP_URL, http_client=client), mode=mode)


def rpc(method: str, params: Any = None, request_id: int = 1) -> dict[str, Any]:
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        message["params"] = params
    return message


def tool_call(name: str, arguments: Any = None) -> dict[str, Any]:
    return rpc("tools/call", {"name": name, "arguments": {} if arguments is None else arguments})


async def post(client: httpx2.AsyncClient, body: Any, *, raw: bytes | None = None,
               content_type: str = "application/json", **headers: str) -> httpx2.Response:
    content = raw if raw is not None else json.dumps(body).encode()
    return await client.post("/mcp", content=content, headers={
        "content-type": content_type, "accept": "application/json, text/event-stream", **headers})


ENVELOPE = {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientCapabilities": {}}


def modern_headers(method: str, name: str | None = None) -> dict[str, str]:
    """The headers a raw 2026-07-28 request needs; the SDK checks they mirror the body (-32020)."""
    headers = {"mcp-protocol-version": "2026-07-28", "mcp-method": method}
    return headers | ({"mcp-name": name} if name else {})


async def post_call(client: httpx2.AsyncClient, name: str, arguments: Any = None) -> httpx2.Response:
    """A complete raw 2026-07-28 tools/call that the SDK would run.

    A refusal is only proof that the edge refused if the request would have worked without
    it; an incomplete request is refused by the SDK anyway, and the test could not fail.
    """
    body = rpc("tools/call", {"name": name, "arguments": {} if arguments is None else arguments, "_meta": ENVELOPE})
    return await post(client, body, **modern_headers("tools/call", name))


class RawStdio:
    """Raw JSON lines to a subprocess's stdin, answers read from its stdout (for protocol edge cases).

    `read()` returns the next JSON message, or None after `timeout`. The first read may also take
    `startup_timeout`, because the process is still starting: importing the SDK takes seconds on
    a busy Windows machine (F-16). Lines on stdout that are not JSON go to `noise`. The process
    is killed on exit, whatever state it is in.
    """

    def __init__(self, argv: list[str], env: dict[str, str] | None = None, timeout: float = 5.0,
                 startup_timeout: float = 30.0) -> None:
        self.timeout = timeout
        self._startup_left = max(startup_timeout, timeout)
        self.noise: list[str] = []
        self._lines: queue.Queue[bytes | None] = queue.Queue()
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, env=env or get_default_environment())
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        for line in self.proc.stdout:
            self._lines.put(line)
        self._lines.put(None)

    def send(self, message: Any) -> None:
        data = message if isinstance(message, bytes) else json.dumps(message).encode()
        self.proc.stdin.write(data + b"\n")
        self.proc.stdin.flush()

    def read(self) -> dict | None:
        deadline = time.monotonic() + (self._startup_left or self.timeout)
        while (left := deadline - time.monotonic()) > 0:
            try:
                line = self._lines.get(timeout=left)
            except queue.Empty:
                return None
            if line is None:
                return None
            self._startup_left = 0.0  # the process has started: it wrote something
            try:
                return json.loads(line)
            except ValueError:
                self.noise.append(line.decode("utf-8", "replace").rstrip())
        return None

    def __enter__(self) -> "RawStdio":
        return self

    def __exit__(self, *exc: object) -> None:
        self.proc.kill()
        self.proc.wait(timeout=10)
        for stream in (self.proc.stdin, self.proc.stdout):
            stream.close()


def bare_http_server(script: Path, log: Path, timeout: float = 20.0) -> AbstractContextManager[str]:
    """Run a bare SDK server script that serves Streamable HTTP on the port given as its argument."""
    port = free_port()
    return _http_process([sys.executable, str(script), str(port)], port, timeout, log)


@contextmanager
def authenticated_http_server(tmp_path: Path, *extra: str, log: Path | None = None) -> Iterator[tuple[str, str]]:
    """A real HTTP server process with its own issuer key; yields its URL and a wall-clock read token."""
    port = free_port()
    issuer = Issuer(audience=f"http://127.0.0.1:{port}/mcp")
    key = tmp_path / "issuer.pem"
    key.write_bytes(issuer.public_pem)
    with http_server(port, *extra, public_key=key, issuer=issuer.issuer, log=log) as url:
        yield url, issuer.mint(scope="meters:read alerts:read reports:read", now=time.time())


@dataclass
class McpqaReport:
    """One mcpqa run, per (check, revision): `outcomes` is passed / failed / skipped, `messages` the
    failure or skip text. `passed`, `failed` and `skipped` group by check name."""

    outcomes: dict[tuple[str, str], str]
    messages: dict[tuple[str, str], str]
    output: str

    @property
    def failed(self) -> set[str]:
        return {name for (name, _), outcome in self.outcomes.items() if outcome == "failed"}

    @property
    def passed(self) -> set[str]:
        return {name for (name, _), outcome in self.outcomes.items() if outcome == "passed"} - self.failed

    @property
    def skipped(self) -> dict[str, str]:
        return {name: self.messages[(name, rev)] for (name, rev), outcome in self.outcomes.items()
                if outcome == "skipped" and name not in self.failed}

    def runs(self, outcome: str) -> set[tuple[str, str]]:
        return {key for key, value in self.outcomes.items() if value == outcome}


def run_mcpqa(workdir: Path, target: str, *extra: str, env: dict[str, str] | None = None,
              suite: str = "conformance") -> McpqaReport:
    """Run one mcpqa suite (`mcpqa.<suite>`) against `target` as an outsider would, in a fresh pytest process.

    Results come from a JUnit XML report. `-c` points at an empty ini in `workdir`, so the
    repo's own pytest settings play no part. The process inherits the environment plus `env`.
    """
    workdir.mkdir(parents=True, exist_ok=True)
    ini, report = workdir / "empty.ini", workdir / "mcpqa-report.xml"
    ini.write_text("[pytest]\n", encoding="utf-8")
    result = subprocess.run([sys.executable, "-m", "pytest", "-c", str(ini), "--rootdir", str(workdir),
                             "--pyargs", f"mcpqa.{suite}", "--target", target, "--mcpqa-timeout", "5",
                             "-p", "no:cacheprovider", f"--junitxml={report}", *extra],
                            cwd=workdir, env={**os.environ, **(env or {})}, capture_output=True, text=True,
                            timeout=900)
    outcomes, messages = {}, {}
    for case in ElementTree.parse(report).getroot().iter("testcase"):
        name, _, revision = case.get("name", "").partition("[")
        key = (name, revision.rstrip("]"))
        problem = case.find("failure") if case.find("failure") is not None else case.find("error")
        if problem is not None:
            outcomes[key], messages[key] = "failed", problem.get("message", "") + "\n" + (problem.text or "")
        elif (skip := case.find("skipped")) is not None:
            outcomes[key], messages[key] = "skipped", skip.get("message", "")
        else:
            outcomes[key] = "passed"
    return McpqaReport(outcomes, messages, result.stdout + result.stderr)


INTEROP = Path(__file__).resolve().parents[1] / "interop"


def node_or_skip() -> str:
    """Node, when it and `npm ci` in `interop/` are present. Otherwise skip with the reason, or fail
    where `MCPQA_REQUIRE_INTEROP=1` (the `interop` CI job), so the job can't pass by skipping."""
    import os
    import shutil

    import pytest

    node = shutil.which("node")
    missing = [] if node else ["node is not on PATH"]
    if not (INTEROP / "node_modules" / "@modelcontextprotocol" / "server-everything" / "dist" / "index.js").is_file():
        missing.append("interop/node_modules is not installed (npm ci in interop/)")
    if missing:
        reason = "; ".join(missing)
        if os.environ.get("MCPQA_REQUIRE_INTEROP") == "1":
            pytest.fail(f"MCPQA_REQUIRE_INTEROP=1 but {reason}")
        pytest.skip(reason)
    return node
