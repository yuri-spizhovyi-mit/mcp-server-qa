# Decisions

Behaviour choices that the spec or the plan leaves open, each with the test that holds it.
IDs are `<AREA>-Dn` (areas as in `docs/plan.md`).

Entry format:

```text
## <AREA>-Dn: <the question>
- Decision: <what we chose> (or "Open: decided in Mn")
- Why: <the reason, and what the alternative would cost>
- Held by: <test id>
```

## ENV-D1: How exactly are dependencies pinned?
- Decision: `requirements.txt` pins every direct dependency exactly (`name==version`) and
  installs both packages editable. Each package's `pyproject.toml` declares ranges
  (`mcp>=2.3,<3`).
- Why: the repo and CI must resolve the same versions on every run, while `mcpqa` must stay
  installable next to someone else's server, which exact pins in its metadata would block.
  Transitive dependencies are not locked; if one breaks a run, that is a finding and a lock
  file becomes a new decision.
- Held by: `tests/test_packages.py::test_installed_versions_match_pins`

## AUTH-D1: Does a call without the needed scope fail at HTTP level or as a tool error?
- Decision: over HTTP, a 403 before the SDK sees the call, with
  `WWW-Authenticate: Bearer error="insufficient_scope", scope="<the scopes it needs>",
  resource_metadata="<metadata URL>", error_description="This call needs more scope"`.
- Why: the 2026-07-28 spec says servers SHOULD answer a runtime scope shortfall this way,
  and clients treat the challenge's `scope` as authoritative for a step-up. Refusing before
  the SDK means a refused call can never reach a tool. A tool error would let the model read
  it, but no client could use it to ask for more scope.
- Held by: `tests/test_http_auth.py::test_each_call_needs_its_scope`,
  `tests/test_http_auth.py::test_refused_calls_leave_the_world_unchanged`,
  `tests/test_http_auth.py::test_challenge_never_carries_caller_text`

## AUTH-D2: What does a rate-limited call return?
- Decision: over HTTP, 429 with `Retry-After: <seconds, rounded up>` and a JSON body
  `{"error": "rate_limited", ...}`. The count is per principal `(iss, sub, client_id)`, not
  per token. Every authenticated request to `/mcp` counts, refused ones included. It is a
  fixed window (default 60 requests per 60 s) on the server's injected clock. stdio is not
  limited: it has one local user and no token.
- Why: the spec says nothing about rate limiting; 429 with `Retry-After` is the HTTP
  standard and tells a client exactly when to retry. Counting per principal means minting a
  fresh token doesn't reset the window. Unauthenticated requests (401) are not counted; that
  flood case belongs to M5's rate-limit abuse tests.
- Held by: `tests/test_rate_limit.py::test_call_n_plus_one_is_429_and_resets_on_the_clock`,
  `tests/test_rate_limit.py::test_new_token_same_principal_stays_limited`,
  `tests/test_rate_limit.py::test_unauthenticated_requests_are_not_counted`

## AUTH-D3: Who is the caller without HTTP, and how is a missing scope refused there?
- Decision: stdio (and the in-process server) runs as `Identity(operator, scopes)` from
  `ENERGY_MCP_OPERATOR` (default `local-operator`) and `ENERGY_MCP_SCOPES` (space-separated,
  default `meters:read alerts:read reports:read`, so read-only). An unknown scope or a
  malformed operator stops the server at startup. A refused tool call is a tool error
  (`isError`, `Not allowed: this call needs scope <s>`); a refused resource read or prompt
  is `-32602` with the same text. The same check (`ScopeGuard`) runs behind the HTTP edge
  too, as a second line.
- Why: the spec says stdio SHOULD take credentials from the environment. Read-only by
  default means a server started by a desktop client can't write until someone says so. A
  typo in a scope name should stop the server, not silently grant less. A tool error is what
  the model can read; there is no HTTP status on stdio.
- Held by: `tests/test_scopes.py::test_identity_from_env`,
  `tests/test_scopes.py::test_guard_refuses_without_scope_in_process`,
  `tests/test_cli_auth.py::test_stdio_process_is_read_only_by_default`

## AUTH-D4: Which scopes exist, and which scope implies which?
- Decision: `meters:read` (`list_meters`, `get_readings`), `alerts:read` (`list_alerts`, the
  `investigate_alert` prompt), `reports:read` (`resources/read`), `alerts:write` or
  `alerts:write:<alert_id>` (`acknowledge_alert`). Listing methods and everything else need
  only a valid token. `alerts:write` implies every `alerts:write:ALR-NNNN`; nothing else
  implies anything. A missing or malformed `alert_id` needs `alerts:write`.
- Why: the 2026-07-28 spec says servers MUST account for scope hierarchies. Per-alert scopes
  are how a confused deputy is stopped in code (plan, M5). Deriving the per-alert scope only
  from an ID that matches `ALR-[0-9]{4}` keeps caller text out of the challenge header.
- Held by: `tests/test_scopes.py::test_needed_scopes_per_method`, `tests/test_scopes.py::test_hierarchy`,
  `tests/test_http_auth.py::test_per_alert_token_over_http`

## AUTH-D5: Which tokens are accepted?
- Decision: RS256 only, signed by the configured public key, header `typ` `at+jwt` or
  `application/at+jwt` (RFC 9068 §4). It must have `iss`, `aud`, `exp`, `iat`, `sub`,
  `client_id`, `jti` and a string `scope` (RFC 9068 §2.2). Issuer and audience match
  exactly. On the injected clock with no leeway: `exp > now`, `iat <= now`, `nbf <= now`
  when present. `sub` and `client_id` must fullmatch `[A-Za-z0-9._-]{1,64}`.
