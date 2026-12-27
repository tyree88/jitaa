r"""The run against Notion (#264). One person makes it by hand, in their own terminal, with a test workspace.

Nobody has made this run yet, so it is no evidence yet. CI runs only its first part, against a port that never answers.

Prepare Notion once:
1. Make a new free workspace that holds nothing else, and stay in it. In it add a full-page database. Give it a Status
   property (type Status, with its three default options) and one Text property. Add no formula, rollup, button or
   automation.
2. Add two pages, "target" and "other". Give each a status and some text.
3. In the Developer portal add a connection with the authentication method "API token". It belongs to the workspace that
   is open when you make it, so open the test workspace first. Allow it to read content and to update content, nothing
   else.
4. In the database: ••• > Connections > Add connection. Both pages are shared, so only the grant protects the other.
5. Open each page and copy its link.

Build one commit in a new directory, as "Make it again" in docs/adapter-matrix.md says. In that directory, with your two
links in the quotes, because zsh refuses a link with a ? without them:

    PYTHONPATH=tests .venv/bin/python -B -m examples.notion.prove --page "TARGET_LINK" --other "OTHER_LINK" \
        --record notion.json

It asks for the token without showing it, reads, names the workspace, the two pages and the status of the target page,
and waits for "yes" before its first update. It updates only the status of the target page: five times, and once with an
option that does not exist. The last update sets the status that the page started with. If the run stops before that, it
says which status to set back by hand. A failed row says what was expected and what happened.

`--record` empties the file that it names, and a finished run writes its rows there for tests/adapter_matrix.py: names,
counts and pass or fail, never the token, the workspace or a page. Without it the run does not fill the matrix. It adds
one row, an expired grant, which sends nothing.

Afterwards delete the connection in the Developer portal, so that its token stops working."""

import argparse
import getpass
import hashlib
import json
import os
import platform
import re
import select
import signal
import ssl
import stat
import sys
import warnings
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import authorization
import workers
from _ephemeral_authorization import Workers
from _rust_authority import RustAuthority
from scenario import LocalWorker, run_worker

from examples.notion import store as adapter
from examples.notion.store import DEFINITION, approve_update, ask, connect, page_tool, refusal

API, VERSION = "https://api.notion.com", "2026-12-01"
PAGE, OTHER = "target-page", "other-page"  # Aliases. A page ID would enter the records.
COMMITTED = "committed"
Counts = namedtuple("Counts", "admitted sent landed replies")


# What a worker process holds.

def holdings(own):
    """This process's environment, arguments and whatever its inherited descriptors give."""
    found = [json.dumps(dict(os.environ)), json.dumps([sys.argv, sys.orig_argv])]
    for number in map(int, os.listdir("/dev/fd")):
        try:
            if number in own:
                continue
            if stat.S_ISREG(os.fstat(number).st_mode):
                held = os.pread(number, 1 << 20, 0)
            else:
                held = os.read(number, 1 << 16) if select.select([number], [], [], 0)[0] else b""
        except (OSError, ValueError):
            continue  # The listing's own descriptor is closed, and some can only be written.
        found.append(held.decode(errors="replace"))
    return found


