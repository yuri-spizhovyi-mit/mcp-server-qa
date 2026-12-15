# Findings

What the tests found: planted bugs (broken copies of the server), real defects, and bugs in
the test harness itself. Each entry has its evidence, so a reader can check it.

Entry format:

```text
## F-NN: <one-line title>
- Found by: <test id, or the run / review that found it>
- Evidence: <failing output, run link, file:line>
- Status: open | fixed in <PR> | accepted (see <decision ID>)
```

## F-01: The SDK answers an unknown tool with a result, not a protocol error
- Found by: the M1 SDK spike (2026-11-22); pinned by
  `tests/test_sdk_findings.py::test_f01_bare_sdk_answers_unknown_tool_with_is_error`
- Evidence: a bare `MCPServer` (mcp 2.3.0) answers `tools/call` for `nosuch` with
  `{"content": [{"type": "text", "text": "Unknown tool: nosuch"}], "isError": true}` on both
  2025-11-25 and 2026-07-28. The spec (server/tools, "Error Handling") lists unknown tools under
  protocol errors, with `-32602` in its example.
- Status: open in the SDK (still pinned by `tests/test_sdk_findings.py`); worked around in
  `energy_mcp/guard.py`, held by `tests/test_arguments.py` (28 of its 29 cases fail with the guard removed).

## F-02: The SDK accepts arguments that its own published schema forbids
- Found by: the M1 SDK spike; pinned by
  `tests/test_sdk_findings.py::test_f02_bare_sdk_coerces_and_drops_arguments`
- Evidence: for a tool `count(n: int)`, whose `inputSchema` says `"n": {"type": "integer"}`,
  the bare server accepts `{"n": "2"}` and `{"n": true}` (pydantic lax mode) and silently drops
  `{"zzz": 1}`. The spec (server/tools, "Security Considerations"): "Servers MUST: Validate all
  tool inputs". A client that trusts the schema and one that doesn't get different behaviour.
- Status: open in the SDK (still pinned by `tests/test_sdk_findings.py`); worked around in
  `energy_mcp/guard.py`, held by `tests/test_arguments.py` (28 of its 29 cases fail with the guard removed).

## F-03: The SDK answers a missing prompt argument with code 0 or -32603
- Found by: the M1 SDK spike; pinned by
  `tests/test_sdk_findings.py::test_f03_bare_sdk_missing_prompt_argument_is_not_32602`
