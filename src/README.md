# JITAA

**Just-in-Time Agent Access.** Give an AI agent access to one read for a short time. End that access while the agent keeps running.

`jitaa` is the Python library. It checks your approval before the query, and again before the result goes out. It needs Python 3.12 or newer and has no dependencies.

```sh
python3 -m pip install jitaa
```

This example gives each support ticket its own tool, which can read one order:

```python
from time import monotonic
from jitaa import Authority

orders = {"order-1042": {"status": "packed", "email": "customer@example.com"}}  # Your database.

def open_ticket(agent, order_id):
    # Your code calls this when it assigns a ticket, after it checked that the order belongs to the customer.
    access = Authority({("support-app", agent, order_id)}, monotonic)  # Who may approve what for whom.
    grant = access.approve_read("support-app", worker=agent, resource=order_id,
                                duration=300, request_key="ticket")  # Seconds. 300 is the most.

    def lookup_order(order_id: str) -> dict:
        """Look up the status of an order."""
        try:
            with access.reading(lambda: agent, grant, order_id):  # Checks before and after the query.
                return {"status": orders[order_id]["status"]}     # Return only what the agent may see.
        except PermissionError:
            return {"error": "Access ended. Do not retry."}

    return lookup_order, lambda: access.close("support-app", grant, "cancelled")

lookup_order, end_access = open_ticket("agent-1", "order-1042")
other_lookup, _ = open_ticket("agent-2", "order-1042")
print(lookup_order("order-1042"))    # {'status': 'packed'}

end_access()                         # Call this from your stop button or loop detector.
print(lookup_order("order-1042"))    # {'error': 'Access ended. Do not retry.'} The database was not called.
print(other_lookup("order-1042"))    # {'status': 'packed'} The other agent keeps working.
```

Give `lookup_order` to your agent framework as an ordinary function tool. The agent never sees the grant.

## Limits

- **This is an early version.** It is not proven in production, and nobody has reviewed it from outside.
- **It cannot take data back.** What the agent already received stays with it.
- **It controls only the calls that go through it.** An agent with its own credentials for the same data can go around it.
- **A restart ends all open access.** The library keeps its state in memory.
- **Python has one engine here.** `Authority(engine="rust")` needs a second package that is not on PyPI yet. Build it [from source](https://github.com/tyree88/jitaa/blob/main/docs/first-protected-tool.md).

## More

- [Python guide](https://github.com/tyree88/jitaa/blob/main/docs/python.md): async tools, framework binding and the full API
- [Exact rules and trust boundary](https://github.com/tyree88/jitaa/blob/main/docs/reference.md#how-jitaa-decides)
- [Dashboard](https://github.com/tyree88/jitaa#try-it-in-the-dashboard): approve, watch and cut access to MCP tools. Agents connect to it with [`jitaa-client`](https://pypi.org/project/jitaa-client/).
- [Report a vulnerability](https://github.com/tyree88/jitaa/blob/main/SECURITY.md)
