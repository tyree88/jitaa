"""End one local task while a provider is reading. The other task keeps working."""

from time import monotonic

import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[2] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
from authorization import Authority, Conversations, Declassifier, MetadataTool


def main():
    permissions = {("owner", "agent-a", "item-a"), ("owner", "agent-b", "item-b")}
    authority = Authority(permissions, monotonic, engine="rust")
    a, b = authority.task("owner"), authority.task("owner")
    first = authority.approve_read("owner", worker="agent-a", resource="item-a", duration=60, request_key="a", task=a)
    second = authority.approve_read("owner", worker="agent-b", resource="item-b", duration=60, request_key="b", task=b)

    policy = {("owner", "agent-a", "peer-a"), ("owner", "agent-b", "peer-b")}
    talk = Conversations(policy, monotonic, lambda channel: channel, engine="rust")
    one = talk.permit("owner", "agent-a", "peer-a", "region-check", 60, questions=3, task=a)
    two = talk.permit("owner", "agent-b", "peer-b", "region-check", 60, task=b)

    def receive(peer):
        return "delivered" if talk.receive(peer, {})["messages"] else "dropped"

    talk.ask("agent-a", dict(conversation=one, text="First question"))
    before = receive("peer-a")
    talk.ask("agent-a", dict(conversation=one, text="Queued question"))

    rules = {("agent-a", "peer-a", "order", "stock-a", "at-least", 3),
             ("agent-b", "peer-b", "order", "stock-b", "at-least", 3)}
    gate = Declassifier(rules, monotonic, lambda channel: channel, engine="rust")
    stock_a = gate.record("stock-a", 5, "agent-a", task=a)
    stock_b = gate.record("stock-b", 5, "agent-b", task=b)

    def propose(agent, peer, evidence):
        return gate.propose(agent, dict(evidence=evidence, transform="at-least", recipient=peer,
                                        purpose="order", output="true"))

    waiting = propose("agent-a", "peer-a", stock_a)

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

    print("task A message before the end:", before)
    print("task A message waiting at the end:", receive("peer-a"))
    try:
        talk.ask("agent-a", dict(conversation=one, text="Next question"))
    except PermissionError:
        print("task A next message: denied")
    else:
        print("task A next message: sent")
    talk.ask("agent-b", dict(conversation=two, text="Other task"))
    print("task B message:", receive("peer-b"))

    try:
        gate.collect("peer-a", waiting)
    except PermissionError:
        print("task A answer waiting at the end: withheld")
    else:
        print("task A answer waiting at the end: delivered")
    try:
        propose("agent-a", "peer-a", stock_a)
    except PermissionError:
        print("task A new answer: denied")
    else:
        print("task A new answer: approved")
    answer = gate.collect("peer-b", propose("agent-b", "peer-b", stock_b))
    print("task B answer:", "delivered" if answer["output"] is True else "unexpected")


if __name__ == "__main__":
    main()
