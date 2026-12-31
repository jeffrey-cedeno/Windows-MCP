"""Real MCP stdio transport with a synthetic desktop."""
import asyncio
import sys
from bridge import Server, StdioServerParameters, serve, stdio_server
from test_bridge import Fake, TOOLS


async def desktop():
    server = Server("fixture")

    @server.list_tools()
    async def listing():
        return TOOLS

    server.call_tool()(Fake().call_tool)
    async with stdio_server() as io:
        await server.run(*io, server.create_initialization_options())


if __name__ == "__main__":
    if len(sys.argv) == 1:
        asyncio.run(serve(StdioServerParameters(command=sys.executable, args=[__file__, "mock"])))
    else:
        asyncio.run(desktop())
