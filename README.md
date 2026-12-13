# mcp-server-qa

QA for the tool layer of AI agents: a small MCP server and the test suite that proves it follows the protocol, keeps its tool contracts, resists attacks, and works for an agent that uses it.

Status: M0 scaffold, M1 server and M2 auth done (`v0.1.0`); M3 conformance in review (M3a merged, M3b open). Plan: [docs/plan.md](docs/plan.md).

## Run the server

Windows PowerShell, in the repo folder, after `python -m venv .venv` and
`.\.venv\Scripts\python -m pip install -r requirements.txt`:

```powershell
.\.venv\Scripts\python -m energy_mcp                               # stdio (what Claude launches), read-only
```

All data is synthetic (seed 42): 20 meters at 6 sites, a week of hourly readings, 50 alerts.

**Who the caller is on stdio.** The server reads two environment variables:

- `ENERGY_MCP_SCOPES`: space-separated. The default is `meters:read alerts:read reports:read`, which is read-only.
- `ENERGY_MCP_OPERATOR`: default `local-operator`. It is recorded as `acknowledged_by`.

Set `ENERGY_MCP_SCOPES` to `meters:read alerts:read reports:read alerts:write` to let `acknowledge_alert` write. An unknown scope stops the server at startup.

**HTTP** is an OAuth 2.1 resource server, and there is no unauthenticated mode. It needs your token issuer's public key (a PEM file) and its name:

```powershell
.\.venv\Scripts\python -m energy_mcp --transport http --port 8000 --public-key issuer.pem --issuer https://issuer.example
```

- It serves Streamable HTTP at `http://127.0.0.1:8000/mcp`. That URL is also the audience its tokens must carry; change it with `--resource`.
- It publishes RFC 9728 metadata at `/.well-known/oauth-protected-resource/mcp`.
- It accepts RS256 `at+jwt` access tokens. Each tool, resource and prompt needs its own scope, and `alerts:write:ALR-0042` acknowledges only that one alert.
- The rate limit is 60 requests per minute per caller (`--rate-limit`, `--rate-window`).

The tests mint their own tokens; see `tests/issuer.py`.

## Check any MCP server with mcpqa

`mcpqa` is a pytest plugin that checks a server's protocol conformance and its tool contracts on both revisions (2025-11-25 and 2026-07-28). It speaks the protocol with its own client, not an SDK. Run it in Windows PowerShell, in the repo folder:

```powershell
.\.venv\Scripts\python -m pytest --pyargs mcpqa.conformance -rs --% --target "stdio:[\"C:\\path\\to\\python.exe\", \"-m\", \"energy_mcp\"]"
```

`--%` makes Windows PowerShell 5.1 pass the rest of the line unchanged; without it, 5.1 strips the inner quotes and the JSON breaks. In PowerShell 7.3 or later, `--target 'stdio:["C:\\path\\to\\python.exe", "-m", "energy_mcp"]'` works as written.

- **Targets:**
  - `stdio:` followed by a JSON array, which is exact. Use this for Windows paths.
  - `stdio:` followed by a command line.
  - An `http://` URL, with `--token-env NAME` naming the environment variable that holds the bearer token. The token never goes on the command line.
- **Revisions:** `--protocol-version` picks one revision; the default is both.
- **Read-only:** it calls only tools annotated read-only.
- **Cancellation:** `--slow-call '{"name": "tool", "arguments": {...}}'` names a read-only call that takes a few seconds and reports progress. The cancellation checks start it, cancel it and watch what follows. For `energy_mcp` that is `{"name": "check_meter", "arguments": {"meter_id": "MTR-0001"}}`. Quote it like `--target` (after `--%` in Windows PowerShell 5.1). Without it, those checks are not applicable.
- **Not applicable:** a check that doesn't apply to the target is reported as `not applicable: <reason>`, never as a silent pass.
- **Proof the checks can fail:** each check has a broken copy of `energy_mcp` that it must catch (`energy_mcp --variant NAME`, tests only). See `tests/test_conformance.py`.
- **A server we didn't write:** CI also runs every check against the official `@modelcontextprotocol/server-everything` (pinned in `interop/package.json`). Its outcome per check is recorded in `interop/server-everything.expected.json`; each of its 7 failures is explained by a finding (F-19, F-20, F-21 in [docs/findings.md](docs/findings.md)).
- **A client we didn't write:** the TypeScript SDK client (`interop/ts/list-and-call.mjs`) lists `energy_mcp`'s tools and calls one on both revisions.

To run those two locally you need Node 24 (Windows PowerShell, in the repo folder):

```powershell
cd interop; npm ci; cd ..
.\.venv\Scripts\python -m pytest tests/test_server_everything.py tests/test_ts_interop.py
```