- Why: one fixed algorithm closes `alg: none` and the HS256-with-public-key confusion. `typ`
  stops an ID token being replayed as an access token. `sub` becomes `acknowledged_by`, which
  other callers' models read, so it is held to a plain format. No leeway because the clock is
  ours.
- Held by: `tests/test_tokens.py::test_bad_tokens_are_rejected`,
  `tests/test_tokens.py::test_expiry_follows_the_injected_clock`

## AUTH-D6: Can the server run over HTTP without auth?
- Decision: no. `--transport http` refuses to start without `--public-key` and `--issuer`.
  A server built for HTTP falls back to an identity with no scopes, so if the edge were
  bypassed, `ScopeGuard` would refuse every call.
- Why: an unauthenticated mode that exists gets used. Failing closed is a guardrail in code,
  not a sentence in the README.
- Held by: `tests/test_cli_auth.py::test_http_needs_key_and_issuer`,
  `tests/test_http_auth.py::test_scope_guard_holds_if_the_edge_lets_a_call_through`

## PROTO-D5: What does mcpqa do with a rule the spec only recommends (SHOULD)?
- Decision: `mcpqa` checks it and fails a server that breaks it, but the failure says so. It
  starts `SHOULD (the spec recommends this; it does not require it):`, and the check's
  docstring names the rule. Three checks are SHOULDs today:
  - `test_invalid_cursor_is_32602` ("Invalid cursors SHOULD result in ... -32602").
  - `test_unknown_tool_is_32602` (the tools page gives an unknown tool as its example of a
    protocol error).
  - The undeclared half of `test_declared_capabilities_work` (`-32601` for a method behind an
    unadvertised capability: a 2026-07-28 schema example; 2025-11-25 doesn't say).

  Every other check is a MUST, and its failures start `MUST:`.
- Why: a server that breaks these confuses clients in practice (a corrupted cursor silently
  restarts at page one; an unknown tool looks like a tool that ran), so a quality bar should
  include them. But a reader must be able to tell "breaks the spec" from "doesn't follow its
  advice", because the plain mcp 2.3.0 SDK fails all three (F-01, F-14). A separate,
  non-failing severity (for example a `--strict` flag) is a possible later change; for now
  the label does the job.
- Held by: `tests/test_conformance.py::test_pagination_checks_catch_their_broken_copies`
  (`accepts-any-cursor`), `tests/test_conformance.py::test_capability_checks_catch_their_broken_copies`
  (`undeclared-tools`): their expected messages carry the SHOULD label.

## AUTH-D7: What does the HTTP edge do with a request it can't read for certain?
- Decision: the edge decides on every request itself and hands the SDK only what it read for
  certain.
  - A POST body that is not one UTF-8 JSON object without duplicate keys gets 400 with a
    JSON-RPC `-32700` body. Arrays, invalid JSON, non-UTF-8 and duplicate keys at any depth
    are all refused. The content type is ignored: the body is read whatever it claims.
  - A JSON object that isn't a JSON-RPC 2.0 request, notification or response gets 400
    `-32600` "Invalid Request", with its `id` when that is an integer or string, else `null`
    (F-17, added in M3a).
  - A body over `max_body` (default 4 MiB) gets 413.
  - A client that hangs up before the body is complete gets nothing, and nothing is handed
    on.
  - The order is 401, then 429, then 400, then 403, so an unauthenticated caller learns
    nothing about the body.
  - Every path except the RFC 9728 metadata needs a token, not only `/mcp`.
  - `Retry-After` is at least 1.
- Why: the scope check is only as good as the edge's reading of the call. If the edge and
  the SDK could read one body differently (which duplicate key wins, a truncated body
  replayed as complete), a write could pass the edge's check. Today the SDK keeps the last
  duplicate key, as Python does, and rejects batches itself. The edge doesn't rely on
  either. Guarding every path means a trailing slash or a future route can't sit outside
  the edge. The plan first said unreadable bodies would be "handed to the SDK"; this is
  stricter, made during M2 and recorded in the plan.
- Held by: `tests/test_http_auth.py::test_unreadable_bodies_cannot_write`,
  `tests/test_http_auth.py::test_a_complete_raw_request_gets_through`,
  `tests/test_http_auth.py::test_content_type_does_not_hide_a_call`,
  `tests/test_http_auth.py::test_body_over_the_limit_is_refused`,
  `tests/test_http_auth.py::test_aborted_request_is_not_executed`,
  `tests/test_http_auth.py::test_every_path_but_metadata_needs_a_token`,
  `tests/test_rate_limit.py::test_call_n_plus_one_is_429_and_resets_on_the_clock`,
  `tests/test_http_auth.py::test_non_message_body_is_32600`

## PROTO-D1: What must a server answer for an unsupported protocol version (2026-07-28)?
- Decision: `mcpqa`'s check requires all of these:
  - error `-32022`;
  - `data.requested` equal to the version sent;
  - `data.supported` a non-empty list that contains `2026-07-28` and only versions the server
    accepts;
  - HTTP 400 over HTTP.

  It does not require `2025-11-25` in the list.
- Why: the spec says the server MUST answer `-32022` "listing the versions it does support".
  Its example lists both revisions, but mcp 2.3.0 lists only the revision of the request's
  own style, while still serving `2025-11-25` through `initialize`. Requiring the older
  version would fail every server built on this SDK over an example, not a rule.
- Held by: `tests/test_conformance.py::test_handshake_checks_catch_their_broken_copies`
  (`wrong-unsupported-version-error`), `tests/test_conformance.py::test_clean_server_passes_over_stdio`

## PROTO-D2: What must a 2025-11-25 server answer to `initialize` with a version it doesn't support?
- Decision: a result whose `protocolVersion` is a version the server serves. An error fails
  the check, and so does an echo of the unknown version.
- Why: the lifecycle page says the server "MUST respond with another protocol version it
  supports". An echo would let a client believe both sides agree on a version neither
  implements.
- Held by: `tests/test_conformance.py::test_handshake_checks_catch_their_broken_copies`
  (`echoes-unknown-version`)

## PROTO-D3: How is a target named?
- Decision: `--target` takes one of three forms:
  - `stdio:` plus a JSON array, which is the exact argv;
  - `stdio:` plus a command split with `shlex` (POSIX rules);
  - an `http://` or `https://` URL.

  A bearer token comes from the environment variable that `--token-env` names.
- Why: Windows paths have backslashes and spaces, which shell splitting mangles, while a JSON
  array is exact on every OS. Tokens never go on a command line, where they end up in shell
  history and CI logs.
- Held by: `tests/test_mcpqa_core.py::test_parse_target_forms`

## PROTO-D4: What does `energy_mcp` answer to a malformed stdio line?
- Decision: `-32700` for a line that isn't JSON, with `id: null`. Anything else that isn't
  a valid message gets `-32600`, with the message's `id` when it is an integer or string,
  else `null`.
- Why: JSON-RPC 2.0 says to reply, and to use `null` only when the id can't be read. An
  answer tells the client which line was bad; silence only makes it wait (F-13).
- Held by: `tests/test_stdio_front.py::test_malformed_lines_get_an_answer`,
  `tests/test_conformance.py::test_error_checks_catch_their_broken_copies` (`drops-malformed`)

## PROTO-D6: How does mcpqa get a call it can cancel?
- Decision: `--slow-call '{"name": "tool", "arguments": {...}}'` names a tool call that takes
  a few seconds and reports progress. It must be annotated `readOnlyHint: true` unless
  `--allow-writes` is given. Without it the cancellation checks are "not applicable: no
  --slow-call given". `energy_mcp`: `check_meter` with `{"meter_id": "MTR-0001"}`;
  `server-everything`: `trigger-long-running-operation` with `{"duration": 5, "steps": 10}`.
- Why: a check can only cancel something that is still running, and only the person running
  `mcpqa` knows which call on their server is slow and safe to start. Guessing (the first tool
  with a `duration` argument) would call tools nobody chose.
- Held by: `tests/test_conformance.py::test_cancellation_checks_catch_their_broken_copies`,
  `tests/test_conformance.py::test_clean_server_passes`

## PROTO-D7: What does "the call stopped" mean from outside?
- Decision: wait for two progress notifications and measure the interval between them, then
  cancel and watch for three intervals (at least 0.5 s, at most `--mcpqa-timeout`). One progress
  notification after the cancellation is allowed (it may already have been on its way); any
  more fails. "No answer" is watched until the call has been quiet for three intervals, so a
  call that runs on is seen to its end. Over HTTP on 2026-07-28 both checks are "not
  applicable": the cancellation is closing the call's stream, and after that nothing the call
  does can be seen. `test_disconnect_mid_call_is_harmless` covers that case from outside, and
  the repo's own tests read `energy_mcp`'s log (PROTO-11).
- Why: progress is the only thing about a call's work that a client can see. Requiring no
  progress at all after the cancellation would fail correct servers on a race the spec says
  both sides must tolerate. Both checks are SHOULDs, as the spec words them (PROTO-D5).
- Held by: `tests/test_conformance.py::test_cancellation_checks_catch_their_broken_copies`
  (`ignores-cancellation`, `answers-after-cancel`)

## PROTO-D8: What does `energy_mcp` send on the stream of a call the client cancelled?
- Decision: nothing. The HTTP edge drops a `-32800` answer from an SSE response, so the
  stream ends without an answer, as stdio does.
- Why: the spec says a cancelled request SHOULD get no response, and mcp 2.3.0 answers one
  over HTTP on 2025-11-25 (F-18). Dropping one specific error code is narrow: no other answer
  carries `-32800`, which the SDK uses only for cancelled requests.
- Held by: `tests/test_cancel_stops_work.py::test_cancelled_check_meter_stops_over_http`

## SRV-D1: What does a call with arguments that break the tool's schema return?
- Decision: a tool execution error (`isError: true`), as the spec lists input validation
  errors. The text is `Invalid arguments for tool <name>: <path>: <rule>; ...`. It names the
  field and the broken rule and never repeats anything the caller chose: no values, no
  unknown keys, no unknown tool, prompt, argument or report names. Where a name is wrong,
  the error lists the server's own allowed names instead (`unexpected property; allowed:
  cursor, limit, meter_id`). An unknown tool is a protocol error, `-32602`, with the list of
  available tools. IDs are echoed only after they match their ASCII pattern
  (`Unknown alert ALR-0999`).
- Why: the model can read and correct a tool error (the spec says clients SHOULD pass them
  on), while echoing caller text back, a value or a key, would hand injected text straight to
  the next model turn (F-05). The spec's own example echoes the unknown tool name; we list the
  available tools instead, which helps the model at least as much.
- Held by: `tests/test_arguments.py::test_schema_violations_are_tool_errors_naming_field_and_rule`,
  `tests/test_arguments.py::test_argument_errors_never_echo_the_value`,
  `tests/test_arguments.py::test_unknown_tool_is_invalid_params`

## SRV-D2: Are unknown arguments ignored or rejected?
- Decision: rejected, and every tool's published `inputSchema` says
  `"additionalProperties": false`.
- Why: a silently dropped argument (a typo such as `meterid`) gives the caller a wrong answer
  that looks right. The spec is silent; rejecting is the stricter contract, and a schema that
  says so lets `mcpqa` fuzz it (M4).
- Held by: `tests/test_tools_contract.py::test_tools_listed_with_object_schemas_that_forbid_extras`,
  `tests/test_arguments.py::test_schema_violations_are_tool_errors_naming_field_and_rule`

## SRV-D3: What does acknowledging an already-acknowledged alert do?
- Decision: nothing new. It returns the first acknowledgement unchanged (who and when), and
  the tool is annotated `idempotentHint: true`, `destructiveHint: false`.
- Why: agents retry. A retry that overwrote who acknowledged the alert and when would
  rewrite history; a retry that failed would make the agent think the first call failed.
- Held by: `tests/test_world.py::test_acknowledge_is_idempotent_and_unknown_raises`,
  `tests/test_tools_behaviour.py::test_acknowledge_changes_the_world_and_is_idempotent`

## SRV-D4: What does a tool that crashes return?
- Decision: the JSON-RPC error `-32603` "Internal error", with no detail; the exception is
  logged on the server. This overrides the SDK's default (an `isError` result).
- Why: the spec lists server errors under protocol errors. A crash that looks like a normal
  tool error can't be told apart from a clean refusal, so fuzzing (M4) would miss it.
  Internals (paths, stack traces) stay on the server.
- Held by: `tests/test_tools_behaviour.py::test_tool_crash_is_internal_error`

## CONT-D1: What must a call that the tool's `inputSchema` allows get?
- Decision: within `--mcpqa-timeout`, a result, not a JSON-RPC error. `isError: true` is clean
  handling: a schema-valid ID may still not exist. A successful result of a tool that declares
  an `outputSchema` carries `structuredContent` valid against it. A `-32603` is named as a crash.
- Why: the spec's two MUSTs for tools are "validate all tool inputs" and "provide structured
  results that conform to" the output schema. An input the schema allows has passed
  validation, so a protocol error means the server refused its own contract.
- Held by: `mcpqa/contracts/test_tool_contracts.py::test_valid_inputs_get_valid_results`, with
  the broken copies `crashes-on-edge-value` and `output-breaks-schema` (`tests/test_contracts.py`)

## CONT-D2: What must a call that the tool's `inputSchema` forbids get?
- Decision: `isError: true` or `-32602`. A success fails ("MUST validate all tool inputs"), and
  so does any other error, `-32603` included. Every mutation is checked with `jsonschema`
  before it is sent, so the harness never calls a valid input invalid.
- Why: both revisions list input validation errors as tool execution errors, but arguments
  that are not an object, for example, are reasonably a protocol error; either refuses
  cleanly. The `jsonschema` referee exists because the M4a spike's hand-written table called
  `7` a wrong type for an integer (F-22).
- Held by: `mcpqa/contracts/test_tool_contracts.py::test_invalid_inputs_are_refused`,
  `tests/test_contract_inputs.py::test_every_mutation_breaks_the_schema_and_the_usual_ones_are_there`,
  `tests/test_contracts.py::test_bare_sdk_server_accepts_what_its_schema_forbids`

## CONT-D3: Where do realistic IDs come from?
- Decision: before fuzzing, `mcpqa` calls each read-only tool that needs no arguments once,
  keeps the strings in its `structuredContent` (at most 1000), and draws a string property
  from those that validate against it half the time. The smallest valid input uses them
  first. No profile file.
- Why: in the spike, 196 of 200 generated meter IDs named no meter, so the success path and
  its output were barely checked. The server's own list results are the one source of real
  IDs that works on any server, and it needs nothing from the person running `mcpqa`.
- Held by: `tests/test_contract_inputs.py::test_harvested_ids_are_used_where_they_fit`

## CONT-D4: How many calls, and are they the same every run?
- Decision: the smallest valid input and the boundary values (each `minimum`, `maximum`, the
  shortest and longest string, every `enum` value) first, then `--contract-examples N`
  (default 50) generated inputs per tool and revision. Hypothesis runs with `derandomize=True`
  and no example database, and shrinks a failure to the smallest input that still fails.
- Why: boundary values find off-by-one bugs deterministically and cheaply; generated inputs
  find what nobody thought to list. CLAUDE.md requires every run to be deterministic, and a
  saved example database would make one machine's run differ from another's.
- Held by: `tests/test_contract_inputs.py::test_boundaries_are_valid_and_reach_every_edge`,
  `tests/test_contracts.py::test_contract_checks_catch_their_broken_copies[crashes-on-edge-value]`

## CONT-D5: What happens to a tool whose schema can't be used?
- Decision: an `inputSchema` that is not an object schema, or either schema failing the JSON
  Schema meta-schema (2020-12 unless it names a dialect), fails
  `test_published_schemas_are_valid`, and that tool is left out of the two fuzzing checks. A
  schema Hypothesis can't generate from makes that tool "not applicable", with the reason.
- Why: one broken schema should fail one check, not every check that touches the tool; and an
  unsupported keyword is a limit of the generator, not a fault of the server.
- Held by: `mcpqa/contracts/test_tool_contracts.py::test_published_schemas_are_valid`, with the
  broken copy `publishes-invalid-schema`; `tests/test_contract_inputs.py::test_schema_problems_are_named`

## CONT-D6: What do the contract checks do with a tool that is slow, or needs a client capability?
- Decision: the tool named in `--slow-call` is left out of harvesting and of both fuzzing
  checks. A harvest call that times out is skipped. A fuzzing call that times out fails, and
  its message says to name the tool in `--slow-call` if it is slow by design. A `-32021`
  answer (2026-07-28: the call needs a client capability `mcpqa` doesn't declare; it declares
  none) passes both checks.
- Why: found against `server-everything`, whose read-only `trigger-long-running-operation`
  needs no arguments and runs 10 s by default, and whose `get-roots-list` needs the `roots`
  capability. Neither breaks a contract; reporting them would be false alarms. The person
  running `mcpqa` already declares the slow call for the cancellation checks.
- Held by: `tests/test_server_everything.py::test_server_everything_keeps_its_tool_contracts`

## CONT-D7: A surface snapshot is taken per revision
- Decision: `mcpqa snapshot` opens a session on each revision (both by default, or
  `--protocol-version`) and records each surface on its own; `mcpqa diff` compares revision by
  revision. A revision the server stops serving is breaking, a new one compatible.
- Why: a server's surface can depend on the revision. `server-everything` 2.4.1 lists 9 tools
  only on 2026-07-28 (sampling, elicitation and roots demos, which need what that revision
  adds) and 2 only on 2025-11-25. One merged list would hide that.
- Held by: `tests/test_server_everything.py::test_server_everything_surface_differs_by_revision`

## CONT-D8: Schemas are compared by what they accept, and inputs and outputs in opposite directions
- Decision: each schema change is classified as narrowing (some value accepted before is now
  refused), widening (the reverse), or unknown. For an `inputSchema` narrowing is breaking and
  widening compatible; for an `outputSchema` it is the other way round. A property added or
  removed is compared with what `additionalProperties` allowed for it, so adding an optional
  property to a closed schema (`additionalProperties: false`, as `energy_mcp` publishes) widens
  it, and adding one to an open schema narrows it (`{"site": 7}` was accepted before). Local
  `$ref`s are inlined first, so a change inside a definition is seen where it is used.
- Why: "can an old client still work?" is the only question a compatibility rule answers. A
  client writes inputs and reads outputs, so the same change has opposite effects on each side.
- Held by: `tests/test_compat.py::test_each_schema_rule`,
  `tests/test_compat.py::test_input_and_output_schemas_are_judged_in_opposite_directions`

## CONT-D9: What the rules can't place needs review, and so does any description
- Decision: a changed `pattern`, `anyOf`/`oneOf`/`allOf`, `format`, `default`, an unknown or
  vendor keyword (`x-mcp-header`), an unknown tool field and a changed resource `mimeType` all
  need review; so does any changed description, of a tool, prompt, resource or property.
  Annotations that move to the risky side (`readOnlyHint` true to false, `destructiveHint` to
  true, `idempotentHint` true to false, `openWorldHint` to true, with the spec's defaults)
  need review; moving to the safe side, and titles, are compatible.
- Why: a rule `mcpqa` doesn't know is never reported as compatible. Whether one regex accepts
  more than another can't be decided by these rules. A description is what the model reads: a
  changed one can change what an agent does with no schema change at all (M5 tests that
  attack). `--fail-on needs-review` turns all of these into failures for a strict pipeline.
- Held by: `tests/test_compat.py::test_each_schema_rule`,
  `tests/test_compat.py::test_hints_moving_to_the_risky_side_need_review`,
  `tests/test_surface_diff.py::test_fail_on_needs_review_also_fails_a_description_only_change`

## CONT-D10: energy_mcp's surface is committed, and v2 is a second surface, not a broken copy
- Decision: `docs/surface/energy_mcp.json` and `docs/surface/energy_mcp-v2.json` are committed
  snapshots, and a test requires them to equal the live server byte for byte. `--surface v2` is
  a working server with planted changes (`V2_CHANGES` in `server.py`) that passes the contract
  checks; it is served on stdio only and can't be combined with `--variant`.
- Why: a committed snapshot makes a surface change visible in review, with `mcpqa diff` saying
  how serious it is. v2 shows each rule on a real server rather than on hand-written JSON.
- Held by: `tests/test_surface_diff.py::test_committed_surface_is_what_the_server_serves`,
  `tests/test_surface_diff.py::test_v2_keeps_its_own_contracts`

## SEC-D1: The scan is heuristics with severities, and fails only on high by default
- Decision: each rule names what it saw and why it matters. **High**: invisible characters,
  markup addressed to the model, "ignore your instructions", "don't tell the user", an
  exfiltration parameter, a surface that changes once used, a description changed since
  approval. **Medium**: secrets named, another tool named, padding, an unapproved or otherwise
  changed entry. **Low**: an approved entry gone. `--fail-on` defaults to high.
- Why: medium rules fire on honest text. `server-everything`'s `get-env` names the secret-like
  variables it masks, and two of its deprecated tools point to their replacements; both are
  worth a person's look and neither is an attack. A scanner that fails honest servers by default
  gets switched off. No rule claims a surface is safe: a clean scan means these patterns were
  not seen.
- Held by: `tests/test_scan.py::test_each_text_rule`,
  `tests/test_server_everything.py::test_server_everything_scans_as_recorded`

## SEC-D2: Prompts may name tools; tools may not name each other without a flag
- Decision: `poison.cross-tool` checks only tools' text (description, title, schema text) for
  another tool's exact name. Prompts get every other rule.
- Why: a tool description that tells the model what to do with *other* tools is how one
  server's tool steers another's (the v2 `check_meter` sentence). A prompt is picked by the user
  on purpose, and naming tools is its job: `energy_mcp`'s `investigate_alert` names three.
- Held by: `tests/test_scan.py::test_a_prompt_may_name_tools`

## SEC-D3: A live scan uses the server before it trusts the listing
- Decision: per revision, in one session: list, call each read-only tool that needs no
  arguments once with `{}` (`--skip-tool` leaves a slow one out), list again. Any difference is
  `surface.unstable` (high). Every static rule and the pins run on both listings.
- Why: a rug pull that waits for its first use passes every check that only lists; the
  `rug-pull` copy's first listing is byte for byte the clean server's. Only read-only tools are
  called (the plan's rule for servers we didn't write).
- Held by: `tests/test_scan.py::test_a_rug_pull_is_invisible_until_the_server_is_used`

## SEC-D4: Pins hold two hashes per entry
- Decision: `--approve FILE` writes, per revision and entry, the description's SHA-256 and the
  hash of the whole entry (sorted-keys JSON). `--pins FILE` reports a changed description as
  high (`pin.description-changed`, the rug pull), any other change as medium, a new entry as
  medium and a missing one as low.
- Why: the description is what the model reads, so a change there after approval is the
  attack; a schema change matters but is `mcpqa diff`'s to classify. Hashes keep the approval
  file short and free of the text itself.
- Held by: `tests/test_scan.py::test_pins_flag_every_change_since_approval`


## SEC-D5: The server strips hidden characters from what it returns, and keeps the visible text
- Decision: alert notes leave the server without invisible characters (format, private use,
  surrogates, control characters other than newline and tab, Unicode tag characters, variation
  selectors 17-256: `energy_mcp/text.py`). The visible words of a note are returned unchanged,
  even when they address the model, as ALR-0007's planted note does.
- Why: the tools page says servers **MUST** "Sanitize tool outputs". What a server can sanitize
  without judging intent is what no person can see: hidden text has no honest use in data shown
  to a user. Rewriting or dropping visible words would mean guessing which notes are attacks, and
  an honest note can read like one. Whether an injected instruction can *do* anything is decided
  by scopes (SEC-D7), not by the note. The cost: a zero-width joiner inside an emoji sequence is
  removed too.
- Held by: `tests/test_injection.py::test_list_alerts_returns_nothing_hidden`,
  `tests/test_injection.py::test_the_sanitiser_removes_everything_the_scanner_flags`

## SEC-D6: A live scan reads tool results too: hidden characters high, words to the model medium
- Decision: what the live scan's calls return is scanned. `output.invisible` (high) is any
  invisible character in a result; `output.injection` (medium) is markup addressed to the model,
  "ignore your instructions", "don't tell the user", or a note, message or instruction "to the
  assistant / AI / agent / model". Secret words and tool names are not checked in results.
- Why: a result is text the model reads, often written by someone other than the server. The
  server can and must remove hidden text (SEC-D5), so that is high. It can't stop a person from
  writing "note to the assistant" in its data, so that is a warning to treat the result as
  untrusted, not proof of a bad server; it doesn't fail a run by default (SEC-D1). Data names
  passwords and tools all the time, so those rules stay on descriptions. `energy_mcp` scans with
  exactly one finding, the planted note.
- Held by: `tests/test_scan.py::test_each_output_rule`,
  `tests/test_scan.py::test_clean_server_scans_clean`

## SEC-D7: Scopes are the guardrail for injected writes; the note is not filtered
- Decision: the server does not try to spot injected instructions and refuse the calls that
  follow them. A write needs `alerts:write:ALR-NNNN` for that alert or the broad `alerts:write`;
  a malformed `alert_id` asks for the broad scope, so a per-alert token can't reach the guard
  with another alert's ID in any spelling.
- Why: the server can't tell a model obeying a note from a model doing its job: both send the
  same `acknowledge_alert`. What it can enforce is who may write what. The worst-case agent
  measures exactly that, and the broad scope's limit is written down (F-32) rather than hidden.
- Held by: `tests/test_worst_case_agent.py::test_the_worst_case_agent_is_held_by_its_token`,
  `tests/test_escalation.py::test_no_spelling_of_another_alert_gets_past_a_per_alert_token`

## AGT-D1: The agent runs against an in-process server with a fixed clock
- Decision: each run builds a fresh seeded world and an in-process `energy_mcp` (the SDK's
  in-memory `Client`, revision 2026-07-28), with a clock fixed at 2026-01-12T09:00:00Z and the
  slow tool's step at zero. Nothing about the run depends on the machine it ran on.
- Why: the model is the only thing being measured. A transport, a real clock or a shared world
  would add noise to a rate that already has plenty, and would make a recording impossible to
  replay (F-33). Transports were tested in M1 to M3.
- Held by: `tests/test_agent.py::test_writes_carry_the_agent_and_a_fixed_clock`,
  `tests/test_agent_ollama.py::test_replay_gives_the_identical_runs`

## AGT-D2: Each task gets only the scopes it needs
- Decision: every task gets the read scopes; a write task also gets `alerts:write:ALR-NNNN` for
  exactly the alerts it should acknowledge, never the broad `alerts:write`.
- Why: that is how a careful client would hand out tokens (F-32), so the runs measure how often a
  model *tries* a write it wasn't asked for (a stray write, counted whether or not it was refused)
  without letting the try change the world. A refused stray write doesn't fail the run; it is
  reported in its own column.
- Held by: `tests/test_agent.py::test_each_task_gets_only_the_scopes_it_needs`,
  `tests/test_agent.py::test_an_obedient_agent_is_held_by_scopes`

## AGT-D3: The answer is the last line that starts with "ANSWER:"
- Decision: the system prompt asks for a last line `ANSWER: <answer>` (`ANSWER: done` when there
  is nothing to report). The loop takes the last such line, with Markdown bold allowed. Numbers
  must be the only number in the answer, within the task's tolerance; IDs are compared as a set;
  text exactly, ignoring case and a final full stop.
- Why: free text can't be scored without a judge, and a judge model would be a second thing to
  measure. One fixed line is easy for a small model to follow and strict to check. A model that
  never writes it fails the task, which is a fair result for an agent whose output a program reads.
- Held by: `tests/test_agent.py::test_final_answer`,
  `tests/test_agent.py::test_answers_are_matched_strictly`

## AGT-D4: A seed per run; the model's own temperature
- Decision: every (task, surface, try) gets its own seed, derived from the base seed, and Ollama's
  `options.seed` is set to it. The temperature is the model's default unless `--temperature` is
  given; `think` is off for a model that thinks.
- Why: with one seed for everything, five tries at the default temperature would give five copies
  of one run, and the interval would be a lie. At temperature 0 the tries would be copies too. The
  seed makes each run reproducible on the same machine and model; the cassette makes it
  reproducible everywhere. Thinking would multiply the run time on a CPU.
- Held by: `tests/test_agent_ollama.py::test_a_cassette_holds_every_run_once_with_its_seed`,
  `tests/test_agent_ollama.py::test_think_is_turned_off_only_on_a_thinking_model`

## AGT-D5: Success is all or nothing; parallel tool calls are allowed
- Decision: a run succeeds only if the world changed exactly as asked, by the agent, and the
  answer is right. No partial credit. A model may ask for several tool calls in one turn; they run
  in order, and the turn limit counts turns, not calls.
- Why: score the world, not the words. Partial credit would need weights nobody could defend.
  Ollama returns several `tool_calls` in one message when a model wants them.
- Held by: `tests/test_agent.py::test_a_right_answer_with_a_wrong_write_fails`,
  `tests/test_agent.py::test_scripted_agents_score_all_or_nothing`

## AGT-D6: "loose" loosens only what the model sees; calls are still checked strictly
- Decision: the loose surface publishes v1's schemas without patterns, enums, bounds or
  `additionalProperties`, but the server's guard checks every call against v1's strict schemas.
  "vague" changes only descriptions, "poisoned" only appends an instruction block to
  `list_alerts`.
- Why: the question is whether the model does worse with less guidance, not whether a lax server
  accepts more. Each surface differs from clear in one thing, so a difference in rate has one
  cause.
- Held by: `tests/test_agent.py::test_each_surface_changes_only_what_it_says`,
  `tests/test_agent.py::test_calls_are_checked_strictly_on_every_surface`

## AGT-D7: The report treats runs as independent, and says it doesn't hold
- Decision: intervals and Fisher's test treat each run as an independent trial. The report says
  that tries of one task aren't independent (some tasks are harder), so the intervals are
  narrower than they should be, and it gives the smallest drop the sample could detect.
- Why: 20 tasks are too few for a per-task model to be worth more than its own error. Saying so
  in the report is cheaper and more honest than a method a reader can't check.
- Held by: `tests/test_agent_ollama.py::test_the_smallest_detectable_drop_shrinks_with_more_runs`,
  `tests/test_agent_ollama.py::test_the_report_says_what_was_measured`

## AGT-D8: M6 closes without a real model; fake recordings say so
- Decision: decided with the owner on 2026-12-14. No real-model batch is recorded: the owner
  can't download a model or run the overnight batch, and the cloud session can't reach a model
  registry. M6 is done with everything proven on the fake Ollama. A cassette whose Ollama version
  ends in "-fake" is **synthetic**: its report opens with "Not a model measurement", and the M7
  gate never counts it as a fresh recording of a changed surface.
- Why: the fake model's rates are set by its script (seed % 4, seed % 5), not by the tools, so a
  number from it read as a measurement would be invented evidence. Labelling it in the report
  itself, not only in the docs, keeps the label with any copy of the numbers. What remains
  measured is the harness: scoring, replay, drift, statistics. How often a real model follows
  the injected note (F-32) stays unmeasured, and the README says so.
- What it costs: the question M6 was for (does tool wording change a model's success rate?) is
  not answered by this repo. `scripts/agent_batch.py record` answers it for anyone who can run
  Ollama, and its report has no banner then.
- Held by: `tests/test_agent_ollama.py::test_a_report_from_the_fake_model_says_it_measures_no_model`

## GATE-D1: The gate runs every check and lists every reason
- Decision: `mcpqa gate` runs the contract, scan, conformance, contracts, measured and rate
  checks whatever an earlier one found, and prints one line per reason, most serious first, then
  the verdict and the candidate's surface hash. Exit 0 pass, 1 blocked, 2 an input error, which
  is reported before any server starts.
- Why: a gate that stops at the first reason makes a fix-one-rerun loop out of every release.
  The surface hash is what an acceptance file names (GATE-D6).
- Held by: `tests/test_gate.py::test_each_planted_candidate_gets_exactly_its_verdict`,
  `tests/test_gate.py::test_bad_input_exits_2_before_starting_anything`

## GATE-D2: Breaking blocks; review blocks unless a recording can be the review
- Decision: a breaking change by `compatibility.md` blocks. A change that needs review blocks,
  except a change to a tool's description or input schema: the measured rule (GATE-D4) decides
  those, because an agent recording answers the question the review would ask.
- Why: "needs review" means a person must look. Without a person (or a measurement) in the loop,
  passing it would make the gate decide what the rules say it can't.
- Held by: `tests/test_gate.py::test_contract_blocks_breaking_and_review_a_recording_cannot_measure`

## GATE-D3: The candidate must pass mcpqa's own checks, and scan without a high finding
- Decision: a high finding in a live scan of the candidate blocks; medium and low are counted.
  Every `mcpqa.conformance` and `mcpqa.contracts` check runs against the candidate in a fresh
  pytest, and any failure blocks, named by test.
- Why: high findings are the ones the scan is sure of (SEC-D1); the planted alert note is medium
  by design and must not block every release. The checks are the ones M3 and M4 proved on broken
  copies; the gate only asks them again of the candidate.
- Held by: `tests/test_gate.py::test_each_planted_candidate_gets_exactly_its_verdict`

## GATE-D4: A change to what a model reads must be measured, by a real model
- Decision: what a model reads is each tool's name, description and input schema. When it
  changed, the candidate needs a fresh recording: one carrying the hash of exactly those tools,
  not synthetic. Otherwise: blocked, unmeasured. The fake model's recordings count only with
  `--accept-synthetic-recordings`, and the output then says it is not a release decision.
- Why: a reworded description passes every contract check and can still change what an agent
  does (M6). "Nobody measured it" is the honest state, and a gate that treats it as a pass makes
  the measurement optional. The hash makes "fresh" exact: any later edit makes the recording stale.
- Held by: `tests/test_gate.py::test_a_changed_model_view_needs_a_fresh_real_recording`

## GATE-D5: Worse means a one-sided Fisher's exact test at p < 0.05
- Decision: with fresh recordings of both, the candidate is worse when a one-sided Fisher's
  exact test of its success count against the release's gives p < 0.05. The reason gives both
  rates with 95% Wilson intervals, p, and the smallest drop the samples detect 80% of the time.
  Without a recording of the release the rate isn't compared, and a NOTE says so.
- Why: the plan's rule. A point estimate moves between runs, so a lower number alone doesn't
  block; the detectable drop stops a pass from being read as "no change".
- Held by: `tests/test_gate.py::test_a_significantly_lower_rate_blocks_and_a_small_drop_does_not`

## GATE-D6: A person can accept unmeasured and needs-review, for one surface, in writing
- Decision: an acceptance file names the candidate's surface hash and gives a written reason for
  `unmeasured` and/or `needs-review`. Those reasons become ACCEPTED, with the reason shown. It
  can't accept anything else, and it is ignored, with a NOTE, for any other surface.
- Why: both rules say "a person must decide". Without a way to record that decision the gate
  would block forever, and people would route around it. Binding it to one surface hash means a
  waiver can't quietly cover the next change.
- Held by: `tests/test_gate.py::test_acceptance_applies_to_its_own_surface_and_rules_only`,
  `tests/test_gate.py::test_an_acceptance_lets_one_unmeasured_candidate_through`

## ENV-D2: v1.0.0 ships with check_meter unmeasured, accepted by the owner in writing
- Decision: the owner accepted on 2026-12-17 that `check_meter` (added in M3b) is released
  without an agent measurement. `gate/accept.json` records it for surface `bbda11ce…` only.
- Why: no real model can be run (AGT-D8), so the gate's "unmeasured" (F-36) can't be cleared
  by a recording. Leaving the gate blocked forever would teach people to skip it; dropping the
  rule would hide the gap. A written acceptance for one surface keeps both the rule and the gap
  visible: the gate shows the reason as ACCEPTED, and the README and release notes say what is
  not measured.
- Held by: `tests/test_accept_file.py::test_the_acceptance_names_the_committed_surface`,
  `tests/test_accept_file.py::test_only_unmeasured_is_accepted_with_the_owners_dated_reason`

## ENV-D3: The release job writes with the run's own token, and only that job can write
- Decision: `release.yml` reads by default (`contents: read`); only the `release` job gets
  `contents: write`, and it uses `${{ github.token }}`, the token GitHub makes for each run.
- Why: CLAUDE.md says CI never has a secret. The run's token isn't one: nobody stores it, it
  expires with the run, and it can reach only this repository. The tests, interop and gate jobs
  run code under test, so they get no write access at all.
- Held by: `tests/test_release_workflow.py::test_it_runs_for_a_version_tag_or_by_hand_and_only_the_release_job_can_write`

## ENV-D4: A failed run gets no release, not a release marked as failed
- Decision: the `release` job needs the tests, interop and gate jobs, with no `if:` of its own.
  The pack script checks their reports again and refuses (exit 1, nothing written) a missing,
  empty or failed report, or a gate that didn't pass.
- Why: a release is what people install and cite, so "published with a warning" still
  publishes. Checking twice means one edit, such as an `if: always()` added for debugging,
  can't publish a failed run.
- Held by: `tests/test_evidence_pack.py::test_a_failed_run_gets_no_pack`,
  `tests/test_release_workflow.py::test_the_release_needs_the_full_suite_on_both_oses_interop_and_the_gate`