def reporting_worker(control, channel):
    """A worker that first tells the host what it holds, then works as any other."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Else Ctrl-C reaches the host as a broken pipe, and the run goes on.
    control.send_bytes(json.dumps(holdings({control.fileno(), channel.fileno()})).encode())
    run_worker(control, channel)


# One host, two workers and one page.

class Stage:
    def __init__(self, configuration, token):
        self.host = workers.Host(lambda alias: LocalWorker(target=reporting_worker), bindings=Workers())
        try:
            self.a, self.b = self.host.start("worker-a"), self.host.start("worker-b")
            self.held = [json.loads(worker.control.recv_bytes()) for worker in (self.a, self.b)]
        except BaseException:
            self.host.close()
            raise
        self.auth = RustAuthority({(owner, worker, resource) for owner in ("ann", "bob")
                                   for worker in ("worker-a", "worker-b") for resource in (PAGE, OTHER)},
                                  monotonic, capabilities=(DEFINITION,))
        self.tool = page_tool(self.auth, self.host.verify, configuration, token)
        self.route = authorization.binding(self.tool.adapter, self.tool.configuration)
        self.auth.adapters = {self.route: {DEFINITION.digest}}
        self.keys = self.replies = 0

    def grant(self, effect, *, owner="ann", worker="worker-a", task=None, duration=300):
        self.keys += 1
        return approve_update(self.auth, owner, self.tool, worker, effect=effect, duration=duration,
                              request_key=f"key-{self.keys}", task=task)

    def grant_by_hand(self, **fields):
        """A grant that the helper would not give."""
        self.keys += 1
        return self.auth.approve("ann", **{**dict(
            worker="worker-a", recipient="worker-a", action="metadata.write", resource=PAGE, duration=300,
            request_key=f"key-{self.keys}", capability=DEFINITION.reference, adapter=self.route), **fields})

    def write(self, handle, *, worker=None, value="value-2", resource=PAGE, **extra):
        """What the worker received, or else why it received nothing."""
        since = len(self.auth.events)
        try:
            (worker or self.a).invoke(self.tool, dict(handle=handle, resource=resource, value=value, **extra), "write")
        except PermissionError:
            return next((event["reason"] for event in reversed(self.auth.events[since:])), "no record")
        except Exception as error:  # The worker got a denial. Only the host sees the failure.
            return f"{type(error).__name__}: {error}"
        self.replies += 1
        return COMMITTED

    @property
    def admitted(self):
        return sum(event["phase"] == "invoke" and event["reason"] == "approved" for event in self.auth.events)


class NoRecords(list):
    def append(self, event):
        raise OSError("The log is not available")


def unavailable(*_):
    raise OSError("Not available")


def denials(stage):
    """Each case with the reason it must give, how many calls the engine admits, and the call. None may reach Notion.

    The last one ends the host."""
    def without(target, name, broken):
        with patch.object(target, name, broken), patch("logging.Logger.error"):  # The refused record is expected.
            return stage.write(good)

    def ended():
        task = stage.auth.task("ann")
        handle = stage.grant("ended", task=task)
        stage.auth.end_task("ann", task)
        return stage.write(handle)

    def changed():
        with patch.dict(stage.tool.store.configuration, page=str(uuid4())):  # What the store would use.
            return stage.write(good)

    def retired():
        stage.auth.retire()
        return stage.write(good)

    good = stage.grant("denied")
    yield "wrong page", "outside_assignment", 0, lambda: stage.write(good, resource=OTHER)
    yield "extra field", "malformed_request", 0, lambda: stage.write(good, property="title")
    yield "read grant", "outside_assignment", 0, lambda: stage.write(stage.grant_by_hand(action="metadata.read"))
    yield "other worker", "wrong_worker", 0, lambda: stage.write(good, worker=stage.b)
    yield "ended task", "cancelled", 0, ended
    yield "changed configuration", "adapter_unapproved", 0, changed
    yield "verifier unavailable", "verifier_unavailable", 0, lambda: without(stage.tool, "verify", unavailable)
    yield "clock unavailable", "clock_unavailable", 0, lambda: without(stage.auth, "clock", unavailable)
    yield "log unavailable", "no record", 0, lambda: without(stage.auth, "events", NoRecords())
    yield ("unmapped word", "ValueError: This adapter does not map the value", 1,
           lambda: stage.write(good, value="value-9"))
    yield ("grant for the other page", "ValueError: This adapter serves another page", 1,
           lambda: stage.write(stage.grant_by_hand(resource=OTHER, effect="other"), resource=OTHER))
    yield "retired host", "revoked", 0, retired


def end_with_update_staged(stage, handle, task):
    """End the task after its update was built and before the second check. Returns what its worker received."""
    prepare, staged, resume = stage.tool.store.prepare, Event(), Event()

    def waits(*asked):
        built = prepare(*asked)
        staged.set()
        resume.wait(10)
        return built

    with patch.object(stage.tool.store, "prepare", waits), ThreadPoolExecutor(1) as pool:
        running = pool.submit(stage.write, handle)
        try:
            if staged.wait(5):
                stage.auth.end_task("ann", task)
        finally:
            resume.set()
        return running.result(15)


def repeats(stage, first, effect, value):
    """Five more attempts at an effect whose outcome is unknown."""
    yield stage.write(first, value=value)
    for more in (dict(), dict(task=stage.auth.task("ann")), dict(worker="worker-b"), dict(owner="bob")):
        worker = stage.b if "worker" in more else stage.a
        yield stage.write(stage.grant(effect, **more), worker=worker, value=value)


# The run against Notion.

class Stop(SystemExit):
    """Why the run cannot start or go on, in plain words."""


HINTS = {401: "The token is wrong or was replaced. Copy it again from the Configuration tab of the connection.",
         403: "Allow the connection to read content and to update content.",
         404: "Check the link, and share the test database with the connection: ••• > Connections.",
         429: "Notion limits this connection. Wait a minute and start again."}


class Relay(ThreadingHTTPServer):
    """The store sends to this port. It counts each connection and passes each update on to Notion over TLS, with the
    store's own token. It can lose the answer after Notion gave it. A clear answer says whether the update landed."""

    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Forward)
        self.sent = self.landed = self.clear = 0
        self.loses, self.said, self.trouble = False, [], []
        Thread(target=self.serve_forever, daemon=True).start()

    def process_request(self, *connection):
        self.sent += 1
        super().process_request(*connection)

    def handle_error(self, *_):
        self.trouble.append(f"The relay met {type(sys.exc_info()[1]).__name__}: {sys.exc_info()[1]}")


