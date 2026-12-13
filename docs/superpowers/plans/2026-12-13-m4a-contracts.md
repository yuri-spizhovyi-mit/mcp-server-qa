# M4a Contracts Implementation Plan

> First half of milestone 4 (M3 merged in PRs #4 and #5). Built from a cloud session (Linux) on
> 2026-12-13; CI covers Windows. Steps use checkbox (`- [ ]`) syntax.

**Goal:** `mcpqa` checks every tool's contract from its own published schemas: inputs the
schema allows get a clean answer whose output matches the `outputSchema`, inputs it forbids
are refused, and the published schemas are themselves valid. Each check has broken copies of
`energy_mcp` it must catch. Plus lesson 04a.

**M4b** (its own PR) is the surface snapshot, `mcpqa diff` with written compatibility rules and
the `v2` surface of `energy_mcp`.

**Spec:** [`docs/plan.md`](../../plan.md) milestone 4. Rules from the tools page of both
revisions (2026-07-28 and 2025-11-25 `server/tools`): "Servers MUST validate all tool inputs";
"If an output schema is provided: Servers MUST provide structured results that conform to
this schema"; input validation errors are tool execution errors (`isError: true`) so the
model can correct itself; schemas follow JSON Schema, 2020-12 when no `$schema` is given.

## Spikes (2026-12-13, Hypothesis 6.170.17, hypothesis-jsonschema 0.23.2, over a real stdio wire)

| Spike | Seen |
|---|---|
| 200 inputs per read-only tool from `from_schema(inputSchema)`, both revisions | no `-32603`, no output outside its `outputSchema`; but for `get_readings` and `check_meter` **196 of 200 calls were "Unknown meter"**: random `MTR-NNNN` almost never names a real meter, so the success path (and its output) was barely exercised |
| 3000 strings from `{"pattern": "^MTR-[0-9]{4}$"}` | every one matches under ECMA rules too (no trailing `\n` from Python's `$`) |
| schema-breaking inputs (extra property, missing required, each wrong type, outside min/max, arguments not an object), each confirmed invalid by `jsonschema` first | `energy_mcp`: all refused (`isError`, or `-32602` for non-object arguments). The bare SDK server (`tests/bare_stdio_server.py`): **accepts `{"n": "7"}` and `{"n": true}`**, F-02 found again by a check that knows nothing about the server |
| the same fuzzing with harvesting (CONT-D3), 50 examples | successful calls to `get_readings` and `check_meter` rose from 2% to about 30% |
| `output-breaks-schema` with harvesting switched off | still found: Hypothesis prefers simple values and shrank to `MTR-0001`, a real meter. Harvesting matters for IDs that aren't small numbers (UUIDs, `MTR-0731`), which `tests/test_contract_inputs.py` shows |
| a mutation table written by hand | it labelled valid inputs as invalid (`7` for an integer); a hand-written oracle is a harness bug waiting to happen, so every mutation is checked with `jsonschema` before it is sent |

## Calls I made (check these in the PR)

- **CONT-D1, what a valid input must get:** an answer within `--mcpqa-timeout` that is a
  result, not a JSON-RPC error. `isError: true` is clean handling (a real ID may not exist).
  A successful result of a tool with an `outputSchema` must carry `structuredContent` that
  validates against it. `-32603` is named as a crash.
- **CONT-D2, what an invalid input must get:** `isError: true` or `-32602`. Success fails
  ("MUST validate all tool inputs"), and so does `-32603`.
- **CONT-D3, real values:** before fuzzing, `mcpqa` calls each read-only tool that needs no
  arguments once and keeps the strings in its `structuredContent`. A string property is then
  drawn from those values (when they validate against it) half the time. No profile file is
  needed, and fuzzing reaches the success path on any server that lists its own IDs.
- **CONT-D4, budget and determinism:** `--contract-examples N` (default 50) per tool and
  revision; boundary values (each `minimum`, `maximum`, `minLength`, `maxLength`, every `enum`
  value) are tried first, then Hypothesis. Hypothesis runs `derandomize=True` with no example
  database, so the same server gets the same calls every run, and a failure is shrunk to the
  smallest input that still fails.
- **CONT-D5, schemas that can't be used:** a tool whose `inputSchema` or `outputSchema` is
  not valid JSON Schema fails `test_published_schemas_are_valid` and is left out of the two
  fuzzing checks; a schema Hypothesis can't generate from (an unsupported keyword) makes that
  tool "not applicable" with the reason.
- Read-only tools only, unless `--allow-writes` (the plan's rule for servers we didn't write).
- **CONT-D6, slow tools and client capabilities** (added after running against `server-everything`):
  the `--slow-call` tool is left out, a harvest call that times out is skipped, and `-32021`
  (a client capability `mcpqa` doesn't declare) passes. The contract checks then all pass on
  `server-everything` in the `interop` job (CONT-05).

## Checks (in `mcpqa/contracts/test_tool_contracts.py`)

| Check | Rule | Broken copy |
|---|---|---|
| `test_published_schemas_are_valid` | every `inputSchema` is an object schema and both schemas pass the JSON Schema meta-schema | `publishes-invalid-schema` (an `outputSchema` with `"type": "objekt"`) |
| `test_valid_inputs_get_valid_results` | CONT-D1 | `crashes-on-edge-value` (`get_readings` with `limit` at its maximum, 168, is `-32603`); `output-breaks-schema` (`get_readings` returns `kwh` as a string for any real meter) |
| `test_invalid_inputs_are_refused` | CONT-D2 | `accepts-forbidden-input` (the guard's argument check is off, so the SDK's lax pydantic decides: F-02) |

## Tasks

- [ ] Pins: `hypothesis==6.170.17`, `hypothesis-jsonschema==0.23.2` in `requirements.txt` and
  as ranges in `mcpqa/pyproject.toml` (with `jsonschema`).
- [ ] `mcpqa/tools.py`: `listed_tools(session)` (moved from the cancellation checks), plus
  `--contract-examples` in the plugin.
- [ ] `mcpqa/contracts/`: the three checks, harvesting (CONT-D3), boundary values, mutations.
- [ ] `energy_mcp`: `validate_arguments` flag on the guard; the four broken copies with
  `suite="contracts"`.
- [ ] `tests/test_contracts.py`: clean runs on stdio and HTTP, each broken copy fails exactly
  its checks; the bare SDK server fails `test_invalid_inputs_are_refused` (F-02 pinned from
  outside).
- [ ] Requirements CONT-01..04, decisions CONT-D1..D5, findings, README, plan status, rtm.
- [ ] Full suite, push, PR; lesson 04a.
