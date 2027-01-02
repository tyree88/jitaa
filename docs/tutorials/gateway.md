# 4. Use it with your MCP gateway

**Value:** you keep your gateway and its one address. JITAA connects to it like to any MCP server, and adds approval and a stop for each agent.

Do the [set-up](README.md#set-up-once) first.

## The gateway

If you already have a gateway, use its address and token. Otherwise use [`gateway.py`](../../examples/tutorials/gateway.py), a small one that puts both practice servers behind one address. Only JITAA gets its token.

## Run it

1. In a new terminal, run `. ./.env`, then `python3 gateway.py`.
2. In **Connections**, connect an **MCP server** named `Company gateway` with the address `http://127.0.0.1:3197/mcp` and the value of `GATEWAY_TOKEN`.
3. Connect an agent named `analyst` with only **Company gateway** ticked. Paste its two lines in two terminals.
4. Run `python3 watch.py ana payments_failed_payments` in one and `python3 watch.py ben orders_late_orders` in the other. Approve both.

![Two processes of analyst read two different tools, and both lines end at Company gateway](img/gateway.jpg)

*Two agents read two servers through one gateway.*

5. Choose **Cut** on the line of ana. The agent of ben keeps reading through the same gateway.

## What your gateway needs

- It speaks Streamable HTTP.
- It passes on the read-only mark (`readOnlyHint`) of each tool. JITAA offers only tools with that mark.
- Its token belongs to JITAA alone. An agent that has the token can go around JITAA.

**Next:** [5. Connect any MCP client](mcp-client.md).