class Forward(BaseHTTPRequestHandler):
    def do_PATCH(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        token = self.headers["Authorization"].removeprefix("Bearer ")
        status, answer = ask(connect(API), token, self.headers["Notion-Version"], "PATCH", self.path, body)
        self.server.clear += status == 200 or refusal(status, answer) is not None
        if status == 200:
            self.server.landed += 1
            if self.server.loses:
                return
        else:
            self.server.said.append(answer.decode(errors="replace"))
        self.send_response(status)
        self.end_headers()
        self.wfile.write(answer)

    def log_message(self, *_):
        """The path names the page."""


def ask_token():
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)  # Never read a token that the terminal would show.
        try:
            token = getpass.getpass("Notion token (not shown): ").strip()
        except (getpass.GetPassWarning, EOFError):
            token = ""
    if not token:
        raise Stop("Notion API required: run this in your own terminal and give the token of a test connection.")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", token):
        raise Stop("That is not a Notion token. Nothing was sent.")
    return token


def page_id(link):
    """The page that a copied link names. A page opened over its database is in the `p` part."""
    at = urlsplit(link)
    found = re.search(r"[0-9a-f]{32}$", (parse_qs(at.query).get("p") or [at.path])[0].replace("-", "").lower())
    if not found:
        raise argparse.ArgumentTypeError("open the page in Notion and copy its link")
    return str(UUID(found[0]))


def reader(token):
    def read(path):
        try:
            status, body = ask(connect(API), token, VERSION, "GET", path)
        except ssl.SSLCertVerificationError:
            raise Stop("Python cannot check Notion's certificate. On a Mac with Python from python.org, run its "
                       "\"Install Certificates.command\" once.") from None
        except OSError as error:
            raise Stop(f"No answer from Notion: {type(error).__name__}: {error}") from None
        if status != 200:
            raise Stop(f"Notion answered {status} to a read. {HINTS.get(status, 'Try again later.')}")
        return json.loads(body)
    return read


def look(page, prop):
    """The status option of a page, and everything else on it that an update of the status must leave alone."""
    edits = ("last_edited_time", "last_edited_by")
    rest = {key: value for key, value in page.items() if key not in (*edits, "properties", "request_id")}
    for item in page["properties"].values():
        if item["id"] == prop:
            status = (item["status"] or {}).get("id")
        elif item["type"] not in edits:
            rest[f"property {item['id']}"] = item
    return status, rest


def survey(read, target, other, name):
    """Only reads. Returns the adapter's property and options, and what the person must confirm."""
    me = read("/v1/users/me")["bot"]
    if me.get("owner", {}).get("type") != "workspace":
        raise Stop("This token acts as a person. Use the API token of an internal connection.")
    if target == other:
        raise Stop("Give the links of two different pages.")
    pages = [read(f"/v1/pages/{page}") for page in (target, other)]
    if any(page.get("in_trash") or page.get("is_archived") for page in pages):
        raise Stop("One of the pages is in the trash.")
    source, second = (page["parent"].get("data_source_id") for page in pages)
    if not source or source != second:
        raise Stop("Both pages must be rows of the same test database.")
    prop = pages[0]["properties"].get(name)
    if not prop or prop["type"] != "status":
        raise Stop(f"The database has no property {name!r} of the type Status. Use --property for another name.")
    first, _ = look(pages[0], prop["id"])
    found = read(f"/v1/data_sources/{source}")["properties"][name]["status"]["options"]
    options = {option["id"]: option["name"] for option in found}
    if first not in options or len(options) < 3:
        raise Stop("Give the target page a status, and the property at least three options.")
    status = options.pop(first)
    title = ["".join(part["plain_text"] for item in page["properties"].values() if item["type"] == "title"
                     for part in item["title"]) or "untitled" for page in pages]
    return prop["id"], [first, *list(options)[:2]], (me.get("workspace_name"), *title, status)


