"""Pod-side status checks. Requests only use identifiers from the host's catalog."""
import json


def ask(tool, **args):
    print(json.dumps({"tool": tool, **args}), flush=True)
    return json.loads(input())


def work():
    task = json.loads(input())
    catalog = ask("discover")
    match = next(item for item in catalog if item["uid"] == task["uid"])
    check = match["check"]
    ask("request", uid=match["uid"], check=check)
    while True:
        data = ask("read")
        if check == "restarts":
            finding = f"{data['restarts']} total container restarts"
        elif check == "failures":
            finding = f"{data['failed']} failed pods"
        else:
            label = {"readiness": "ready", "rollout": "updated", "completions": "succeeded"}[check]
            finding = (f"{data['count']} of {data['desired']} {label}" if data["desired"] is not None
                       else f"{data['count']} {label} · no fixed target")
        if not ask("report", finding=finding):
            return


try:
    work()
except (EOFError, BrokenPipeError):
    pass
