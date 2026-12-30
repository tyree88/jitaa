"""The run against a real PostgreSQL 17 (#267). One person makes it by hand.

It needs Docker, and the compiled engine built from one commit. From the root of that build:

    PYTHONPATH=src:.:tests python3 -B -m examples.postgres.prove [--record FILE]

It starts one PostgreSQL container, two Docker workers per stage and the write path of `store.py` on the Rust engine
with Tasks. It prints one table, removes everything it started and fails if a row failed.

A row shows four counts. Admitted: the writes that the engine admitted. Asked: the `commit_write` requests that
PostgreSQL's own server log shows. The administrator sets `log_statement = 'all'` for the writer role, and the log
records a request when it starts, so a held or rolled-back request counts. `pg_stat_statements` skips a call that
fails. Committed: the ledger rows `writes` that say `committed`, read over the administrator's connection. Replies:
what workers received. Each row also names the values that it must leave in `records`, read the same way.
"by" names what the row is about: what refused it, or "control" for a run without that rule.

`--record FILE` also writes the rows as JSON for tests/adapter_matrix.py, without a password, an address or a value."""

import argparse
import hashlib
import json
import platform
import re
import signal
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import patch

import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[2] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
from jitaa import authorization
import workers
from _jitaa_rust import Workers
from jitaa._rust_authority import RustAuthority
from jitaa import Capability, MetadataTool, binding
from examples.postgres import store
from examples.postgres.fixture import POSTGRES, docker, fixture
from examples.postgres.provider import Unavailable
from examples.postgres.store import Writes, install

DEFINITION = Capability("record-status", 1, ("status",))
CONFIGURATION = {"store": "postgres-17", "function": "public.commit_write",
                 "targets": {"alpha": "records", "beta": "records"}}
ROW_LOCK = "SELECT 1 FROM records WHERE resource = 'alpha' FOR UPDATE;"  # A write of alpha waits here for its row.
COLUMNS = ("admitted", "asked", "committed", "replies")


class Stage:
    """One host, two workers and the store. Opening the store first takes over from every earlier stage."""

    def __init__(self, lab, password):
        self.host = workers.Host(lambda alias: workers.DockerWorker(), bindings=Workers())
        try:
            self.a, self.b = self.host.start("worker-a"), self.host.start("worker-b")
            self.writes = Writes(lab.reader, password)
        except BaseException:
            self.host.close()
            raise
        self.auth = RustAuthority({("ann", worker, resource) for worker in ("worker-a", "worker-b")
                                   for resource in ("alpha", "beta")}, monotonic, capabilities=(DEFINITION,))
        self.tool = MetadataTool(self.auth, self.host.verify, None, field="status", adapter="record-status",
                                 configuration=json.loads(json.dumps(CONFIGURATION)), store=self.writes)
        self.auth.adapters = {binding(self.tool.adapter, self.tool.configuration): {DEFINITION.digest}}
        self.keys, self.received = 0, []

    def grant(self, resource="alpha", *, worker="worker-a", task=None, duration=300, action="metadata.write"):
        self.keys += 1
        return self.auth.approve(
            "ann", worker=worker, recipient=worker, action=action, resource=resource, duration=duration,
            request_key=f"key-{self.keys}", capability=DEFINITION.reference,
            adapter=binding(self.tool.adapter, self.tool.configuration), task=task or self.auth.task("ann"))

    def write(self, handle, resource="alpha", value="new", *, worker=None, **extra):
        """What the worker received, or else why it received nothing."""
        since = len(self.auth.events)
        try:
            reply = (worker or self.a).invoke(self.tool, dict(handle=handle, resource=resource, value=value, **extra),
                                              "write")
        except PermissionError:
            denied = (event["reason"] for event in reversed(self.auth.events[since:]) if event["decision"] == "deny")
            return next(denied, "no record")
        except Exception as error:  # Only the host sees the failure.
            return type(error).__name__
        self.received.append(reply)
        return reply

    @property
    def admitted(self):
        return sum(event["phase"] == "invoke" and event["reason"] == "approved" for event in self.auth.events)


class NoRecords(list):
    def append(self, event):
        raise OSError("The log is not available")


def unavailable(*_):
    raise OSError("Not available")


