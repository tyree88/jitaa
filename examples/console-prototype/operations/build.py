"""Build an offline UI from actual local decisions, using only synthetic fixtures."""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from authorization import Authority, MetadataTool
from scenario import LocalWorker, Scenario
from workers import Host

WORKERS = ("worker-a", "worker-b", "worker-c", "worker-d")
MODES = (
    ("normal", "during", "before", "normal"),
    ("before", "normal", "normal", "during"),
    ("normal", "expired", "during", "before"),
    ("during", "normal", "before", "normal"),
    ("expired", "before", "normal", "during"),
    ("during", "normal", "before", "expired"),
)


def capture(host, modes, start, run=0):
    lab = Scenario(now=start)
    auth = Authority({(lab.owner, w, r) for w in WORKERS for r in ("alpha", "beta")}, lab.clock)
    tasks, rows = [], []
    for i, mode in enumerate(modes):
        worker = WORKERS[i]
        resource = "alpha" if i < 2 else "beta"
        duration = 120 if mode == "expired" else 300
        key = f"asg-{1042+4*run+i}"
        handle = auth.approve(lab.owner, worker=worker, recipient=worker, action="metadata.read",
                              resource=resource, request_key=key, duration=duration)
        tasks.append((worker, resource, handle, key, duration, mode))

    for step in range(4):
        # Use the same synthetic clock for every replay. Separate successive calls.
        order = (0, 1) if len(tasks) == 2 else (3, 2, 1, 0)
        for position, i in enumerate(order):
            worker, approved, handle, key, duration, mode = tasks[i]
            moment = start + [5, 41, 94, 124][step] + position*3
            target = approved
            if step == 1 and (run+i) % 2:
                target = "beta" if approved == "alpha" else "alpha"
            when = mode if step == 3 else "normal"
            lab.now = moment
            offset = len(auth.events)
            count = len(lab.calls)
            if when == "before":
                auth.close(lab.owner, handle, "cancelled")
            lab.now = moment + .1

            def lookup(resource, request_id):
                lab.now = moment + .2
                data = lab.metadata(resource, request_id)
                if when == "during":
                    lab.now = moment + .3
                    auth.close(lab.owner, handle, "cancelled")
                lab.now = moment + .4
                return data

            tool = MetadataTool(auth, host.verify, lookup)
            try:
                result = host.worker(worker).invoke(tool, dict(handle=handle, action="metadata.read", resource=target))
            except PermissionError:
                received = False
            else:
                assert set(result) == {"region"}
                received = True
            if when == "after":
                lab.now = moment + .5
                auth.close(lab.owner, handle, "cancelled")
            events = auth.events[offset:]
            invoke = next(e for e in events if e["phase"] == "invoke")
            reads = len(lab.calls)-count
            assert reads in (0, 1)
            if reads:
                assert lab.calls[-1] == (target, invoke["request_id"])
                assert any(e["phase"] == "release" and e["request_id"] == invoke["request_id"]
                           and (e["decision"] == "allow") == received for e in events)
            expected = "Denied" if target != approved or when in ("before", "expired") else (
                "Withheld" if when == "during" else "Released")
            outcome = "Released" if received else "Withheld" if reads else "Denied"
            assert outcome == expected
            assert all(e["assignment"] == invoke["assignment"] for e in events)
            rows.append(dict(id=invoke["request_id"], assignment=invoke["assignment"], key=key,
                             worker=worker, resource=target, approved=approved, start=start,
                             deadline=start+duration, at=invoke["time"], reads=reads, outcome=outcome,
                             providerAt=moment+.2 if reads else None,
                             events=[{k:e[k] for k in ("time","phase","decision","reason","principal","request_id")}
                                     for e in events]))
    return rows


def collect():
    host = Host(lambda alias: LocalWorker())
    try:
        for alias in WORKERS:
            host.start(alias)
        rows = []
        for run, modes in enumerate(MODES):
            rows.extend(capture(host, modes, 51000+run*330, run))
        cases = {m:capture(host, (m,"normal"), 52650, 5)[-2:] for m in ("before","during","after")}
        for a, b in cases.values():
            revoked = next(e for e in a["events"] if e["phase"] == "cancelled")
            assert b["outcome"] == "Released" and b["at"] > revoked["time"]
            assert a["approved"] == b["approved"] == "alpha"
        return dict(rows=rows[::-1], cases=cases)
    finally:
        host.close()


if __name__ == "__main__":
    dataset = collect()
    html = (HERE/"template.html.in").read_text()
    # Only browser glyphs from the original console. No handles, channels or provider fields.
    icons = (HERE.parent/"art.js").read_text().split("function bot(")[0]
    html = html.replace("/*STYLES*/", (HERE/"app.css").read_text())
    html = html.replace("/*DATA*/", json.dumps(dataset, separators=(",",":")).replace("<","\\u003c"))
    html = html.replace("/*APP*/", icons + (HERE/"app.js").read_text())
    path = Path(sys.argv[1]) if len(sys.argv)>1 else HERE/"Operations.html"
    path.write_text(html)
    print(path, {o:sum(r["outcome"]==o for r in dataset["rows"]) for o in ("Released","Withheld","Denied")})