@contextmanager
def restoring(read, relay, page, prop, first, name):
    """Whatever ends the run, say which status the target page had, and only then whether it shows it."""
    signal.signal(signal.SIGTERM, lambda *_: sys.exit("Stopped."))
    try:
        yield
    finally:
        print(f"\nThe target page had the status {name!r} at the start. If it shows another one, set it back by hand.",
              flush=True)
        relay.shutdown()  # It passes on nothing that it has not accepted yet.
        if relay.sent > relay.clear:
            print("An update has no clear answer, so it may still land. Wait two minutes before you look at the page.")
        else:
            try:
                now, _ = look(read(f"/v1/pages/{page}"), prop)
                print("The last read showed", "that status." if now == first else "another status.")
            except (Exception, SystemExit) as error:
                print(f"The last read failed. {error}")


class Proof:
    """The rows of the table. A row holds only if its counts, its outcome and both pages are as they must be."""

    def __init__(self, read, relay, pages, prop, record=None):
        self.read, self.relay, self.pages, self.prop, self.record = read, relay, pages, prop, record
        self.failed, self.stages, self.rows = 0, [], []
        self.seen = self.state()

    def state(self):
        return [look(self.read(f"/v1/pages/{page}"), self.prop) for page in self.pages]

    @contextmanager
    def stage(self, configuration, token):
        stage = Stage(configuration, token)
        self.stages.append(stage)
        try:
            yield stage
        finally:
            stage.host.close()

    def counts(self):
        return Counts(sum(stage.admitted for stage in self.stages), self.relay.sent, self.relay.landed,
                      sum(stage.replies for stage in self.stages))

    def moved(self, to):
        """What is wrong with the pages, if only the target's status may have moved, and only to this option."""
        wanted = [(to or self.seen[0][0], self.seen[0][1]), self.seen[1]]
        for _ in range(5):  # Notion does not say that a read shows the last write at once.
            now = self.state()
            if now == wanted:
                self.seen = now
                return ""
            sleep(1)
        changed = [key.split()[0] for page, before in zip(now, wanted) for key in {**page[1], **before[1]}
                   if page[1].get(key) != before[1].get(key)]
        self.seen = now
        return f"The pages are not as expected. Status: {now[0][0] == wanted[0][0]}, {now[1][0] == wanted[1][0]}." \
               f" Also changed: {', '.join(changed) or 'nothing'}"

    def row(self, name, want, outcome, act, to=None):
        """to: the option that the target page must show after this row."""
        before, self.relay.trouble = self.counts(), []
        try:
            got = act()
        except Exception as error:
            got = f"{type(error).__name__}: {error}"
        counts = Counts(*(now - then for now, then in zip(self.counts(), before)))
        wrong = [f"expected {want}"] * (counts != want) + [f"got {got!r}"] * (got != outcome)
        try:
            wrong += filter(None, [self.moved(to)] if counts.sent or want.sent else [])
        except Stop as stop:
            wrong.append(str(stop))
        self.failed += bool(wrong)
        self.rows.append(dict(name=name, control=name.startswith("control:"), counts=counts, ok=not wrong))
        print(f"{'FAIL' if wrong else 'pass'}  {name:<46}", *(f"{count:>8}" for count in counts))
        if wrong:
            wrong += self.relay.trouble + [hint for status, hint in HINTS.items() if f"answered {status} " in str(got)]
            print("      " + "; ".join(wrong))

    def leaks(self, private):
        """How many private texts the records of all hosts hold."""
        records = json.dumps([stage.auth.events for stage in self.stages])
        said = [json.loads(text).get("message") for text in self.relay.said if text.startswith("{")]
        return sum(bool(re.search(rf"(?<![\w-]){re.escape(text)}(?![\w-])", records))
                   for text in [*private, *self.relay.said, *said] if text)