### Tool contracts

A second suite tests every tool against its own published schemas (Windows PowerShell, in the repo folder):

```powershell
.\.venv\Scripts\python -m pytest --pyargs mcpqa.contracts -rs --% --target "stdio:[\"C:\\path\\to\\python.exe\", \"-m\", \"energy_mcp\", \"--check-step-seconds\", \"0\"]"
```

- **Valid inputs** (the smallest, every boundary value, then generated ones) must get a result, never a JSON-RPC error, and a success must match the tool's `outputSchema`.
- **Invalid inputs** (wrong types, missing or unexpected properties, out of range), each confirmed invalid with `jsonschema` first, must be refused with `isError` or `-32602`.
- **Published schemas** must be valid JSON Schema.
- **Real IDs:** generated strings are partly taken from the server's own list results, so calls reach real records, not just "unknown ID".
- **Budget:** `--contract-examples N` generated calls per tool and revision (default 50). Runs are deterministic, and a failure is shrunk to the smallest input that still fails.
- `energy_mcp`'s `check_meter` takes 5 s per successful call by default; the hidden `--check-step-seconds 0` above makes it instant. The broken copies are in `tests/test_contracts.py`.

### Surface snapshot and diff

`mcpqa snapshot` records everything a client sees before calling anything (tools with their schemas, description hashes and annotations, resources, templates, prompts), per protocol revision. `mcpqa diff` says which changes between two snapshots are **breaking**, **need review** or are **compatible**, by the rules in [`docs/compatibility.md`](docs/compatibility.md). Try it on `energy_mcp`'s committed surfaces (Windows PowerShell, in the repo folder):

```powershell
.\.venv\Scripts\python -m mcpqa diff docs\surface\energy_mcp.json docs\surface\energy_mcp-v2.json
.\.venv\Scripts\python -m mcpqa snapshot -o v2.json --% --target "stdio:[\"C:\\path\\to\\python.exe\", \"-m\", \"energy_mcp\", \"--surface\", \"v2\"]"
```

- **Inputs and outputs are judged in opposite directions:** lowering an input's `maximum` is breaking (old clients may send more), removing an output field is breaking (old clients read it), adding an output field is compatible.
- **Descriptions always need review:** they are what the model reads, so a changed description can change an agent's behaviour without any schema change.
- **What the rules can't decide** (a changed `pattern`, an `anyOf`, an unknown keyword) needs review, never "compatible".
- `diff` exits 1 on a breaking change (`--fail-on needs-review` to be strict) and 2 on a usage error, so it can gate CI.
- `--surface v2` serves a changed `energy_mcp` with 14 planted changes; `tests/test_surface_diff.py` requires the diff to report exactly those. `docs/surface/energy_mcp.json` must equal the live server, so any surface change shows up in review.

### Scan for tool poisoning and rug pulls

`mcpqa scan` looks for text that could steer an agent against its user: hidden instructions, invisible Unicode (tag characters are decoded), "don't tell the user", a tool's description naming another tool, parameters that ask for the conversation, padding that hides text. On a live server it also **uses** the server (each read-only tool that needs no arguments, once) and lists it again, because a rug pull waits for its first use. Pins catch the slower kind: approve once, then flag every changed description (Windows PowerShell, in the repo folder):

```powershell
.\.venv\Scripts\python -m mcpqa scan --snapshot docs\surface\energy_mcp.json --approve pins.json
.\.venv\Scripts\python -m mcpqa scan --snapshot docs\surface\energy_mcp-v2.json --pins pins.json
```

Findings are high, medium or low; `scan` exits 1 on high (`--fail-on medium` to be strict). Each rule has a broken copy of `energy_mcp` it must catch (`tests/test_scan.py`); the clean server scans with no finding, and `server-everything` with 4 medium ones, each honest text worth a look.


## Try it with Claude (no API key)

Replace `C:\path\to\mcp-server-qa` with the full path of this folder.

**Claude Code** (Windows PowerShell):

```powershell
claude mcp add energy-mcp -- C:\path\to\mcp-server-qa\.venv\Scripts\python.exe -m energy_mcp
```

Then start `claude` and ask: "Using energy-mcp, list the meters at SITE-02." To remove it:
`claude mcp remove energy-mcp`.

**Claude desktop app**: Settings > Developer > Edit Config opens `claude_desktop_config.json`;
add the server and restart the app:

```json
{
  "mcpServers": {
    "energy-mcp": {
      "command": "C:\\path\\to\\mcp-server-qa\\.venv\\Scripts\\python.exe",
      "args": ["-m", "energy_mcp"]
    }
  }
}
```

A recorded run (Claude Code calling `list_meters` over stdio) is in [docs/evidence/](docs/evidence/m1-claude-stdio.md).
