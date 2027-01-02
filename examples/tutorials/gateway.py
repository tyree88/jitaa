"""Your MCP gateway: one address in front of all your MCP servers."""
import os

from fastmcp import Client, FastMCP
from fastmcp.client.auth import BearerAuth
from fastmcp.server import create_proxy
from fastmcp.server.auth import StaticTokenVerifier

gateway = FastMCP("Company gateway", version="1", auth=StaticTokenVerifier(
    tokens={os.environ["GATEWAY_TOKEN"]: {"sub": "jitaa", "client_id": "jitaa"}}))  # Only JITAA has this token.
for name, port in {"payments": 3199, "orders": 3198}.items():
    server = Client(f"http://127.0.0.1:{port}/mcp", auth=BearerAuth(os.environ["TOOL_TOKEN"]))
    gateway.mount(create_proxy(server), namespace=name)
gateway.run(transport="http", host="127.0.0.1", port=3197)
