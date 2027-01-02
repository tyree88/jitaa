"""Two read-only MCP servers over one database. Only this program has the database password."""
import os
import sys
from hmac import compare_digest
from typing import TypedDict

import psycopg
import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False)
payments, orders = MCPServer("Payments", version="1"), MCPServer("Orders", version="1")


def ask(question, query):
    with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5) as db:
        print("The database was read:", question, flush=True)
        return db.execute(query).fetchone()


class FailedPayments(TypedDict):
    failed: int
    total_cents: int
    customers: str


@payments.tool(annotations=READ_ONLY)
def failed_payments() -> FailedPayments:
    """How many payments failed, and for how much."""
    return FailedPayments(zip(FailedPayments.__annotations__, ask("failed_payments", """
        select count(*), coalesce(sum(amount_cents), 0), coalesce(string_agg(customer_email, ', '), '')
        from payments where state = 'failed'""")))


class LateOrders(TypedDict):
    late: int
    customers: str


@orders.tool(annotations=READ_ONLY)
def late_orders() -> LateOrders:
    """How many orders are late."""
    return LateOrders(zip(LateOrders.__annotations__, ask("late_orders", """
        select count(*), coalesce(string_agg(customer_email, ', '), '') from orders where state = 'late'""")))


server, port = {"payments": (payments, 3199), "orders": (orders, 3198)}[sys.argv[1]]
app = server.streamable_http_app()
expected = ("Bearer " + os.environ["TOOL_TOKEN"]).encode()


async def guarded(scope, receive, send):
    """Refuse every caller that does not send the token."""
    if scope["type"] == "http" and not compare_digest(dict(scope["headers"]).get(b"authorization", b""), expected):
        await send({"type": "http.response.start", "status": 401, "headers": []})
        await send({"type": "http.response.body", "body": b""})
    else:
        await app(scope, receive, send)


uvicorn.run(guarded, host="127.0.0.1", port=port, log_level="warning")
