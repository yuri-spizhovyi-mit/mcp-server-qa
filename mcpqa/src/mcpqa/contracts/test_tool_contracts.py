"""Tool contracts: each tool keeps the promises its own schemas make.

Spec, server/tools (2026-07-28 and 2025-11-25): "Servers MUST validate all tool inputs"; "If
an output schema is provided: Servers MUST provide structured results that conform to this
schema"; input validation errors are tool execution errors (`isError: true`), so a model can
correct itself. Schemas are JSON Schema, 2020-12 unless they name another dialect.

- A schema-valid call gets a result within --mcpqa-timeout: `isError` is clean handling (an ID
  may not exist), a JSON-RPC error is not, and a success matches the `outputSchema` (CONT-D1).
- A call the schema forbids is refused with `isError` or -32602 (CONT-D2).
Read-only tools only, unless --allow-writes; the tool named in --slow-call is slow by
declaration and left out (CONT-D6). Inputs come from the schema: boundary values
first, then --contract-examples generated ones, with real IDs harvested from the server's own
results (CONT-D3, CONT-D4). A failure is shrunk to the smallest input that still fails.
"""

from __future__ import annotations

import json
import warnings
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis.errors import HypothesisException

from mcpqa.contracts.inputs import (QUIET, arguments, boundaries, harvest, mutations, schema_problem, valid_base,
                                    validator)
from mcpqa.plugin import not_applicable
from mcpqa.protocol import Session
from mcpqa.tools import is_read_only, listed_tools

_HARVESTED: dict[int, list[str]] = {}  # per session: the server's own strings, gathered once
# Per session: the first call that got no answer. After it nothing more is sent, so the report
# names the input that hung, not whatever Hypothesis shrank to against a server that had stopped.
_SILENT: dict[int, str] = {}
# 2026-07-28: the call needs a client capability mcpqa doesn't declare (it declares none). A
# correct refusal that says nothing about the tool's input contract, so it passes both checks.
NEEDS_CLIENT_CAPABILITY = -32021


def _shown(args: Any) -> str:
    text = json.dumps(args, ensure_ascii=True)
    return text if len(text) <= 200 else text[:200] + "..."


def _problems(tool: dict[str, Any]) -> list[str]:
    found = []
    if problem := schema_problem(tool.get("inputSchema"), must_be_object=True):
        found.append(f"{tool.get('name')}: inputSchema {problem}")
    if "outputSchema" in tool and (problem := schema_problem(tool["outputSchema"], must_be_object=False)):
        found.append(f"{tool.get('name')}: outputSchema {problem}")
    return found


