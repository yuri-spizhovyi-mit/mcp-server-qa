# M4b Contracts Implementation Plan

> Second half of milestone 4 (M4a merged in PR #6). Built from a cloud session (Linux) on
> 2026-12-13; CI covers Windows. Steps use checkbox (`- [ ]`) syntax.

**Goal:** a **surface snapshot** (tools, schemas, description hashes, resources, prompts) and
`mcpqa diff` with written compatibility rules (breaking / needs review / compatible), shown on a
`v2` surface of `energy_mcp` whose planted changes the diff must classify exactly. Plus lesson 04b.

**Spec:** [`docs/plan.md`](../../plan.md) milestone 4. The list methods and their fields are from
the server pages of both revisions (`tools/list`, `resources/list`, `resources/templates/list`,
`prompts/list`, with `nextCursor` pagination); tool annotations and their defaults
(`readOnlyHint` false, `destructiveHint` true, `idempotentHint` false, `openWorldHint` true) from
the tools page. The rules themselves are this project's, written in
[`docs/compatibility.md`](../../compatibility.md): the spec has no compatibility policy.

## Spikes (2026-12-13, over a real stdio wire)

| Spike | Seen |
|---|---|
| `energy_mcp`'s four lists on both revisions | identical on both revisions; the envelopes differ (`_meta`, `ttlMs`, `cacheScope` on 2026-07-28 only), so a snapshot keeps the entries, not the envelope. Static resources have an empty `description` |
| `server-everything` 2.4.1's lists on both revisions | **the surface differs by revision**: 9 tools only on 2026-07-28 (sampling, elicitation, roots, `trigger-event`), 2 only on 2025-11-25 (`toggle-simulated-logging`, `toggle-subscriber-updates`), and one resource template only on 2026-07-28. Its icons are base64 SVGs (most of the bytes); one schema uses the vendor keyword `x-mcp-header`. So a snapshot is per revision (CONT-D7), icons are left out, and an unknown keyword needs review |
| the schema rules against an oracle (Hypothesis from one schema, values the other refuses), 10 single-keyword changes | 8 agree at once. A changed `pattern`: the oracle finds widening values, but no rule can show the absence of narrowing, so it stays "needs review". An optional property added to an **open** schema: the rules say narrows, but random generation never produced the key `site` with a number; with M4a's mutations aimed at the new schema added to the search, the oracle found `{"meter_id": "MTR-0000", "site": 7}` and agrees |
| snapshot twice, both servers | byte-identical (sorted keys, entries keyed by name or URI) |
| v1 against the first v2 | the diff found a change nobody planted: a pydantic docstring published as the output schema's description (F-25) |

## Calls I made (check these in the PR)

- **CONT-D7:** a snapshot per revision; a revision dropped is breaking.
- **CONT-D8:** schemas compared by what they accept, inputs contravariant and outputs covariant;
  properties added or removed compared with `additionalProperties`; local `$ref`s inlined.
- **CONT-D9:** anything the rules can't place, and any description, needs review; annotation
  hints moving to the risky side need review.
- **CONT-D10:** `energy_mcp`'s surfaces are committed and must match the live server; v2 is a
  working second surface (it passes the contract checks), stdio only, never with `--variant`.
- `mcpqa` is now also a command (`python -m mcpqa`, console script `mcpqa`), beside the pytest
  plugin: `snapshot` and `diff` are reports a pipeline consumes, not pass/fail checks per test.
  Exit codes: 0, 1 at or above `--fail-on`, 2 usage error.
- A snapshot stores each description with its SHA-256: the text, so a diff can be read, and the
  hash, so a pinned snapshot is a short fingerprint of what the model was told (M5 builds on it).

## The v2 surface (`energy_mcp --surface v2`, `V2_CHANGES` in `server.py`)

| Change | Rule | Severity |
|---|---|---|
| `get_readings` `limit` maximum 168 to 96 | `input.narrows` | breaking |
| `acknowledge_alert` gains required `reason` | `input.narrows` (required) and `input.widens` (the property) | breaking, compatible |
| `acknowledge_alert` `idempotentHint` true to false | `tool.hint-riskier` | needs review |
| `list_meters` gains optional `supply` | `input.widens` (closed schema) | compatible |
| `list_meters` `site_id` pattern allows 3 digits | `schema.other` (inside `anyOf`) | needs review |
| `check_meter`, `list_meters`, `acknowledge_alert` descriptions | `text.description` | needs review |
| `get_readings` output loses `unit` | `output.widens` | breaking |
| `get_readings` output gains `timezone` | `output.narrows` | compatible |
| new tool `get_tariffs` | `tool.added` | compatible |
| resource `reports://tariff-notes` removed | `resource.removed` | breaking |
| prompt `investigate_alert` gains optional `window_hours` | `prompt.optional-argument-added` | compatible |

## Steps

- [x] Spikes above; generalize `tools.listed_tools` to `listed(session, method, key)`.
- [x] `mcpqa/surface.py` (snapshot), `mcpqa/compat.py` (rules), `mcpqa/cli.py` and `__main__.py`.
- [x] `tests/test_compat.py`: one case per rule; the oracle (`tests/schema_oracle.py`) agrees with
      what the code returns. Planted a rule bug before pushing: both tests fail (F-26 was that
      the oracle test first checked the table, not the code).
- [x] `energy_mcp --surface v2`; `tests/test_surface_diff.py`: exact classification on both
      revisions, the oracle on v2's input changes, v2 passes the contract checks, stdio equals
      HTTP, determinism, pagination, the committed snapshots.
- [x] `server-everything`: its snapshot is stable and differs by revision.
- [x] Requirements CONT-06..09, rtm; decisions CONT-D7..D10; findings F-25, F-26;
      `docs/compatibility.md`; README; plan status.
- [ ] Full suite, push, PR; lesson 04b.
