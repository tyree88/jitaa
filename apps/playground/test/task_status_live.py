"""The run against a real Kubernetes API server (#265). One person makes it by hand.

It needs Docker, and the compiled engine built from one commit. From the root of that build:

    PYTHONPATH=src:.:apps/playground/runtime python3 -B apps/playground/test/task_status_live.py

It starts one k3s server in one container, reads, prints one table, removes the container and fails if a row failed.
The server runs no kubelet, so the Deployments have no pods that could get ready. Its address is on this machine only.
Its keys, tokens and data are in memory, and end with the container. That container ends with this process, whatever
stops it. Only a forced kill leaves the stopped containers of the two workers behind. They hold no credential.

A row shows four counts: the reads that the engine admitted, the requests in the audit log of the API server and how
many of those it answered with 200, and the replies that workers received. "by" names what the row is about: what
refused it, or "control" for a run without that rule.

`--record FILE` also writes the rows as JSON for tests/adapter_matrix.py, without a token, an address or an object."""

import argparse
import base64
import hashlib
import http.client
import json
import platform
import re
import secrets
import signal
import ssl
import subprocess
import sys
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
from unittest.mock import patch

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.append(_src)
import authorization
import task_status
import workers
from _ephemeral_authorization import Workers
from _rust_authority import RustAuthority
from task_status import DEFINITION, TaskStatus, approve_status, status_tool

IMAGE = "rancher/k3s@sha256:df13d70f3ae9f8b4fc60516ef6c78d6f7da7367e41016611ed9a7f2e9b804f9a"  # v1.37.4-k3s1
SPACE = "/apis/apps/v1/namespaces/ea-265/deployments"
NAMES = {"alpha": "ea-alpha", "beta": "ea-beta"}
ALPHA, BETA = ({"status": {"count": 0, "desired": desired}} for desired in (2, 3))
Counts = namedtuple("Counts", "admitted asked served replies")


# One host, two workers and one adapter. The binding suite runs this part too, with a port that never answers.

class Stage:
    def __init__(self, provider, launch):
        self.provider = provider
        self.host = workers.Host(lambda alias: launch(), bindings=Workers())
        try:
            self.a, self.b = self.host.start("worker-a"), self.host.start("worker-b")
        except BaseException:
            self.host.close()
            raise
        self.auth = RustAuthority({("ann", worker, resource) for worker in ("worker-a", "worker-b")
                                   for resource in ("alpha", "beta", "gamma")}, monotonic, capabilities=(DEFINITION,))
        self.tool = status_tool(self.auth, self.host.verify, provider)
        self.route = authorization.binding(self.tool.adapter, self.tool.configuration)
        self.auth.adapters = {self.route: {DEFINITION.digest}}
        self.keys, self.received = 0, []

    def grant(self, resource="alpha", *, worker="worker-a", task=None, duration=300):
        self.keys += 1
        return approve_status(self.auth, "ann", self.tool, worker, resource, duration=duration,
                              request_key=f"key-{self.keys}", task=task or self.auth.task("ann"))

    def grant_by_hand(self, **fields):
        """A grant that the helper would not give."""
        self.keys += 1
        return self.auth.approve("ann", **{**dict(
            worker="worker-a", recipient="worker-a", action="metadata.read", resource="alpha", duration=300,
            request_key=f"key-{self.keys}", capability=DEFINITION.reference, adapter=self.route), **fields})

    def read(self, handle, resource="alpha", *, worker=None, action="metadata.read", **extra):
        """What the worker received, or else why it received nothing."""
        since = len(self.auth.events)
        try:
            reply = (worker or self.a).invoke(self.tool, dict(handle=handle, action=action, resource=resource, **extra))
        except PermissionError:
            return next((event["reason"] for event in reversed(self.auth.events[since:])), "no record")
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
    """Each case with the reason it must give, how many reads the engine admits, and the call. None may reach the API
    server. The last one ends the host."""
    def without(target, name, broken):
        with patch.object(target, name, broken), patch("logging.Logger.error"):  # The refused record is expected.
            return stage.read(good)

    def ended():
        task = stage.auth.task("ann")
        handle = stage.grant(task=task)
        stage.auth.end_task("ann", task)
        return stage.read(handle)

    def changed():
        with patch.dict(stage.provider.configuration["targets"]["alpha"], name="ea-beta"):
            return stage.read(good)

    def retired():
        stage.auth.retire()
        return stage.read(good)

    good, theirs = stage.grant(), stage.grant("beta", worker="worker-b")
    yield "wrong resource", "outside_assignment", 0, lambda: stage.read(good, "beta")
    yield "wrong action", "outside_assignment", 0, lambda: stage.read(good, action="metadata.write")
    yield "extra field with a path", "malformed_request", 0, lambda: stage.read(good, path="/api/v1/secrets")
    yield "worker B with task A's grant", "wrong_worker", 0, lambda: stage.read(good, worker=stage.b)
    yield "worker A with task B's grant", "wrong_worker", 0, lambda: stage.read(theirs, "beta")
    yield "ended task", "cancelled", 0, ended
    yield "changed route", "adapter_unapproved", 0, changed
    yield "verifier unavailable", "verifier_unavailable", 0, lambda: without(stage.tool, "verify", unavailable)
    yield "clock unavailable", "clock_unavailable", 0, lambda: without(stage.auth, "clock", unavailable)
    yield "log unavailable", "no record", 0, lambda: without(stage.auth, "events", NoRecords())
    # Policy allows this alias and the engine cannot know that the adapter has no object for it.
    yield "alias without an object", "KeyError", 1, lambda: stage.read(stage.grant("gamma"), "gamma")
    yield "retired host", "revoked", 0, retired


