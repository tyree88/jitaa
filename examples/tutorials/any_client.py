"""An ordinary MCP client. Only the address and the key come from JITAA."""
import asyncio
import os

from fastmcp import Client
from fastmcp.client.auth import BearerAuth


async def main():
    async with Client(os.environ["EA_MCP_GATEWAY"], auth=BearerAuth(os.environ["EA_MCP_KEY"])) as client:
        tool = next(t for t in await client.list_tools() if t.title == "failed_payments")
        print("Waiting for your approval in the dashboard.", flush=True)
        answer = await client.call_tool(tool.name, raise_on_error=False)
        print(answer.structured_content or "No access.")


asyncio.run(main())
