// PROTO-13: the TypeScript SDK client (@modelcontextprotocol/client, pinned in ../package.json)
// starts a server over stdio, lists its tools and calls one, then prints what it saw as JSON.
//
//   node list-and-call.mjs <legacy|2026-07-28> <tool> <arguments-json> -- <command> [args...]
//
// "legacy" negotiates 2025-11-25 with initialize; "2026-07-28" pins the new revision.
// tests/test_ts_interop.py runs it against energy_mcp and checks the output.
import { Client } from "@modelcontextprotocol/client";
import { StdioClientTransport } from "@modelcontextprotocol/client/stdio";

const [mode, tool, argumentsJson, separator, command, ...args] = process.argv.slice(2);
if (!["legacy", "2026-07-28"].includes(mode) || separator !== "--" || !command) {
  console.error("usage: node list-and-call.mjs <legacy|2026-07-28> <tool> <arguments-json> -- <command> [args...]");
  process.exit(2);
}

const client = new Client(
  { name: "mcp-server-qa-ts-interop", version: "0.0.0" },
  { versionNegotiation: { mode: mode === "legacy" ? "legacy" : { pin: mode } } },
);
const transport = new StdioClientTransport({ command, args, stderr: "ignore" });
try {
  await client.connect(transport);
  const tools = await client.listTools();
  const result = await client.callTool({ name: tool, arguments: JSON.parse(argumentsJson) });
  console.log(JSON.stringify({
    protocolVersion: client.getNegotiatedProtocolVersion() ?? null,
    server: client.getServerVersion()?.name ?? null,
    tools: tools.tools.map((t) => t.name),
    isError: result.isError ?? false,
    structuredContent: result.structuredContent ?? null,
  }));
} finally {
  await client.close();
}