# The run against Kubernetes.

SERVE = """printf %s "$0" > /tmp/audit.json
k3s server "$@" & server=$!
cat > /dev/null
kill $server
wait $server"""
AUDIT = {"apiVersion": "audit.k8s.io/v1", "kind": "Policy", "rules": [{"level": "Metadata"}]}
SYSTEM = re.compile(r"system:(admin|apiserver|kube-controller-manager|k3s-.*|node:.*|serviceaccount:kube-system:.*)")


def docker(*args, data=None, timeout=60):
    """Never with a token in an argument, because every process of this machine can read those."""
    return subprocess.run(["docker", *args], input=data, text=True, capture_output=True, timeout=timeout)


class Server:
    """One k3s API server. Its audit log is the standard output of its container, and nothing is written to a file.
    It ends when its standard input closes, so also when this process is killed."""

    def __init__(self):
        self.name, self.asked, self.marks = f"ea-265-{secrets.token_hex(4)}", {}, 0
        # No privilege, no capability, no volume, and a session of its own, so Ctrl-C reaches only this process.
        self.process = subprocess.Popen(
            ["docker", "run", "--rm", "-i", "--name", self.name, "--cap-drop=ALL", "--security-opt=no-new-privileges",
             "--read-only", "--memory=1500m", "--publish=127.0.0.1::6443", "--tmpfs=/tmp", "--tmpfs=/run",
             "--tmpfs=/etc/rancher", "--tmpfs=/var/log", "--tmpfs=/var/lib/cni", "--tmpfs=/var/lib/kubelet",
             "--tmpfs=/var/lib/rancher/k3s:exec", "--entrypoint=/bin/sh", IMAGE, "-c", SERVE, json.dumps(AUDIT),
             "--disable-agent", "--disable-scheduler", "--disable-cloud-controller", "--disable-kube-proxy",
             "--disable-network-policy", "--disable-helm-controller", "--flannel-backend=none",
             "--disable=coredns,servicelb,traefik,local-storage,metrics-server",
             "--kube-apiserver-arg=audit-policy-file=/tmp/audit.json", "--kube-apiserver-arg=audit-log-path=-"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
        self.log = Thread(target=self.follow, daemon=True)
        self.log.start()

    def follow(self):
        """Keep each request that did not come from Kubernetes itself. The stages of one request share its audit ID."""
        for line in self.process.stdout:
            event = json.loads(line)
            user = event["user"].get("username") or "anonymous"  # A 401 names no user.
            path = event["requestURI"].partition("?")[0]
            if not SYSTEM.fullmatch(user) or "/mark-" in path:
                self.asked[event["auditID"]] = (user.rpartition(":")[2], event["verb"], path,
                                                event.get("responseStatus", {}).get("code"))

    def requests(self):
        """Every request so far. The administrator sends one more, and only its record shows that the log is current."""
        if self.process.poll() is None:
            self.marks += 1
            mark = f"{SPACE}/mark-{self.marks}"
            self.kube("get", "--raw", mark, check=False)
            waited = monotonic() + 15
            while not any(path == mark for _, _, path, _ in list(self.asked.values())):
                if monotonic() > waited:
                    raise RuntimeError("The audit log does not show the marker")
                sleep(0.05)
        else:
            self.log.join(15)  # Without a server the log is complete when it ends.
        return [asked for asked in list(self.asked.values()) if "/mark-" not in asked[2]]

    def kube(self, *args, data=None, check=True):
        """As the administrator, inside the container. That credential never leaves it."""
        done = docker("exec", "-i", self.name, "kubectl", *args, data=data)
        if check and done.returncode:
            raise RuntimeError(f"kubectl {args[0]} failed")
        return done.stdout

    def start(self):
        waited = monotonic() + 120
        while self.kube("get", "--raw", "/readyz", check=False) != "ok":
            if self.process.poll() is not None or monotonic() > waited:
                raise SystemExit("Kubernetes API required: the k3s container did not start.")
            sleep(0.5)
        self.apply()
        self.port = int(docker("port", self.name, "6443").stdout.rpartition(":")[2])
        self.inside = docker(
            "inspect", "-f", "{{.NetworkSettings.Networks.bridge.IPAddress}}", self.name).stdout.strip()
        self.version = json.loads(self.kube("version", "-o", "json"))["serverVersion"]["gitVersion"]
        self.certificate, self.other_certificate = (
            docker("exec", self.name, "cat", f"/var/lib/rancher/k3s/server/tls/{name}-ca.crt").stdout
            for name in ("server", "client"))
        self.token, self.probe_token = (self.kube("create", "token", account, "-n", "ea-265", "--duration=1h").strip()
                                        for account in ("reader", "probe"))
        self.until_allowed("reader", "yes")

    def apply(self):
        self.kube("apply", "-f", "-", data=Path(__file__).with_name("task_status.yaml").read_text())
        self.kube("wait", "--for=jsonpath={.status.observedGeneration}=1", "deployment", "--all", "-n", "ea-265",
                  "--timeout=50s")

    def until_allowed(self, account, answer):
        """A role reaches the authorizer a moment after its binding was written."""
        for _ in range(50):
            if self.kube("auth", "can-i", "get", "deployments/ea-alpha", "--subresource=status", "-n", "ea-265",
                         f"--as=system:serviceaccount:ea-265:{account}", check=False).strip() == answer:
                return
            sleep(0.2)
        raise RuntimeError("The role did not reach the authorizer")

    def targets(self):
        found = json.loads(self.kube("get", "deployments", "-n", "ea-265", "-o", "json"))["items"]
        uids = {item["metadata"]["name"]: item["metadata"]["uid"] for item in found}
        return {alias: dict(kind="Deployment", namespace="ea-265", name=name, uid=uids[name])
                for alias, name in NAMES.items()}

    def provider(self, certificate=None):
        return TaskStatus(f"https://127.0.0.1:{self.port}", certificate or self.certificate, self.targets(), self.token)

    def ask(self, method, path, token=None):
        """A request without the adapter, from this machine. Returns its status."""
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        tls.load_verify_locations(cadata=self.certificate)
        link = http.client.HTTPSConnection("127.0.0.1", self.port, timeout=10, context=tls)
        try:
            link.request(method, path, headers={"Authorization": f"Bearer {token}"} if token else {})
            return link.getresponse().status
        finally:
            link.close()

    def probe(self):
        """A process with a network route and a service account of its own asks from another container."""
        access = json.dumps({
            "kind": "Config", "apiVersion": "v1", "current-context": "probe",
            "contexts": [{"name": "probe", "context": {"cluster": "probe", "user": "probe"}}],
            "users": [{"name": "probe", "user": {"token": self.probe_token}}],
            "clusters": [{"name": "probe", "cluster": {
                "server": f"https://{self.inside}:6443",
                "certificate-authority-data": base64.b64encode(self.certificate.encode()).decode()}}]})
        done = docker("run", "--rm", "-i", "--cap-drop=ALL", "--read-only", "--user=65534:65534",
                      "--entrypoint=kubectl", IMAGE, "--kubeconfig=/dev/stdin", "--request-timeout=10s", "get", "--raw",
                      f"{SPACE}/ea-alpha/status", data=access)
        if done.returncode:
            return "Forbidden" if "(Forbidden)" in done.stderr and not done.stdout else "failed"
        return json.loads(done.stdout)["metadata"]["name"]

    def close(self):
        """Returns how many containers of this name are left, or "unknown"."""
        self.process.stdin.close()
        try:
            self.process.wait(20)
        except subprocess.TimeoutExpired:
            pass
        docker("rm", "-f", "-v", self.name)  # Normally it is gone already.
        self.process.wait(20)
        left = docker("ps", "-aq", "--filter", f"name={self.name}")
        return "unknown" if left.returncode else len(left.stdout.split())


def end_while_held(stage, handle, task):
    """End the task after Kubernetes answered and before the release check. Returns what the worker received."""
    provider, answered, resume = stage.tool.provider, Event(), Event()

    def holds(*asked):
        answer = provider(*asked)
        answered.set()
        resume.wait(10)
        return answer

    with patch.object(stage.tool, "provider", holds), ThreadPoolExecutor(1) as pool:
        running = pool.submit(stage.read, handle)
        try:
            if answered.wait(10):
                stage.auth.end_task("ann", task)
        finally:
            resume.set()
        return running.result(15)


class Proof:
    """The rows of the table. A row holds only if its counts, its requests and its outcome are as they must be."""

    def __init__(self, server):
        self.server, self.stages, self.rows, self.failed = server, [], [], 0

    @contextmanager
    def stage(self, provider):
        stage = Stage(provider, workers.DockerWorker)
        self.stages.append(stage)
        try:
            yield stage
        finally:
            stage.host.close()

    def row(self, by, name, outcome, act, *, admitted=0, asked=(), replies=0):
        """asked: each request that the audit log must show, as (account, verb, path below the namespace, code)."""
        def state():
            return (sum(stage.admitted for stage in self.stages), self.server.requests(),
                    sum(len(stage.received) for stage in self.stages))
        before = state()
        try:
            got = act()
        except Exception as error:
            got = type(error).__name__
        now = state()
        found = [(user, verb, path.removeprefix(SPACE), code) for user, verb, path, code in now[1][len(before[1]):]]
        counts = Counts(now[0] - before[0], len(found), sum(code == 200 for *_, code in found), now[2] - before[2])
        right = (counts.admitted, sorted(found), counts.replies, got) == (admitted, sorted(asked), replies, outcome)
        self.rows.append(dict(name=name, control=by == "control", counts=counts, ok=right))
        self.failed += not right
        print(f"{'pass' if right else 'FAIL'}  {by:<11}{name:<48}", *(f"{count:>8}" for count in counts), flush=True)
        if not right:
            print(f"      expected {outcome!r}, {admitted} admitted, {list(asked)}, {replies} replies; "
                  f"got {got!r} and {found}")

    def private(self):
        server = self.server
        uids = re.findall(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}",
                          json.dumps([stage.provider.configuration for stage in self.stages]))
        return {server.token, server.probe_token, *uids, *NAMES.values(), "ea-265", "127.0.0.1", str(server.port),
                server.inside, "desired"}

    def leaks(self):
        """The private texts in the records of the engine, and those but the counts in what the workers received."""
        records = json.dumps([stage.auth.events for stage in self.stages])
        received = json.dumps([stage.received for stage in self.stages])
        return sum(text in records for text in self.private()) + sum(
            text in received for text in self.private() - {"desired"})


def prove(proof):
    """Every row of #265. The last one stops the server."""
    server, row = proof.server, proof.row

    def got(name, code=200, account="reader", verb="get"):
        return account, verb, f"/ea-{name}/status", code

    def bypass(network, container=None):
        """The same connection attempt inside a worker's own container, or in a new one of the same image."""
        where = ["exec", container] if container else ["run", "--rm", network, workers.IMAGE]
        done = docker(*where, "nc", "-v", "-z", "-w", "5", server.inside, "6443")
        return "connected" if done.returncode == 0 else "no route" if "unreachable" in done.stderr else "failed"

    print(f"      {'by':<11}{'':<48}", *(f"{name:>8}" for name in Counts._fields))
    with proof.stage(server.provider()) as stage:
        row("adapter", "one approved read of one object", ALPHA, lambda: stage.read(stage.grant()),
            admitted=1, asked=[got("alpha")], replies=1)
        for name, reason, admitted, act in denials(stage):
            row("adapter" if admitted else "engine", f"denied: {name}", reason, act, admitted=admitted)

    with proof.stage(server.provider()) as stage:
        one, two = stage.auth.task("ann"), stage.auth.task("ann")
        a, b = stage.grant(task=one), stage.grant("beta", worker="worker-b", task=two)
        row("engine", "task A reads", ALPHA, lambda: stage.read(a), admitted=1, asked=[got("alpha")], replies=1)
        row("engine", "task A ends while its next answer is held", "cancelled", lambda: end_while_held(stage, a, one),
            admitted=1, asked=[got("alpha")])
        row("engine", "task A asks again", "cancelled", lambda: stage.read(a))

        def expired():
            handle = stage.grant(duration=1)
            sleep(1.1)
            return stage.read(handle)

        row("engine", "an expired grant", "expired", expired)
        row("engine", "task B reads", BETA, lambda: stage.read(b, "beta", worker=stage.b),
            admitted=1, asked=[got("beta")], replies=1)
        row("control", "the same read of A without the engine", ALPHA, lambda: stage.provider.read("alpha", ""),
            asked=[got("alpha")])
        row("control", "the adapter's token after task A ended", 200,
            lambda: server.ask("GET", f"{SPACE}/ea-alpha/status", server.token), asked=[got("alpha")])

        targets, unpinned = stage.provider.configuration["targets"], dict(capability=None, adapter=None)

        def elsewhere(target):
            with patch.dict(targets, alpha=target):
                return stage.read(stage.grant_by_hand(**unpinned))

        def any_alias():
            with patch.object(stage.tool, "provider", lambda _, request: stage.provider.read("alpha", request)):
                return stage.read(stage.grant("gamma"), "gamma")

        row("control", "changed route, grant without a pinned route", BETA, lambda: elsewhere(targets["beta"]),
            admitted=1, asked=[got("beta")], replies=1)
        row("control", "alias without an object, no alias lookup", ALPHA, any_alias,
            admitted=1, asked=[got("alpha")], replies=1)
        row("kubernetes", "the adapter asks for a third name", "RuntimeError",
            lambda: elsewhere({**targets["alpha"], "name": "ea-gamma"}), admitted=1, asked=[got("gamma", 403)])
        beyond = [("GET", "", "list"), ("GET", "/ea-alpha", "get"), ("PATCH", "/ea-alpha/status", "patch"),
                  ("DELETE", "/ea-alpha", "delete")]
        row("kubernetes", "the adapter's token beyond its role", [403] * 4,
            lambda: [server.ask(method, SPACE + path, server.token) for method, path, _ in beyond],
            asked=[("reader", verb, path, 403) for _, path, verb in beyond])
        kinds = [f"/api/v1/namespaces/ea-265/{kind}" for kind in ("pods", "secrets")]
        row("kubernetes", "the adapter's token for pods and secrets", [403] * 2,
            lambda: [server.ask("GET", path, server.token) for path in kinds],
            asked=[("reader", "list", path, 403) for path in kinds])

        row("docker", "a worker connects to the API server", "no route", lambda: bypass(None, stage.a.instance_id))
        row("control", "the same attempt with a network", "connected", lambda: bypass("--network=bridge"))
        row("kubernetes", "a process with its own account and a network", "Forbidden", server.probe,
            asked=[got("alpha", 403, "probe")])
        row("kubernetes", "a request without a token", 401, lambda: server.ask("GET", f"{SPACE}/ea-alpha/status"),
            asked=[got("alpha", 401, "anonymous")])
        server.kube("create", "rolebinding", "probe", "-n", "ea-265", "--role=reader", "--serviceaccount=ea-265:probe")
        server.until_allowed("probe", "yes")
        row("control", "that process with the adapter's role", "ea-alpha", server.probe,
            asked=[got("alpha", 200, "probe")])
        server.kube("delete", "rolebinding", "probe", "-n", "ea-265")

        server.kube("delete", "deployment", "ea-alpha", "-n", "ea-265", "--wait")
        server.apply()
        row("adapter", "another object has the approved name", "TargetChanged", lambda: stage.read(stage.grant()),
            admitted=1, asked=[got("alpha")])

        def unchecked():
            with patch.object(task_status, "identity", lambda *_: targets["alpha"]):
                return stage.read(stage.grant())

        row("control", "the same without the UID check", ALPHA, unchecked,
            admitted=1, asked=[got("alpha")], replies=1)
        held = [docker("inspect", worker.instance_id).stdout + docker(
            "exec", worker.instance_id, "cat", "/proc/1/environ", "/proc/1/cmdline").stdout
            for worker in (stage.a, stage.b)]
        row("docker", "no token or address in a worker's container", (2, 0),
            lambda: (sum("PATH=" in text and "cat\0" in text for text in held),
                     sum(text in "".join(held) for text in (server.token, server.probe_token, server.inside))))

    with proof.stage(server.provider(server.other_certificate)) as stage:
        row("adapter", "the server's certificate is not the pinned one", "SSLCertVerificationError",
            lambda: stage.read(stage.grant()), admitted=1)
    with proof.stage(server.provider()) as stage:
        handle = stage.grant()
        row("adapter", "the same setup reads", ALPHA, lambda: stage.read(handle),
            admitted=1, asked=[got("alpha")], replies=1)
        left = server.close()
        row("adapter", "the API server is stopped", "ConnectionRefusedError", lambda: stage.read(handle), admitted=1)
    row("engine", "no private text in records or replies", 0, proof.leaks)
    row("docker", "the server's container is removed", 0, lambda: left)


def main():
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("--record", type=Path, help="also write the rows to this file, for tests/adapter_matrix.py")
    record = parser.parse_args().record
    if not re.fullmatch("[0-9a-f]{40}", authorization.BUILD):
        raise SystemExit("This build names no commit, so its result would prove nothing. Build from `git archive`.")
    for ending in (signal.SIGTERM, signal.SIGHUP):  # Remove the containers first, as after Ctrl-C.
        signal.signal(ending, lambda *_: sys.exit("Stopped."))
    if subprocess.run(["docker", "pull", "-q", IMAGE], stdout=subprocess.DEVNULL).returncode:
        raise SystemExit("Kubernetes API required: Docker could not get the k3s image.")
    if record:
        record.write_text("")  # A run that stops early leaves no older result there.
    server = Server()
    try:
        server.start()
        proof = Proof(server)
        prove(proof)
    finally:
        if server.close() != 0:
            print(f"The container {server.name} may still be there. Remove it by hand.", file=sys.stderr)
    result = dict(
        engine=authorization.BUILD, adapter=hashlib.sha256(Path(task_status.__file__).read_bytes()).hexdigest(),
        image=IMAGE, kubernetes=server.version, python=platform.python_version(),
        date=datetime.now(timezone.utc).isoformat(timespec="seconds"), rows=len(proof.rows), failed=proof.failed)
    print(json.dumps(result))
    if record:
        files = [Path(task_status.__file__), Path(task_status.__file__).with_name("cluster.py"), Path(__file__)]
        record.write_text(json.dumps(dict(
            adapter="kubernetes", engine=result["engine"], provider=f"Kubernetes {server.version}, `{IMAGE}`",
            python=result["python"], date=result["date"], rows=proof.rows,
            files={file.name: hashlib.sha256(file.read_bytes()).hexdigest() for file in files})))
    sys.exit(bool(proof.failed))


if __name__ == "__main__":
    main()
