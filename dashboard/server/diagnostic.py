"""Disposable worker protocol. The host independently verifies every message."""
import json


def observation(check, v):
    if check == "replicas":
        return (f"{v['count']}/{v['desired']} ready · {v['updated']} updated · "
                f"{v['available']} available" + ("" if v["desired"] else " · zero desired"))
    if check == "restarts":
        return f"{v['restarts']} recorded restarts"
    if check == "events":
        return ("Kubernetes recorded " + ", ".join(v["warnings"]) if v["warnings"] else
                "No recognized warnings. The cause remains unresolved.")
    detail = f"{v['phase']} · {v['count']}/{v['desired']} containers ready · {v['restarts']} restarts"
    if v["reasons"]:
        detail += " · current " + ", ".join(v["reasons"])
    if v["previous"]:
        detail += " · previous " + ", ".join(v["previous"])
    return detail


def session(role):
    catalog = yield dict(tool="discover" if role == "triage" else "related")
    known = {item["uid"] for item in catalog}
    turn = 1
    while True:
        proposal = yield dict(tool="plan", turn=turn)
        action, uids = proposal["action"], proposal["uids"]
        if not known.issuperset(uids):
            raise ValueError
        if role == "diagnosis" and action == "finish":
            yield dict(tool="reviewRepair")
        if action in ("handoff", "finish", "clarify"):
            yield dict(tool=action, uids=uids)
            return
        yield dict(tool="request", check=action, uids=uids)
        results = {}
        for uid in uids:
            results[uid] = yield dict(tool="read", uid=uid)
        yield dict(tool="close")
        for uid, data in results.items():
            yield dict(tool="report", uid=uid, answer=observation(action, data))
        turn += 1


if __name__ == "__main__":
    try:
        steps = session(json.loads(input())["role"])
        step = next(steps)
        while True:
            print(json.dumps(step), flush=True)
            step = steps.send(json.loads(input()))
    except (EOFError, BrokenPipeError, StopIteration):
        pass
