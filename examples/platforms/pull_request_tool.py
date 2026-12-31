"""A real read-only MCP tool: the live state of one pull request on GitHub. Only this program talks to GitHub."""
import json
import os
from typing import TypedDict
from urllib.request import Request, urlopen

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

REPOSITORY = os.environ.get("REPOSITORY", "tyree88/jitaa")  # Public, so it needs no token.
server = MCPServer("GitHub pull requests", version="1.0.0")  # The dashboard refuses a server without a version.


class PullRequest(TypedDict):
    title: str
    state: str
    draft: bool
    changed_files: int
    author: str


def fetch(number: int) -> PullRequest:
    request = Request(f"https://api.github.com/repos/{REPOSITORY}/pulls/{int(number)}",
                      headers={"Accept": "application/vnd.github+json", "User-Agent": "jitaa-example"})
    with urlopen(request, timeout=10) as reply:
        pull = json.load(reply)
    return {"title": pull["title"], "state": pull["state"], "draft": pull["draft"],
            "changed_files": pull["changed_files"], "author": pull["user"]["login"]}


@server.tool(annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False))
def pull_request(number: int) -> PullRequest:
    """Read the current state of one pull request."""
    return fetch(number)


if __name__ == "__main__":
    port = int(os.environ.get("TOOL_PORT", "3199"))
    server.run("streamable-http", host="127.0.0.1", port=port)  # http://127.0.0.1:3199/mcp
