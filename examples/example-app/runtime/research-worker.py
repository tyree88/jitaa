"""Runs inside a disposable Kubernetes pod. No repository, credentials or model endpoint."""
import json
import re
import sys


def request(tool, **args):
    print(json.dumps(dict(tool=tool, **args)), flush=True)
    return json.loads(input())


def terms(text):
    words = re.findall(r"[a-z][a-z0-9]{2,}", text.lower())
    stop = set("how what why where when which and for with are the that does this can has from have about into please show find give list who any would there they their these code docs project documentation explain does prevent during using use each while relate between after before examples when should relevant words english search terms".split())
    return [w for w in dict.fromkeys(words) if w not in stop and len(w) <= 64][:12]


def work():
    plan = json.loads(input())
    catalog = request("discover")
    words = terms(plan["question"])
    extra = request("keywords")
    words = list(dict.fromkeys(words + terms(extra)))[:18]
    hits = []
    for index, path in enumerate(catalog):
        result = request("search", index=index, terms=words)
        for item in result:
            hits.append((item["score"], index, item["line"], item["text"].strip()))
    # Select the strongest passages across independent sources. The host resolves
    # every reference against this turn's own releases before further access.
    selected = []
    seen = set()
    considered = set()
    for _, index, line, text in sorted(hits, key=lambda hit: -hit[0]):
        if index in considered:
            continue
        considered.add(index)
        if text not in seen:
            seen.add(text)
            selected.append([index, line])
        if len(selected) == 3:
            break
    if not selected:
        request("empty")
        return
    for index, line in selected:
        request("context", index=index, line=line)
    request("answer")
    request("publish")


try:
    work()
except (EOFError, BrokenPipeError):
    sys.exit(1)
