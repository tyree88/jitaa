"""Isolated decisions with the same synthetic inputs in all three paths."""
from dataclasses import astuple, replace
import subprocess
import resource
from jitaa.authorization import Assignment, Authority, Request
from workload import (CANCELLED, EXPIRE, NAMES, PENDING, REASONS, SAMPLES, SCOPE,
                      WARMUP, clock, parallel, peak_bytes, percentiles, require, schedule,
                      summary, track_engine)


REQUESTS = {t: Request("worker", "metadata.read", "alpha", "worker", t, "sample")
            for t in (1, 300)}


def prepare(k):
    duration = 1 if k == EXPIRE else 300
    grant = Assignment("owner", REQUESTS[duration], "sample", float(duration),
                       "cancelled" if k >= CANCELLED else "active")
    return grant, "worker", "metadata.read", "beta" if k == SCOPE else "alpha", (
        "release" if k == PENDING else "invoke"), 1.0


def definition(k):
    grant, worker, action, resource, phase, now = prepare(k)
    request = grant.request
    return (f"{phase.capitalize()} {worker} {action} {resource} {now} {request.worker} "
            f"{request.recipient} {request.resource} {grant.state.capitalize()} {grant.deadline}\n")


def approve(host, k, i):
    """The same case, held by the compiled host, which decides from its own state."""
    grant, worker, action, resource, phase, _ = prepare(k)
    handle = host.approve("owner", None, astuple(replace(grant.request, request_key=f"r-{i}")))[0]
    if grant.state == "cancelled":
        host.close("owner", handle, "cancelled", 0.0)
    return phase, worker, handle, action, resource, f"r-{i}"


def python_host(engine, rows):
    # The compiled host reads this clock and writes its record on every decision. Python's check is given the time
    # and writes nothing, so the two timings do not cover the same work.
    now = [0.0]
    auth = Authority({("owner", "worker", "alpha")}, lambda: now[0], engine=engine)
    check = track_engine(auth, engine)
    host = auth._host if engine == "rust" else None
    decide = host.authorize if host else auth._evaluate

    def run(lane):
        samples = []
        for facts in lane:
            before = clock()
            reason = decide(*facts)
            samples.append((clock() - before, reason))
        return samples

    inputs = [[approve(host, k, f"{j}-{i}") if host else prepare(k) for i, k in enumerate(lane)]
              for j, lane in enumerate(rows)]
    now[0] = 1.0  # Approved at zero, decided at one, like the Python cases.
    elapsed, samples = parallel(inputs, run)
    for k, facts, (_, reason) in zip(flatten(rows), flatten(inputs), samples, strict=True):
        state = "expired" if k == EXPIRE else "cancelled" if k >= CANCELLED else "active"
        held = host.state(facts[2]) if host else facts[0].state
        require(reason == REASONS[k] and held == state, "decision mismatch")
    releases = sum(row.count(PENDING) for row in rows)
    return elapsed, [ns for ns, _ in samples], check(sum(map(len, rows)) - releases, releases)


def flatten(rows):
    return (k for row in rows for k in row)


def measure(engine, lanes, executable):
    warm, measured = [schedule(lanes, size) for size in (WARMUP, SAMPLES)]
    if engine == "native":
        # The executable checks every reason and transition before exiting.
        payload = "".join(definition(k) for k in range(len(NAMES)))
        payload += "".join("".join(map(str, flatten(rows))) + "\n" for rows in (warm, measured))
        result = subprocess.run([executable, str(lanes)], input=payload, text=True,
                                stdout=subprocess.PIPE, check=True)
        first, second = result.stdout.splitlines()
        require(len(first.split()) == WARMUP + 1, "missing native warmup")
        duration, *times = map(int, second.split())
        memory = peak_bytes(resource.RUSAGE_CHILDREN)
        calls = len(times)
    else:
        python_host(engine, warm)
        duration, times, calls = python_host(engine, measured)
        memory = peak_bytes()
    report = summary(duration, times, memory)
    report["native_calls"] = calls
    report["by_case_ns"] = {
        name: percentiles(ns for k, ns in zip(flatten(measured), times, strict=True) if k == kind)
        for kind, name in enumerate(NAMES)
    }
    return report