def _callable_tools(session: Session, allow_writes: bool, slow_call: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The tools this run may call, minus those whose schemas can't be used (CONT-D5) and the
    --slow-call tool (CONT-D6)."""
    if "tools" not in session.capabilities:
        not_applicable("the target declares no tools")
    slow = slow_call["name"] if slow_call else None
    tools = [t for t in listed_tools(session) if isinstance(t.get("name"), str) and t["name"] != slow]
    callable_ = [t for t in tools if (allow_writes or is_read_only(t)) and not _problems(t)]
    if not callable_:
        not_applicable("no read-only tool with usable schemas (add --allow-writes to call the others)")
    if id(session) not in _HARVESTED:
        _HARVESTED[id(session)] = harvest(session, [t for t in tools if not _problems(t)])
    return callable_


def _call(session: Session, name: str, args: Any) -> dict[str, Any]:
    if id(session) in _SILENT:
        raise AssertionError(f"not sent: the server stopped answering at {_SILENT[id(session)]}")
    try:
        reply = session.request("tools/call", {"name": name, "arguments": args})
    except TimeoutError as error:
        _SILENT[id(session)] = f"{name} {_shown(args)}"
        raise AssertionError(f"{name}: no answer to {_shown(args)}: {error} (if {name} is slow by design, "
                             "name it in --slow-call and the contract checks leave it out)") from None
    assert isinstance(reply.message, dict), f"{name}: HTTP {reply.status} without a JSON-RPC answer to {_shown(args)}"
    return reply.message


def _valid_answer(tool: dict[str, Any], args: dict[str, Any], message: dict[str, Any]) -> None:
    """CONT-D1, as one assertion with a message that says which promise broke."""
    name = tool["name"]
    if isinstance(error := message.get("error"), dict):
        if error.get("code") == NEEDS_CLIENT_CAPABILITY:
            return
        if error.get("code") == -32603:
            raise AssertionError(f"MUST: {name} crashed (-32603 Internal error) on a schema-valid input: {_shown(args)}")
        raise AssertionError(f"MUST: {name} answered a schema-valid input with JSON-RPC error "
                             f"{error.get('code')} ({error.get('message')}): {_shown(args)}")
    result = message.get("result")
    assert isinstance(result, dict), f"{name}: neither result nor error for {_shown(args)}: {message}"
    if result.get("isError") is True or "outputSchema" not in tool:
        return
    structured = result.get("structuredContent")
    assert structured is not None, (f"MUST: {name} declares an outputSchema but returned no structuredContent "
                                    f"for {_shown(args)}")
    problem = next(iter(validator(tool["outputSchema"]).iter_errors(structured)), None)
    if problem is not None:
        where = "/".join(str(p) for p in problem.absolute_path) or "(the whole result)"
        raise AssertionError(f"MUST: {name}'s structuredContent breaks its outputSchema at {where}: "
                             f"{problem.message[:200]}; input {_shown(args)}")


def _failure(error: BaseException) -> str:
    notes = "\n".join(getattr(error, "__notes__", []))
    return f"{error}\n{notes}".strip()


def test_published_schemas_are_valid(revision: str, session: Session) -> None:
    """Every listed tool's inputSchema is an object schema and both schemas are valid JSON Schema."""
    if "tools" not in session.capabilities:
        not_applicable("the target declares no tools")
    problems = [p for tool in listed_tools(session) for p in _problems(tool)]
    assert not problems, "MUST: tool schemas are JSON Schema; " + "; ".join(problems)


def test_valid_inputs_get_valid_results(revision: str, session: Session, allow_writes: bool,
                                        contract_examples: int, slow_call_option: dict[str, Any] | None) -> None:
    tools, failures, ungenerated = _callable_tools(session, allow_writes, slow_call_option), [], []
    harvested = _HARVESTED[id(session)]
    for tool in tools:
        schema = tool["inputSchema"]
        try:
            base, strategy = valid_base(schema, harvested), arguments(schema, harvested)
        except HypothesisException as error:
            ungenerated.append(f"{tool['name']} ({type(error).__name__})")
            continue
        try:
            for label, args in [("the smallest valid input", base), *boundaries(schema, base)]:
                _valid_answer(tool, args, _call(session, tool["name"], args))

            @settings(QUIET, max_examples=contract_examples)
            @given(strategy)
            def answers_cleanly(args: dict[str, Any]) -> None:
                _valid_answer(tool, args, _call(session, tool["name"], args))

            answers_cleanly()
        except AssertionError as error:
            failures.append(_failure(error))
    if ungenerated and len(ungenerated) == len(tools):
        not_applicable("no input could be generated from these schemas: " + ", ".join(ungenerated))
    if ungenerated:
        warnings.warn("mcpqa: no inputs generated for " + ", ".join(ungenerated), stacklevel=1)
    assert not failures, "\n\n".join(failures)


def test_invalid_inputs_are_refused(revision: str, session: Session, allow_writes: bool,
                                    slow_call_option: dict[str, Any] | None) -> None:
    tools, failures, ungenerated = _callable_tools(session, allow_writes, slow_call_option), [], []
    for tool in tools:
        name, schema = tool["name"], tool["inputSchema"]
        try:
            base = valid_base(schema, _HARVESTED[id(session)])
        except HypothesisException as error:
            ungenerated.append(f"{name} ({type(error).__name__})")
            continue
        for label, args in mutations(schema, base):
            message = _call(session, name, args)
            error, result = message.get("error"), message.get("result")
            if isinstance(error, dict) and error.get("code") in (-32602, NEEDS_CLIENT_CAPABILITY):
                continue
            if isinstance(result, dict) and result.get("isError") is True:
                continue
            if isinstance(error, dict):
                failures.append(f"{name}, {label}: expected isError or -32602, got JSON-RPC error {error.get('code')} "
                                f"({error.get('message')}); input {_shown(args)}")
            else:
                failures.append(f"MUST validate all tool inputs: {name} accepted {label}: {_shown(args)}")
    if ungenerated and len(ungenerated) == len(tools):
        not_applicable("no valid input could be built from these schemas: " + ", ".join(ungenerated))
    assert not failures, "\n".join(failures)


pytestmark = pytest.mark.filterwarnings("default::UserWarning")
