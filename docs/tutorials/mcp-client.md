# 5. Use it from any MCP client

**Value:** an agent needs no JITAA code. A client that speaks MCP over Streamable HTTP connects with an address and a key.

Do the [set-up](README.md#set-up-once) first. Then connect an agent named `any-client` with **Payments** ticked, and paste its two lines in a terminal.

## Claude Code

Add JITAA as a server:

```sh
claude mcp add --transport http jitaa "$EA_MCP_GATEWAY" --header "Authorization: Bearer $EA_MCP_KEY"
claude mcp get jitaa
```

It says **Connected**. Start `claude` and ask: "How many payments failed?" The request appears on the board.

Claude Code stores this key in its settings file, so use a key made only for it. To remove it, run `claude mcp remove jitaa`.

We checked that Claude Code connects. We did not record a call from it.

## Your own client

[`any_client.py`](../../examples/tutorials/any_client.py) uses FastMCP, an ordinary MCP library. Only the address and the key come from JITAA:

```python
    async with Client(os.environ["EA_MCP_GATEWAY"], auth=BearerAuth(os.environ["EA_MCP_KEY"])) as client:
```

Run `python3 any_client.py` and approve `failed` and `total_cents`. It prints:

```text
{'failed': 2, 'total_cents': 17800}
```

A client that waits less than 45 seconds for an answer can give up before you approve. Set its time limit to 60 seconds or more.

**Next:** [6. Agent to agent (A2A)](a2a.md).