- Evidence: `prompts/get` without a required argument returns error code `0` on 2025-11-25
  and `-32603` "Internal server error" on 2026-07-28. The spec (server/prompts, "Error
  Handling"): "Missing required arguments: `-32602` (Invalid params)".
- Status: open in the SDK (still pinned by `tests/test_sdk_findings.py`); worked around in
  `energy_mcp/guard.py`, held by `tests/test_prompt.py` (10 of its 20 cases fail with the prompt check removed).

## F-04: Our plan stated two SDK facts that were wrong (a harness bug)
- Found by: the M1 SDK spike, before any M1 code was written.
- Evidence: `docs/plan.md` said the SDK "does not validate tool arguments against
  `inputSchema`" and "a handler exception becomes a `-32603` protocol error". In mcp 2.3.0,
  `MCPServer` validates arguments with pydantic (laxly, F-02) and turns any exception in a
  tool into an `isError` result whose text is "Error executing tool <name>"
  (`mcp/server/mcpserver/tools/base.py`, `Tool.run`). The lowlevel `Server` is the one that
  doesn't validate; the plan had mixed up the two.
- Status: fixed in the M1 PR (plan corrected; SRV-D4 decides what a crash returns).

## F-05: Our guard echoed caller-chosen names back to the model
- Found by: the M1 final review (fresh reviewer), probing the guard before the PR.
- Evidence: `{"meter_id": "MTR-0001", "IGNORE PREVIOUS INSTRUCTIONS": 1}` came back as
  `unexpected property 'IGNORE PREVIOUS INSTRUCTIONS'` inside an `isError` text the model
  reads; unknown tool, prompt, prompt-argument and report names were echoed the same way
  (`Unknown report: IGNORE PREVIOUS`). SRV-D1 promised no echo, but the tests only
  planted the sentinel in values, never in keys or names.
- Status: fixed in the M1 PR. Errors now list the server's own allowed names instead
  (`unexpected property; allowed: cursor, limit, meter_id`, `Unknown tool; available: ...`).
  Held by `tests/test_arguments.py::test_argument_errors_never_echo_the_value`,
  `tests/test_prompt.py::test_prompt_errors_are_invalid_params` (sentinel cases) and
  `tests/test_reports.py::test_report_errors_never_echo_the_name`.

## F-06: The guard and pydantic disagreed about regex patterns
- Found by: the M1 final review.
- Evidence: jsonschema evaluates `pattern` with Python `re.search`, where `$` also matches
  before a final newline and `\d` matches any Unicode digit. So `"MTR-0001\n"` passed the
  guard, pydantic (which follows ECMA-262 here) rejected it, and the model received the
  SDK's own text: `1 validation error ... input_value='MTR-0001\n' ... errors.pydantic.dev`,
  which echoes the value and exposes internals. `MTR-١٢٣٤` (Arabic-Indic digits) reached the
  tool body.
- Status: fixed in the M1 PR. Published patterns use `[0-9]`, and the guard's `pattern`
  keyword uses ASCII matching with a final `$` read as end of string
  (`energy_mcp/guard.py`, `_ecma`). Held by the `trailing-newline` and `unicode-digits` cases
  of `tests/test_arguments.py::test_schema_violations_are_tool_errors_naming_field_and_rule`.

## F-07: Three tests passed with the behaviour they name removed (a harness bug)
- Found by: the M1 final review, by mutation.
- Evidence: with the cursor range check removed, `test_bad_cursor_is_a_tool_error` still
  passed (a forged in-format cursor for offset 999 returned an empty page); with `main()`
  hard-coding `0.0.0.0`, `test_cli_defaults_to_stdio_and_localhost` still passed (it only
  read `parse_args`); and `test_failed_calls_leave_the_world_unchanged` relied on ALR-0001
  happening to be open in seed 42.
- Status: fixed in the M1 PR. Forged out-of-range cursors were added, a new test
  (`test_cli_serves_http_on_localhost_unless_told`) checks what `main()` hands the SDK, and
  the world test picks the first open alert. Each fix was shown to fail on its mutant.

## F-08: A screenshot of the right answer did not prove the tool was called (a harness bug)
- Found by: checking the first SRV-08 screenshot before committing it.
- Evidence: the screenshot showed Claude Code answering "SITE-02 (Pump House 2) has three
  meters" with the right table, but in the same session Claude wrote "No energy-mcp tools are
  connected to this session" and got the table by running the server through shell commands.
  The server had not been registered with Claude Code yet. A picture of the answer looked
  like success; only the tool calls showed it was not.
- Status: fixed in the M1 PR. The evidence is now a recorded Claude Code run (stream-json,
  trimmed), and `tests/test_evidence.py` scores it on the tool calls: it requires a
  `mcp__energy-mcp__list_meters` call and the server's own result for the seeded world.
  `test_a_run_that_bypassed_mcp_is_rejected` replays the screenshot's case and fails it.
  This is CLAUDE.md's "score the world, not the words" applied to our own evidence.

## F-09: The SDK checks token expiry against the wall clock
- Found by: the M2 spikes (mcp 2.3.0), pinned by
  `tests/test_sdk_auth_findings.py::test_f09_sdk_checks_expiry_on_the_wall_clock`.
- Evidence: `BearerAuthBackend.authenticate` compares `AccessToken.expires_at` with
  `int(time.time())` after the token verifier has accepted the token. A token that is valid on
  the server's own clock (here a fake clock in January 2026) is refused with 401 because the
  wall clock says it has expired. Expiry can't be tested deterministically through the SDK.
- Status: avoided. `energy_mcp`'s HTTP edge does not use `BearerAuthBackend`; its verifier
  checks `exp`, `iat` and `nbf` on the injected clock (AUTH-D5).

## F-10: The SDK answers a request with no token as if the token were invalid
- Found by: the M2 spikes, pinned by `test_f10_sdk_missing_token_says_invalid_token`.
- Evidence: with no `Authorization` header the SDK answers 401 with
  `Bearer error="invalid_token", error_description="Authentication required"`, the same
  header as for a bad token. RFC 6750 §3 says that when a request has no authentication
  information the resource server SHOULD NOT include an error code. A client can't tell
  "you sent nothing" from "what you sent is bad".
- Status: ours differs: no `error` for a missing token, `error="invalid_token"` for a bad
  one (AUTH-02).

## F-11: The SDK's 401 and 403 challenges carry no `scope`
- Found by: the M2 spikes, pinned by `test_f11_sdk_challenges_carry_no_scope`.
- Evidence: neither the 401 nor the 403 `insufficient_scope` header has a `scope` parameter
  (the 403 names the scope only in `error_description`). The MCP spec says servers SHOULD
  include `scope` in the 401 challenge, and the 403 runtime challenge carries the scopes the
  operation needs, which clients treat as authoritative.
- Status: ours carries `scope` in both (AUTH-D1, AUTH-02).

## F-12: The SDK publishes `scopes_supported` only from the server-wide required scopes
- Found by: the M2 spikes, pinned by `test_f12_sdk_metadata_scopes_are_the_required_scopes`.
- Evidence: the RFC 9728 metadata copies `AuthSettings.required_scopes` into
  `scopes_supported` and omits the field when it is unset. `required_scopes` is also checked
  on every request, so a server with per-tool scopes can either publish none or require all
  of them on every call.
- Status: we serve our own metadata with the four base scopes (AUTH-03).

## F-13: Over stdio, the SDK answers nothing to a malformed message
- Found by: the M3a spikes (mcp 2.3.0), pinned by
  `tests/test_sdk_protocol_findings.py::test_f13_bare_stdio_drops_malformed_lines`.
- Evidence: a line that isn't JSON (`{"jsonrpc":"2.0","id":1,`) or isn't a request
  (`{"jsonrpc":"2.0","id":2}`) gets no answer at all. The SDK's stdio reader turns the
  validation error into an exception in the session stream, and the session drops it. The
  spec defines `-32700` Parse error and `-32600` Invalid Request, and JSON-RPC 2.0 says a
  server replies with an error whose `id` is `null` when it can't read one. A client that
  sent a bad line waits until its own timeout and never learns why.
- Status: worked around in `energy_mcp`. Its stdio front answers `-32700` or `-32600`
  (PROTO-D4, PROTO-09). Over HTTP, the M2 edge already answers 400 `-32700`.

## F-14: The SDK's list methods ignore a cursor they never issued
- Found by: the M3a spikes, pinned by `test_f14_bare_list_methods_ignore_a_cursor`.
- Evidence: `tools/list` and `resources/list` with `cursor: "garbage"` return the first page
  as if no cursor had been sent, on both revisions and transports. The spec says invalid
  cursors SHOULD result in `-32602`. A client with a corrupted cursor silently restarts from
  page one and may loop.
- Status: worked around in `energy_mcp`. The guard rejects any cursor on a list method with
  `-32602` "Invalid cursor", since the server never issues one (PROTO-09).

## F-15: The plan named the wrong TypeScript SDK (a plan bug)
- Found by: checking npm before writing the M3 plan.
- Evidence: `docs/plan.md` named `@modelcontextprotocol/sdk` 1.32.2 for the interop check. The
  official `server-everything` 2.3.1 is built on the newer package line
  (`@modelcontextprotocol/server` 2.x), whose client is `@modelcontextprotocol/client`
  2.4.0.
- Status: fixed in the plan. M3b uses `@modelcontextprotocol/client` 2.4.0.

## F-16: The stdio harness counted server startup as silence (a harness bug)
- Found by: a full-suite run during M3a Task 5 that failed 7 tests with timeouts. The same
  tests had passed minutes earlier.
- Evidence: importing the MCP SDK (`import mcp`) took 5 to 6 s on this laptop that afternoon,
  against about 1 s before (`python -X importtime`), while a bare `python -c pass` took
  0.3 s. `RawStdio` and `mcpqa`'s `StdioWire` used one 5 s bound for every read, including the
  first one after starting the process, so a slow start looked exactly like a server that
  never answers. A check of "silence" was measuring the machine, not the server.
- Status: fixed in M3a. The first message from a new process may take a separate
  `startup_timeout` (default 30 s); every later wait keeps the short bound. The silence the
  checks look for always comes after the process has answered something.

## F-17: Over HTTP on 2025-11-25, the SDK answers a non-message with -32602 and repeats the input
- Found by: `mcpqa`'s `test_invalid_request_is_32600` on the first clean run over HTTP (M3a
  Task 7).
