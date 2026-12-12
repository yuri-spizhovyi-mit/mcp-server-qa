"""A bare MCPServer (mcp 2.3.0 defaults) with one slow tool, over Streamable HTTP, for the F-18 pin.

Run as `python bare_http_server.py PORT`. Not a test module.
"""

import sys

import anyio
import uvicorn
from mcp.server import MCPServer
from mcp.server.mcpserver import Context

server = MCPServer("bare-slow")


@server.tool()
async def slow(ctx: Context) -> str:
    """Ten steps of 0.2 s, reporting progress after each."""
    for step in range(1, 11):
        await anyio.sleep(0.2)
        await ctx.report_progress(step, 10)
    return "done"


if __name__ == "__main__":
    uvicorn.run(server.streamable_http_app(), host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")
