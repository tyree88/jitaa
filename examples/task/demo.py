"""End one local task while a provider is reading. The other task keeps working."""

from time import monotonic

from authorization import Authority, MetadataTool


def main():
    permissions = {("owner", "agent-a", "item-a"), ("owner", "agent-b", "item-b")}
    authority = Authority(permissions, monotonic, engine="rust")
    a, b = authority.task("owner"), authority.task("owner")
    first = authority.approve_read("owner", worker="agent-a", resource="item-a", duration=60, request_key="a", task=a)
    second = authority.approve_read("owner", worker="agent-b", resource="item-b", duration=60, request_key="b", task=b)

    def read(agent, handle, resource, end=False):
        called = False

        def provider(item, request_id):
            nonlocal called
            called = True
            if end:
                authority.end_task("owner", a)
            return {"region": "east"}

        # Only this synthetic host uses the agent name as its verified channel.
        tool = MetadataTool(authority, lambda channel: channel, provider)
        try:
            tool.invoke(agent, dict(handle=handle, action="metadata.read", resource=resource))
        except PermissionError:
            return "withheld" if called else "denied"
        return "allowed"

    print("task A read:", read("agent-a", first, "item-a"))
    print("task B read:", read("agent-b", second, "item-b"))
    print("task A ended during a read:", read("agent-a", first, "item-a", end=True))
    print("task A next read:", read("agent-a", first, "item-a"))
    print("task B read:", read("agent-b", second, "item-b"))


if __name__ == "__main__":
    main()