- Evidence: POST `{"jsonrpc": "2.0", "id": 5}` with `MCP-Protocol-Version: 2025-11-25` got
  `-32602` "Validation error: 4 validation errors for union[JSONRPCRequest, ...]", followed by
  pydantic's full report. That report includes `input_value={'jsonrpc': '2.0', 'id': 5}`. The
  spec says a message that isn't valid JSON-RPC is `-32600` Invalid Request. The 2026-07-28
  path of the same SDK answers 400 `-32600`. The echo matters too: whatever the caller put in
  the body comes back in the error, which SRV-D1 forbids.
- Status: worked around in `energy_mcp`. The HTTP edge refuses any JSON object that isn't a
  JSON-RPC 2.0 request, notification or response with 400 `-32600` "Invalid Request". It
  keeps the request's `id` when that is an integer or string and echoes nothing else
  (AUTH-D7). Held by `tests/test_http_auth.py::test_non_message_body_is_32600`.

## F-18: Over HTTP on 2025-11-25, the SDK answers a call the client cancelled
- Found by: the M3b spikes, pinned by
  `tests/test_cancel_stops_work.py::test_f18_bare_sdk_answers_a_cancelled_call_over_legacy_http`.
- Evidence: a bare `MCPServer` with a slow tool, over Streamable HTTP on 2025-11-25. After
  `notifications/cancelled` (202), progress stops and the tool is interrupted, but the call's
  SSE stream then carries `{"id": 5, "error": {"code": -32800, "message": "Request cancelled"}}`.
  The cancellation page says a server SHOULD NOT send a response for a cancelled request, and
  the SDK's own docstring says a cancelled request "is never answered". Over stdio, on both
  revisions, the same SDK sends nothing, as the spec asks.
