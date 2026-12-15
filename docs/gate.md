# Release gate rules

`mcpqa gate` answers one question: may this candidate replace the last release? It runs every
check below, lists every reason (BLOCKED, ACCEPTED, PASSED, NOTE), then gives its verdict: PASS
when nothing is BLOCKED. Exit codes: 0 pass, 1 blocked, 2 an input error. Requirements GATE-01..08;
the decisions behind each rule are GATE-D1..D6 in `decisions.md`.

```
mcpqa gate --release release.json --target "stdio:[...]" [--recording run.jsonl ...] [--accept accept.json]
```

## The checks

| Check | Blocks when | Rule |
|---|---|---|
| contract | `mcpqa diff` (`compatibility.md`) finds a **breaking** change | GATE-D2 |
| contract | a change **needs review** and is not to what a model reads (for example a resource or prompt description, a riskier tool hint, an unknown schema keyword in an output schema). Acceptable | GATE-D2 |
| scan | a live `mcpqa scan` of the candidate has a **high** finding (medium and low are counted in a NOTE) | GATE-D3 |
| conformance | an `mcpqa.conformance` check fails against the candidate | GATE-D3 |
| contracts | an `mcpqa.contracts` check fails against the candidate | GATE-D3 |
| measured | what a model reads changed and no recording of the candidate is fresh: **unmeasured**. Acceptable | GATE-D4 |
| rate | both have fresh recordings, and the candidate's success rate is lower by a one-sided Fisher's exact test at p < 0.05: **worse** | GATE-D5 |

**What a model reads** is, per tool, its name, description and input schema, ordered by name
(`mcpqa.surface.model_view`). A tool added or removed, a description reworded or an input schema
changed in any way changes it. A title, an annotation or an output schema doesn't: a model in
the agent loop isn't given those. A change to what a model reads needs no review in the contract
check: the recording is its review.

A recording is **fresh** for a set of tools when its header gives that set's hash
(`model_view_sha256`) and it isn't **synthetic**. A recording from the fake Ollama is synthetic
(AGT-D8): its rates are written in a script, not measured. With `--accept-synthetic-recordings`
it counts, and the output opens with "NOT A RELEASE DECISION".

The **rate** check reports both success rates with 95% Wilson intervals, the p-value, and the
smallest drop the two samples detect 80% of the time. Without a fresh recording of the release
it can't compare, and says so in a NOTE: the candidate's own measurement still satisfies
"measured".

## Acceptance

An acceptance file lets a person take responsibility for what the gate can't decide:

```json
{"mcpqa_accept": 1, "candidate": "<the candidate surface hash the gate printed>",
 "accepts": {"unmeasured": "why it is acceptable, in words", "needs-review": "..."}}
```

- Only `unmeasured` and `needs-review` can be accepted. Breaking, a high scan finding, a failed
  check and a worse rate can't (GATE-D6).
- It names one candidate surface, every tool, resource and prompt on every revision, by hash.
  Any change to the surface voids it, and the gate says the file was ignored.
- An accepted reason stays in the output as ACCEPTED, with the written reason, so a reader sees
  what was waived and why.

`scripts/release_gate.py` uses `gate/accept.json` from the candidate when it exists.