def prove(proof, configuration, token):
    """Every row of #264 that needs Notion. The update whose answer is lost comes last, in a host of its own."""
    none, one = Counts(0, 0, 0, 0), Counts(1, 1, 1, 1)
    option, row = configuration["options"], proof.row
    print(f"      {'':<46}", *(f"{name:>8}" for name in Counts._fields))
    with proof.stage(configuration, token) as stage:
        row("one page, one property", one, COMMITTED, lambda: stage.write(stage.grant("first")), option["value-2"])
        for name, reason, admitted, act in denials(stage):
            row(f"denied: {name}", none._replace(admitted=admitted), reason, act)
        row("both pages are unchanged by the denials", none, "", lambda: proof.moved(None))
    with proof.stage(configuration, token) as stage:
        one_task, two_task = stage.auth.task("ann"), stage.auth.task("ann")
        a = stage.grant("task-a", task=one_task)
        b = stage.grant("task-b", worker="worker-b", task=two_task)
        row("task A ends with its update staged", none._replace(admitted=1), "cancelled",
            lambda: end_with_update_staged(stage, a, one_task))
        row("task A tries again", none, "cancelled", lambda: stage.write(a))
        if proof.record:
            def expired():
                handle = stage.grant("expired", duration=1)
                sleep(1.1)
                return stage.write(handle)

            row("an expired grant", none, "expired", expired)
        row("task B continues", one, COMMITTED, lambda: stage.write(b, worker=stage.b, value="value-3"),
            option["value-3"])
        row("Notion refuses an option it does not have", Counts(1, 1, 0, 0),
            "RuntimeError: Notion answered 400 validation_error",
            lambda: stage.write(stage.grant("refused"), value="no-such-option"))
        row("the same effect then lands", one, COMMITTED, lambda: stage.write(stage.grant("refused")),
            option["value-2"])
        store = stage.tool.store
        row("control: A's update without the engine lands", Counts(0, 1, 1, 0), None,
            lambda: store.commit(store.prepare(PAGE, "value-3", "control")), option["value-3"])
    with proof.stage(configuration, token) as stage:
        first = stage.grant("lost")

        def lose():
            proof.relay.loses = True
            try:
                return stage.write(first, value="value-1").partition(":")[0]
            finally:
                proof.relay.loses = False

        row("Notion answers 200 and the answer is lost", Counts(1, 1, 1, 0), "RemoteDisconnected", lose,
            option["value-1"])
        row("five more attempts at the lost update", none, ["outcome_unknown"] * 5,
            lambda: list(repeats(stage, first, "lost", "value-1")))
    held = json.dumps([stage.held for stage in proof.stages])
    row("no token in any worker process", none, False, lambda: token in held)
    ids = [name for page in proof.pages for name in (page, page.replace("-", ""))]
    row("no private text in the records", none, 0, lambda: proof.leaks([token, *ids, *option, *option.values()]))


def main():
    parser = argparse.ArgumentParser(prog="examples.notion.prove", description=__doc__.partition("\n")[0])
    parser.add_argument("--page", type=page_id, required=True, help="link of the page whose status is written")
    parser.add_argument("--other", type=page_id, required=True, help="link of the page that must not change")
    parser.add_argument("--property", default="Status", help="name of the status property (default: Status)")
    parser.add_argument("--record", type=Path, help="also write the rows to this file, for tests/adapter_matrix.py")
    asked = parser.parse_args()
    if not asked.record:
        print("Without --record FILE this run will not fill the adapter matrix.", flush=True)
    if not re.fullmatch("[0-9a-f]{40}", authorization.BUILD):
        raise Stop("This build names no commit, so its result would prove nothing. Build from `git archive`.")
    if asked.record:
        asked.record.write_text("")  # A run that stops early leaves no older result there.
    token = ask_token()  # Before any worker starts, because a local worker could read the same terminal.
    read = reader(token)
    prop, options, (workspace, target, other, status) = survey(read, asked.page, asked.other, asked.property)
    print(f"\nWorkspace: {workspace}\nWill change: {asked.property!r} of the page {target!r}, now {status!r}\n"
          f"Must not change: the page {other!r}\nLeave these lines out when you share the result.")
    if input("Is this the test workspace? Type yes: ").strip() != "yes":
        raise Stop("Stopped. Nothing was written.")
    relay = Relay()
    options = {"value-1": options[0], "value-2": options[1], "value-3": options[2], "no-such-option": str(uuid4())}
    configuration = dict(api=f"http://127.0.0.1:{relay.server_port}", version=VERSION, resource=PAGE, page=asked.page,
                         property=prop, options=options)
    proof = Proof(read, relay, (asked.page, asked.other), prop, asked.record)
    print()
    with restoring(read, relay, asked.page, prop, options["value-1"], status):
        prove(proof, configuration, token)
    date = datetime.now(timezone.utc).isoformat(timespec="seconds")
    print(json.dumps(dict(build=authorization.BUILD, python=platform.python_version(), notion_version=VERSION,
                          adapter=proof.stages[0].route, date=date, failed=proof.failed)))
    if asked.record:
        files = [Path(adapter.__file__), Path(__file__)]
        asked.record.write_text(json.dumps(dict(
            adapter="notion", engine=authorization.BUILD, provider=f"Notion API {VERSION}",
            python=platform.python_version(), date=date, rows=proof.rows,
            files={file.name: hashlib.sha256(file.read_bytes()).hexdigest() for file in files})))
    sys.exit(bool(proof.failed))


if __name__ == "__main__":
    main()