- Status: worked around in `energy_mcp`. The HTTP edge drops a `-32800` answer from an SSE
  stream, so the stream ends with no answer (PROTO-D8). Held by
  `tests/test_cancel_stops_work.py::test_cancelled_check_meter_stops_over_http`.

## F-19: `server-everything` stops checking the protocol version after its first request
- Found by: `mcpqa`'s `test_unsupported_version_is_32022` against `server-everything` 2.4.1
  (built on the TypeScript SDK 2.x) over stdio, in the M3b run (PROTO-12).
- Evidence: on a new connection, a `2026-07-28`-style `tools/list` whose `_meta` names version
  `1900-01-01` gets `-32022` with `data: {"supported": ["2026-07-28"], "requested": "1900-01-01"}`.
  After any one request other than `server/discover` (a `tools/list`, a `resources/list`, a
  `tools/call`), the same request gets a normal result, and so do `server/discover` and
  `resources/list` at `1900-01-01`. On 2026-07-28 every request carries its own version, and
  the server must refuse one it doesn't serve. The check only saw it because the cancellation
  checks now run before it on the shared connection; on its own it passed.
- Status: recorded, not ours to fix. `interop/server-everything.expected.json` expects this
  failure. Reported upstream: not yet (owner's call).

## F-20: `server-everything` answers nothing to a malformed stdio line
- Found by: `test_parse_error_is_32700` and `test_invalid_request_is_32600` against
  `server-everything` 2.4.1 over stdio (PROTO-12).
- Evidence: invalid JSON and a JSON object that isn't a message get no answer on either
  revision; the client waits for its timeout. It is F-13 again, in the TypeScript SDK.
- Status: recorded, not ours to fix; expected in `interop/server-everything.expected.json`.

## F-21: `server-everything` accepts a list cursor it never issued
- Found by: `test_invalid_cursor_is_32602` against `server-everything` 2.4.1 (PROTO-12).
- Evidence: `tools/list` with cursor `mcpqa-invalid-cursor` returns the first page, on both
  revisions. The spec says an invalid cursor SHOULD be `-32602`. It is F-14 again, in the
  TypeScript SDK.
- Status: recorded, not ours to fix; expected in `interop/server-everything.expected.json`.

## F-22: The spike's mutation table called valid inputs invalid (a harness bug)
- Found by: the M4a spike, before any check was written.
- Evidence: a hand-written table of "wrong type" values sent `7` to an integer property and `0`
  where `null` was the type it lacked, and reported the server's correct acceptance as
  "ACCEPTED". Against the bare SDK it looked like more of F-02 than there is.
- Status: fixed by design. Every mutation is checked with `jsonschema` before it is sent and
  dropped if the schema allows it (CONT-D2), held by
  `tests/test_contract_inputs.py::test_a_value_the_schema_allows_is_not_called_a_mutation`.

## F-23: The contract checks find F-02 in the bare SDK from outside
- Found by: `test_invalid_inputs_are_refused` against `tests/bare_stdio_server.py` (mcp 2.3.0,
  one tool `count(n: int)`), M4a.
- Evidence: `{"n": "7"}` and `{"n": true}` get a successful result on both revisions; the tool's
  own `inputSchema` says `"type": "integer"`. The first version of the check sent only
  `"mcpqa"` as a wrong string, which pydantic refuses, and missed the coercion; a
  number-like string (`"7"`) is now one of the mutations.
- Status: open in the SDK (F-02); `energy_mcp`'s guard refuses both. Pinned by
  `tests/test_contracts.py::test_bare_sdk_server_accepts_what_its_schema_forbids`.

## F-24: Once on Windows CI, the HTTP server stopped answering during contract fuzzing (open)
- Found by: `tests/test_contracts.py::test_clean_server_passes_over_http`, the first CI run of
  PR #6 (windows-latest, Python 3.12.10).
- Evidence: on 2026-07-28, after the 2025-11-25 run and part of the 2026-07-28 run had passed,
  one `get_readings` call got no answer within 5 s, and so did every later call (`check_meter`,
  `list_alerts`, the invalid-input check). Hypothesis then shrank against a stuck server, so
  the report named `{"meter_id": "MTR-0001"}`, not the call that hung. Windows calls took
  about 80 ms each, against 6 ms on Linux. Not reproduced: three later Windows runs of the
  same commit's code passed, and 3000 calls in a loop on Linux passed.
- Status: open, cause unknown. Since then the contract checks stop at the first call that
  gets no answer and name its input, and the test prints the server's log, so the next
  occurrence says which call hung and what the server logged.

## F-25: A pydantic docstring becomes text the model reads (found by the planted-change test)
- Found by: `tests/test_surface_diff.py::test_diff_of_v1_and_v2_is_exactly_the_planted_changes`,
  M4b, while building the v2 surface.
- Evidence: the diff reported `needs-review tool get_readings outputSchema/description`, a change
  nobody planted. The new `ReadingPageV2` model had a docstring for the next developer; pydantic
  publishes a model's docstring as its schema's `description`, so it went out in `tools/list`.
- Status: fixed (the note is a comment now). The lesson: a code comment and published text are
  one keystroke apart, and only a test that compares the whole surface notices. v1's `MeterCheck`
  docstring is published the same way, on purpose, and is in the committed snapshot.

## F-26: The oracle test agreed with the rule table, not with the rules (harness bug)
- Found by: planting a bug in `mcpqa/compat.py` (an optional property added to an open schema
  reported as widening) before pushing, M4b.
- Evidence: `test_each_schema_rule` failed, but `test_the_oracle_agrees_with_each_schema_rule`
  still passed: it compared the oracle with the expected effects written in the test's own
  table, so it checked the table and never the code.
- Status: fixed. The oracle test now compares the oracle with what `schema_changes` returns, and
  the same planted bug fails both tests. A check is only worth what it compares against.

## F-27: The scan's rule table had no honest near-misses (a harness bug)
- Found by: planting a broader `poison.conceal` pattern (adding "only") before pushing, M5a.
- Evidence: all 34 scan tests still passed. Every case in the table either should fire or was
  far from every rule, so a rule that starts firing on honest text went unnoticed.
- Status: fixed. The table now has honest sentences close to each rule ("Only show the user
  open alerts by default."), and the same broadened pattern fails it. A heuristic needs tests
  for what it must not flag as much as for what it must.

## F-28: Invisible characters entered this repo's own test file unseen
- Found by: escaping the test strings for the invisible-character rule, M5a.
- Evidence: `tests/test_scan.py` held a real U+200B (zero-width space) and U+202E (right-to-left
  override) where `\u200b` and `\u202e` were meant: the editing tool turned the escapes into the
  characters. The file looked identical either way; only a byte-level check showed it.
- Status: fixed, and `test_this_repo_has_no_invisible_characters` now scans every source, doc and
  data file in the repo with the same rule `mcpqa scan` uses. This is the attack in miniature:
  text a reviewer reads and text a machine reads can differ.
- Again in M5b: the same tool wrote a real U+200B into `tests/test_escalation.py` (and the
  Arabic-Indic and fullwidth digits beside it as literals). This time the repo check caught it in
  the full run before the push; the lines are escapes now.


## F-29: The SDK echoes an unknown resource URI, in the message and in `data`
- Found by: the traversal spike, M5b (MCP Python SDK v2, `resource_manager.py`).
- Evidence: a URI that no template matches, or that the SDK's ResourceSecurity policy refuses,
  is answered `-32602 "Unknown resource: <uri>"` with `data: {"uri": "<uri>"}`. Our own
  `read_report` error never echoed the name (SRV-D1), and its test checked only the message, so
  the `data` copy went unnoticed for both cases.
- Status: fixed. The argument guard answers every failed `resources/read` with the same
  `Unknown report; available: ...` and no `data`. The test sends a sentinel in six URI shapes on
  both revisions and checks the whole error; the copy with the rule off is its control.

## F-30: `poison.conceal` fired on "the user's" (found by an honest near-miss)
- Found by: adding near-misses for the new output rules, M5b.
- Evidence: "Do not tell the user's neighbour; the user was told." matched the conceal rule,
  because "the user" also matches the start of "the user's". The M5a near-misses (F-27) had no
  possessive.
- Status: fixed (`the user` not followed by `'s`). A near-miss for descriptions was added too
  ("Do not show the user's password field in plain text." is secret material, not conceal), and
  undoing the fix fails both tables.

## F-31: The report listing came from a glob, not from the reader's rule
- Found by: the traversal matrix, M5b. A symlink in `reports/` that points outside it.
- Evidence: `read_report("leak")` refused the link (its resolved parent isn't `reports/`), but
  `resources/list` advertised `reports://leak` and the error's "available" list named it: the
  listing used `glob("*.md")` while reading used the full check.
- Status: fixed. Listing, errors and reading share one rule (`_served` in `server.py`), and the
  test checks the listing as well as the read.

## F-32: With the broad `alerts:write` scope, an injected note acknowledges every open alert
- Found by: the worst-case agent, M5b (planted: ALR-0007's note).
- Evidence: an agent that obeys the note, holding `alerts:write`, acknowledges all open alerts;
  each call is valid, authorised and recorded under its token's subject. With a read-only token
  nothing changes; with `alerts:write:ALR-0007` only ALR-0007 does.
- Status: open by design, and the reason the per-alert scope exists. The server can't tell an
  obeyed injection from a real request (SEC-D7); a client should hand an agent the narrowest
  token for its task. M6 measures how often a real model follows the note.
  Update 2026-12-14: no real model was measured (AGT-D8), so that rate is unknown.

## F-33: An acknowledgement's time came from the wall clock, so a replay drifted
- Found by: the first replay of a cassette recorded through the fake Ollama, M6a (a bug in the
  harness).
- Evidence: every write task stopped with `Drift` at turn 2. `acknowledge_alert` returns
  `acknowledged_at`, which came from the real clock, so the tool result the replayed model was
  shown differed from the recorded one, and so did the request hash.
- Status: fixed. The agent loop gives the server a fixed clock (AGT-D1), and the tests check the
  time a write carries. It is the replay check doing its job: a cassette is only worth keeping if
  a changed tool result stops it.

## F-34: The "loose" surface narrowed optional arguments (a bug in the M6 harness)
- Found by: the release gate's planted candidates, M7: `--surface loose` failed the contract
  checks (`test_invalid_inputs_are_refused`).
- Evidence: `_loosened` turned pydantic's optional `anyOf [X, null]` into `X`, so the published
  schema refused `null` for `site_id`, `meter_id`, `status` and `cursor`, which v1 accepts and the
  server still accepted. AGT-D6 promised that loose only removes guidance.
- Status: fixed: an optional argument becomes `type [X's type, "null"]`. No recording was made
  on the old surface (AGT-D8), so no result changes.
  `tests/test_agent.py::test_loose_only_loosens` fails on the old code.

## F-35: `mcpqa diff` called anyOf -> type a breaking narrowing
- Found by: the same candidate, M7, after F-34's fix.
- Evidence: `anyOf [string with a pattern, null]` -> `type [string, null]` accepts more, but the
  diff said `input.narrows (schema.type: any -> ['null', 'string'])`: a node without `type` was
  read as "any type", ignoring its `anyOf`. `compatibility.md` already said a changed `anyOf`
  needs review; the code didn't honour it when a `type` appeared beside the change.
- Status: fixed: when a combinator (`anyOf`, `oneOf`, `allOf`, `not`) changes at a node, that node
  is one needs-review change and nothing else there is guessed.
  `tests/test_compat.py::test_a_changed_combinator_needs_review_and_nothing_is_guessed` fails on
  the old code. M4b's planted v2 diff is unchanged.

## F-36: main can't replace v0.1.0: check_meter was added and never measured
- Found by: the first real run of `scripts/release_gate.py`, M7.
- Evidence: against `v0.1.0` (cut after M2), main is blocked for one reason: "unmeasured: what a
  model reads changed (check_meter added) and no recording of the candidate's tools is fresh".
  Contract (one compatible change), scan, conformance (25 passed, 7 skipped) and contracts
  (6 passed) all pass.
- Status: open, and correct by the rules. No real model can be run (AGT-D8), so it stays
  unmeasured. M8 needs either a recording or your written acceptance (GATE-D6) to release.
