# M3b Conformance Implementation Plan

> Second half of milestone 3 (M3a merged in PR #4). Built from a cloud session (Linux) on
> 2026-12-12; CI covers Windows. Steps use checkbox (`- [ ]`) syntax.

**Goal:** `mcpqa` checks cancellation and the race conditions around it, `energy_mcp` gets the
slow read-only `check_meter` tool that makes cancellation testable, the checks run in CI
against the official `server-everything`, and one TypeScript SDK client lists and calls a tool
on `energy_mcp`. Plus lesson 03b.

**Spec:** [`docs/plan.md`](../../plan.md) milestone 3 and the owner-approved M3 calls in the
[M3a plan](2026-11-22-m3a-conformance.md) (`check_meter` with progress, `server-everything`,
`@modelcontextprotocol/client` 2.4.0). Rules from the cancellation pages of both revisions
(2026-07-28 `basic/patterns/cancellation`, 2025-11-25 `basic/utilities/cancellation`, read
2026-12-12 from the spec repository).

## What the spec says

| Rule | 2026-07-28 | 2025-11-25 |
|---|---|---|
| How a client cancels | stdio: `notifications/cancelled` (MUST); Streamable HTTP: closing the SSE response stream, which the server MUST treat as cancellation | `notifications/cancelled` on every transport |
| What the server does | SHOULD stop processing, free resources and not send a response | same |
| Late or unknown cancellations | MUST handle the race gracefully; invalid cancellations SHOULD be ignored | same |

## What the SDK does (spikes on mcp 2.3.0, a bare `MCPServer` with a slow tool that reports progress)

| Case | Seen | Spec |
|---|---|---|
| stdio, both revisions: `notifications/cancelled` mid-call | progress stops at once, no response; a `ping` during the call is answered | conforms |
| HTTP 2026-07-28: client closes the SSE stream mid-call | the handler is cancelled (`CancelledError` in the tool) | conforms, but invisible from outside |
| HTTP 2025-11-25: `notifications/cancelled` mid-call | 202; progress stops; **the call's stream then carries `-32800 "Request cancelled"`** | SHOULD NOT answer: **F-18** |

## Calls I made (check these in the PR)

- **PROTO-D6, `--slow-call`:** the plugin takes `--slow-call '{"name": ..., "arguments": {...}}'`:
  a call that takes a few seconds and reports progress. It must be a tool annotated
  `readOnlyHint: true` unless `--allow-writes` is given. Without it the cancellation checks are
  "not applicable: no --slow-call given". For `energy_mcp` it is
  `check_meter` with `{"meter_id": "MTR-0001"}`; for `server-everything`,
  `trigger-long-running-operation` with `{"duration": 5, "steps": 10}`.
- **PROTO-D7, what "stopped" means from outside:** the check waits for two progress
  notifications, measures the interval between them, cancels, then watches for three
  intervals (bounded by `--mcpqa-timeout`). One progress notification that was already on
  its way is allowed; any later one fails. Over HTTP on 2026-07-28 stopping can't be seen from
  outside (the stream that would carry it is gone), so the cancellation checks are "not
  applicable" there and `test_disconnect_mid_call_is_harmless` covers that case. The
  repo's own test then reads `energy_mcp`'s log to check that the work really stopped.
- **PROTO-D8, F-18 in `energy_mcp`:** the HTTP edge drops a `-32800` response to a request
  the client cancelled, so the cancelled call's stream ends with no answer, as on stdio.
- **`check_meter(meter_id)`:** read-only, scope `meters:read`. It runs ten steps, 0.5 s each,
  and reports progress after each step when the caller sent a `progressToken`. Its result is
  computed from the seeded world (the meter's readings and its open alerts), so it is
  deterministic. Its log line `check_meter MTR-0001 cancelled after step N` (stderr) is
  what the repo test reads.
- **`server-everything` pin:** 2.4.1 (2026-12-05), the newest release when this was built; the
  M3a plan named 2.3.1, the newest then. It runs over stdio in its own CI job (Ubuntu, Node 24).
  Its outcome per check and revision is committed in `interop/server-everything.expected.json`;
  any difference fails the job.

## Checks (in `mcpqa/conformance/test_cancellation.py`)

| Check | Rule | Level | Broken copy that must fail it |
|---|---|---|---|
| `test_cancel_stops_progress` | after `notifications/cancelled`, no more progress for that call | SHOULD | `ignores-cancellation` (stdio front drops the notification) |
| `test_cancel_gets_no_response` | and no response | SHOULD | `ignores-cancellation`; `answers-after-cancel` (work stops, but `-32800` is sent) |
| `test_late_cancel_is_ignored` | cancelling a finished call, an unknown id, or with malformed params gets no reply and the server keeps answering | MUST | `answers-late-cancel` (answers those with an error) |
| `test_disconnect_mid_call_is_harmless` | over HTTP, closing the stream mid-call leaves the server answering | MUST | `hangs-after-disconnect` (HTTP; a lock that is never released when the client goes away) |

## "Client timeouts" in the M3 scope

The spec's timeout rule is about the side that sends a request: when it gives up waiting, it
SHOULD cancel (stdio: `notifications/cancelled`; Streamable HTTP 2026-07-28: close the stream).
From the server's side a client timeout is therefore a cancellation, possibly arriving after
the work is done. That is what `test_cancel_*`, `test_late_cancel_is_ignored` (the race) and
`test_disconnect_mid_call_is_harmless` check. `mcpqa`'s own waits are bounded by
`--mcpqa-timeout` (M3a); no separate server check is needed.

## Requirements

- **SRV-09:** `check_meter`'s result, progress and scope.
- **PROTO-10:** the cancellation checks and their broken copies.
- **PROTO-11:** `energy_mcp` stops a cancelled `check_meter` on every transport and revision,
  and never answers a cancelled call (F-18, PROTO-D8).
- **PROTO-12:** the `server-everything` run matches its recorded outcomes.
- **PROTO-13:** a `@modelcontextprotocol/client` 2.4.0 client lists the tools and calls
  `list_meters` over stdio.

## Outcome on server-everything

22 checks pass, 3 are not applicable, 7 fail, each explained by a finding: F-19 (it stops
checking the protocol version after its first request), F-20 (silent on malformed stdio lines,
as F-13), F-21 (accepts any cursor, as F-14).

## Steps

- [x] `check_meter`, SRV-09, the scope, and the contract tests that counted four tools.
- [x] The four checks, `--slow-call`, and four broken copies (PROTO-10); F-18 and the edge fix (PROTO-11).
- [x] `interop/`: npm lockfile pinning `server-everything` 2.4.1 and `@modelcontextprotocol/client`
  2.4.0; the expected-outcome file; the TypeScript check; CI job `interop` (PROTO-12, PROTO-13).
- [x] README, plan status (M3 done after merge), lesson 03b.