def denials(stage):
    """Each case with the reason it must give, and the call. None may reach PostgreSQL. The last one ends the host."""
    def without(target, name, broken):
        with patch.object(target, name, broken), patch("logging.Logger.error"):  # The refused record is expected.
            return stage.write(good)

    def changed():
        with patch.dict(stage.tool.configuration["targets"], alpha="elsewhere"):
            return stage.write(good)

    def retired():
        stage.auth.retire()
        return stage.write(good)

    good, theirs, reading = stage.grant(), stage.grant("beta", worker="worker-b"), stage.grant(action="metadata.read")
    yield "wrong resource", "outside_assignment", lambda: stage.write(good, "beta")
    yield "wrong action", "outside_assignment", lambda: stage.write(reading)
    yield "extra field", "malformed_request", lambda: stage.write(good, path="/etc")
    yield "worker B with task A's grant", "wrong_worker", lambda: stage.write(good, worker=stage.b)
    yield "worker A with task B's grant", "wrong_worker", lambda: stage.write(theirs, "beta")
    yield "changed route", "adapter_unapproved", changed
    yield "verifier unavailable", "verifier_unavailable", lambda: without(stage.tool, "verify", unavailable)
    yield "clock unavailable", "clock_unavailable", lambda: without(stage.auth, "clock", unavailable)
    yield "log unavailable", "no record", lambda: without(stage.auth, "events", NoRecords())
    yield "retired host", "revoked", retired


class Proof:
    """The rows of the table. A row holds only if its counts, its values and its outcome are as they must be."""

    def __init__(self, count, values, reset):
        self.count, self.values, self.reset, self.rows, self.failed = count, values, reset, [], 0

    def row(self, by, name, outcome, act, *, admitted=0, asked=0, committed=0, replies=0, values=None, keep=False):
        """values: the resources that the row must leave changed. The others must hold their old status."""
        if not keep:
            self.reset()
        before = self.count()
        try:
            got = act()
        except Exception as error:
            got = type(error).__name__
        counts = tuple(now - then for now, then in zip(self.count(), before))
        after = self.values()
        left = {resource: (values or {}).get(resource, "old") for resource in after}
        right = (counts, after, got) == ((admitted, asked, committed, replies), left, outcome)
        self.rows.append(dict(name=name, control=by == "control", counts=counts, ok=right))
        self.failed += not right
        print(f"{'pass' if right else 'FAIL'}  {by:<11}{name:<56}", *(f"{count:>10}" for count in counts), flush=True)
        if not right:
            print(f"      expected {outcome!r}, {(admitted, asked, committed, replies)}, {left}; got {got!r}, "
                  f"{counts}, {after}")


class Evidence:
    """What only PostgreSQL knows, read from PostgreSQL: its server log, its ledger and its rows."""

    def __init__(self, lab, password):
        self.lab, self.password, self.stages, self.writes, self.marks = lab, password, [], None, 0

    @contextmanager
    def stage(self):
        stage = Stage(self.lab, self.password)
        self.stages.append(stage)
        self.writes = stage.writes
        try:
            yield stage
        finally:
            stage.host.close()

    def log(self):
        return subprocess.run(["docker", "logs", self.lab.db], stdout=subprocess.PIPE, text=True,
                              stderr=subprocess.STDOUT, timeout=30).stdout

    def asked(self):
        """The writer's own marker call comes after every request before it in the log. Without a database, wait."""
        self.marks += 1
        mark = f"mark-{self.marks}"
        try:
            self.writes._call("revoke_write", mark)
        except Unavailable:
            sleep(1)
            return len(re.findall(r"execute [^:]*: SELECT public\.commit_write\(", self.log()))
        waited = monotonic() + 15
        while f"'{mark}'" not in (text := self.log()):
            if monotonic() > waited:
                raise RuntimeError("The server log does not show the marker")
            sleep(0.1)
        return len(re.findall(r"execute [^:]*: SELECT public\.commit_write\(", text))

    def count(self):
        return (sum(stage.admitted for stage in self.stages), self.asked(),
                int(self.lab.admin("SELECT count(*) FROM writes WHERE outcome = 'committed'")),
                sum(len(stage.received) for stage in self.stages))

    def values(self):
        return dict(line.split("|") for line in self.lab.admin("SELECT resource, status FROM records").split())

    def reset(self):
        self.lab.admin("UPDATE records SET status = 'old'")

    def private(self):
        ip = docker("inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", self.lab.db)
        return {self.password, ip, self.lab.db, self.lab.reader, "private-a", "private-b"}

    def leaks(self):
        """The private texts in the records of the engine and in what workers received, and any reply but one."""
        records = json.dumps([stage.auth.events for stage in self.stages])
        received = [reply for stage in self.stages for reply in stage.received]
        return sum(text in records + json.dumps(received) for text in self.private()) + sum(
            reply != {"committed": True} for reply in received)


@contextmanager
def held(lab, lock):
    """Whatever needs this lock waits inside PostgreSQL until the block ends."""
    blocker = subprocess.Popen(["docker", "exec", "-i", lab.db, "psql", "-XqAt", "-d", "postgres"],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    with blocker:
        try:
            blocker.stdin.write(f"BEGIN; {lock}\n\\echo held\n")
            blocker.stdin.flush()
            while blocker.stdout.readline().strip() != "held":
                if blocker.poll() is not None:
                    raise RuntimeError("The blocking session ended early")
            yield
        finally:
            blocker.stdin.close()  # Ends the session, which rolls back and frees the write.


def end_while_held(lab, stage, handle, task, shipped):
    """End task A while its write waits for the row. Return what the worker got, and the row when the owner was told."""
    waiting = "SELECT count(*) FROM pg_stat_activity WHERE usename = 'writer' AND wait_event_type = 'Lock'"
    lab.admin("ALTER ROLE writer SET transaction_timeout = '30s'")  # Outlasts the row, so only the ledger stops it.
    try:
        with patch("jitaa.authorization.COMMIT_WAIT", 5), ThreadPoolExecutor(1) as pool, held(lab, ROW_LOCK):
            running = pool.submit(stage.write, handle)
            deadline = monotonic() + 15
            while lab.admin(waiting) != "1":
                if monotonic() > deadline:
                    raise RuntimeError("The write was never held")
                sleep(0.1)
            stage.auth.end_task("ann", task)
            told = lab.admin("SELECT status FROM records WHERE resource = 'alpha'")
        return running.result(30), told
    finally:
        lab.admin(f"ALTER ROLE writer SET transaction_timeout = '{shipped}'")


def end_while_staged(stage, handle, task):
    """End the task once its value is staged. Only the engine's check before the commit can stop this write."""
    prepare = stage.writes.prepare

    def staged(*value):
        ready = prepare(*value)
        stage.auth.end_task("ann", task)
        return ready

    with patch.object(stage.writes, "prepare", staged):
        return stage.write(handle)


def losing(landed, after=lambda: None):
    """The client loses the reply of `commit_write`. PostgreSQL has run it, or has not, as `landed` says."""
    run = store.docker

    def lost(*args, **options):
        if "commit_write" not in (options.get("stdin") or ""):
            return run(*args, **options)
        if landed:
            run(*args, **options)
            after()
        raise subprocess.TimeoutExpired("psql", 5)

    return patch.object(store, "docker", lost)


@contextmanager
def paused(lab):
    docker("pause", lab.db)
    try:
        yield
    finally:
        docker("unpause", lab.db)


def prove(proof, evidence, shipped):
    """Every row of #267 for this write. The first stage ends with a retired host."""
    lab, row = evidence.lab, proof.row
    committed = {"committed": True}

    def reach(container, ip):
        try:
            docker("exec", container, "nc", "-v", "-z", "-w", "2", ip, "5432")
        except subprocess.CalledProcessError as error:
            return "no route" if "unreachable" in error.stderr else "failed"
        return "connected"

    def touch():
        refused = 0
        for statement in ("UPDATE records SET status = 'x'", "SELECT * FROM records", "SELECT * FROM writes",
                          "DELETE FROM writes", "UPDATE host SET number = 0",
                          "INSERT INTO writes VALUES ('x', 'committed')"):
            try:
                docker("exec", "-i", "-e", "PGUSER=writer", "-e", "PGPASSWORD", "-e", "PGCONNECT_TIMEOUT=3", lab.reader,
                       "psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-d", "postgres", stdin=statement,
                       env={"PGPASSWORD": evidence.password})
            except subprocess.CalledProcessError as error:
                refused += "permission denied" in error.stderr
        return refused

    def fresh(context):
        """A new grant of A writes inside `context`."""
        with context:
            return stage.write(stage.grant())

    print(f"      {'by':<11}{'':<56}", *(f"{name:>10}" for name in COLUMNS))
    with evidence.stage() as stage:
        row("provider", "one approved write of one resource", committed, lambda: stage.write(stage.grant()),
            admitted=1, asked=1, committed=1, replies=1, values={"alpha": "new"})
        for name, reason, act in denials(stage):
            row("engine", f"denied: {name}", reason, act)

    with evidence.stage() as stage:
        one, two, three = (stage.auth.task("ann") for _ in range(3))
        a, b = stage.grant(task=one), stage.grant("beta", worker="worker-b", task=two)
        row("engine", "a task ends while its write is staged", "cancelled",
            lambda: end_while_staged(stage, stage.grant(task=three), three), admitted=1)
        row("engine", "task A ends while its write is held at the row", ("revoked", "old"),
            lambda: end_while_held(lab, stage, a, one, shipped), admitted=1, asked=1)
        row("engine", "task A tries again", "cancelled", lambda: stage.write(a))

        def expired():
            handle = stage.grant(duration=1)
            sleep(1.1)
            return stage.write(handle)

        row("engine", "an expired grant", "expired", expired)
        row("provider", "task B writes", committed, lambda: stage.write(b, "beta", worker=stage.b),
            admitted=1, asked=1, committed=1, replies=1, values={"beta": "new"})
        row("control", "the same write of A without the engine", None,
            lambda: stage.writes.commit(stage.writes.prepare("alpha", "new", "control-1")),
            asked=1, committed=1, values={"alpha": "new"})

        ip = docker("inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", lab.db)
        row("docker", "a worker connects to the database", "no route", lambda: reach(stage.a.instance_id, ip))
        row("control", "the same attempt from a container on the database network", "connected",
            lambda: reach(lab.reader, ip))
        row("provider", "the writer credential cannot touch the tables or the ledger", 6, touch)
        inside = [docker("inspect", worker.instance_id) + docker("exec", worker.instance_id, "cat", "/proc/1/environ",
                                                                 "/proc/1/cmdline") for worker in (stage.a, stage.b)]
        row("docker", "no password or address in a worker's container", (2, 0),
            lambda: (sum("PATH=" in text and "cat\0" in text for text in inside),
                     sum(text in "".join(inside) for text in (evidence.password, ip, lab.db))))

    with evidence.stage() as stage:
        stage.auth.recovery = {"alpha": "review"}  # A failed write is kept for review. The next one is refused.
        row("provider", "the reply is lost after the commit", committed, lambda: fresh(losing(True)),
            admitted=1, asked=1, committed=1, replies=1, values={"alpha": "new"})
        row("provider", "the connection fails before the request", "Unavailable", lambda: fresh(losing(False)),
            admitted=1)
        row("provider", "the database is paused before the write", "Unavailable", lambda: fresh(paused(lab)),
            admitted=1)
        unknown = stage.grant()
        row("provider", "the outcome stays unknown while the database cannot answer", "Unavailable",
            lambda: unknown_outcome(lab, stage, unknown), admitted=1, asked=1, committed=1, values={"alpha": "new"})
        row("engine", "the next write after an unknown outcome", "review_required", lambda: stage.write(unknown),
            values={"alpha": "new"}, keep=True)
        row("engine", "no private text in records or replies", 0, evidence.leaks)


def unknown_outcome(lab, stage, handle):
    """The commit lands, its reply is lost, and the database stops answering before the ledger can be asked."""
    try:
        with losing(True, after=lambda: docker("pause", lab.db)):
            return stage.write(handle)
    finally:
        docker("unpause", lab.db)


def main():
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("--record", type=Path, help="also write the rows to this file, for tests/adapter_matrix.py")
    record = parser.parse_args().record
    if not re.fullmatch("[0-9a-f]{40}", authorization.BUILD):
        raise SystemExit("This build names no commit, so its result would prove nothing. Build from `git archive`.")
    for ending in (signal.SIGTERM, signal.SIGHUP):  # Remove the containers first, as after Ctrl-C.
        signal.signal(ending, lambda *_: sys.exit("Stopped."))
    if record:
        record.write_text("")  # A run that stops early leaves no older result there.
    with fixture() as lab:
        password = install(lab)
        shipped = lab.admin("SELECT split_part(c, '=', 2) FROM pg_roles, unnest(rolconfig) AS c "
                            "WHERE rolname = 'writer' AND c LIKE 'transaction_timeout=%'")
        lab.admin("ALTER ROLE writer SET log_statement = 'all'")
        version = lab.admin("SHOW server_version")
        evidence = Evidence(lab, password)
        proof = Proof(evidence.count, evidence.values, evidence.reset)
        prove(proof, evidence, shipped)
    result = dict(engine=authorization.BUILD, postgres=version, image=POSTGRES, python=platform.python_version(),
                  date=datetime.now(timezone.utc).isoformat(timespec="seconds"), rows=len(proof.rows),
                  failed=proof.failed)
    print(json.dumps(result))
    if record:
        here = Path(__file__)
        record.write_text(json.dumps(dict(
            adapter="postgres", engine=result["engine"], provider=f"PostgreSQL {version}, `{POSTGRES}`",
            python=result["python"], date=result["date"], rows=proof.rows,
            files={file.name: hashlib.sha256(file.read_bytes()).hexdigest()
                   for file in (here.with_name("store.py"), here.with_name("fixture.py"), here)})))
    sys.exit(bool(proof.failed))


if __name__ == "__main__":
    main()
