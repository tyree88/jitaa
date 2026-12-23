"""Host-owned worker bindings and optional Docker transport."""

import json
import os
import select
import subprocess
from contextlib import ExitStack, suppress
from types import MappingProxyType

from authorization import METHODS


# The suites and examples read this in the trusted host only. Authority refuses a name it does not know.
ENGINE = os.environ.get("EPHEMERAL_ENGINE", "python")
# EA_HOST names the host process that the JavaScript client starts. This one is Python: asked for another, it must
# not decide in its place.
if os.environ.get("EA_HOST") not in (None, "", "python", ENGINE):
    raise ValueError("EA_HOST asks for another host than EPHEMERAL_ENGINE selects here")


def bindings():
    """With Rust selected, the compiled host also decides which worker a channel proves."""
    if ENGINE == "rust":
        from _ephemeral_authorization import Workers  # A missing extension stops here.
        return Workers()


IMAGE = "busybox@sha256:5b0da975d434fb4475a57a353c505122dffbe8b066b7414a3a4391e20bc41028"


def docker(*args):
    timeout = 180 if args[0] == "create" else 30
    return subprocess.check_output(["docker", *args], text=True, timeout=timeout).strip()


class StreamWorker:
    def exchange(self, value, *, limit=-1):
        if self.process.poll() is not None:
            raise BrokenPipeError("Worker already exited")
        self.process.stdin.write(json.dumps(value).encode() + b"\n")
        self.process.stdin.flush()
        if not select.select([self.channel], [], [], 10)[0]:
            raise TimeoutError("No worker response")
        line = self.channel.readline(limit)
        if not line.endswith(b"\n"):
            raise PermissionError("Incomplete or oversized worker reply")
        return json.loads(line)


class DockerWorker(StreamWorker):
    """The trusted host attaches to a specific container ID, never a worker-supplied name."""

    def __init__(self, image=IMAGE, command=("cat",)):
        self.instance_id = docker(
            "create", "-i", "--network=none", "--read-only", "--cap-drop=ALL",
            "--user=65534:65534", image, *command,
        )
        try:
            self.process = subprocess.Popen(
                ["docker", "start", "-ai", self.instance_id],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            )
        except OSError:
            docker("rm", "-f", self.instance_id)
            raise
        self.channel = self.process.stdout
        # Even policy-only cases must wait for attach before teardown can remove the container.
        try:
            if self.exchange("ready") != "ready":
                raise RuntimeError("Unexpected worker handshake")
        except BaseException:
            self.close()
            raise

    def proves(self, channel):
        if channel is not self.channel or self.process.poll() is not None:
            return False
        try:
            return docker("inspect", "-f", "{{.State.Running}}", self.instance_id) == "true"
        except subprocess.SubprocessError as error:
            raise OSError("Container verification unavailable") from error

    def invoke(self, tool, message, method="invoke"):
        # The host, never the worker, selects the tool method. Check it before any exchange.
        if method not in METHODS or not callable(getattr(tool, method, None)):
            raise ValueError("Unknown tool method")
        request = self.exchange(message)
        # A dead stream cannot acknowledge denial. Only relay authorized results.
        result = getattr(tool, method)(self.channel, request)
        return self.exchange(result)

    def close(self):
        try:
            docker("rm", "-f", self.instance_id)
        finally:
            # An exit racing a buffered write can surface again when stdin closes.
            with suppress(BrokenPipeError), self.process:
                self.process.kill()


class Host:
    """One test owns its bindings. A retired worker alias cannot be recycled."""

    def __init__(self, launch, agents=None, *, bindings=None):
        """agents: trusted (issuer, subject) -> organizational agent (P47). An agent holds no authority itself.
        bindings: a compiled `Workers`, which then decides which worker a channel proves."""
        self._bindings = bindings
        agents = {} if agents is None else agents
        if not isinstance(agents, dict) or not all(
                type(key) is tuple and len(key) == 2 and all(type(part) is str and part for part in key)
                and type(agent) is str and agent for key, agent in agents.items()):
            raise ValueError("Invalid agent identities")
        self._map = MappingProxyType(dict(agents))
        self.launch = launch
        self._workers = {}
        self._instances = {}
        self._agents = {}  # alias -> agent, or None for an identity this host does not map; kept after retirement
        self._cleanup = ExitStack()

    @property
    def agents(self):
        """Fixed when the host starts, so an execution's agent cannot change under it."""
        return self._map

    def start(self, alias, identity=None):
        if alias in self._workers:
            raise ValueError("Use a fresh worker alias")
        if self._map and identity is None:
            raise ValueError("Identity required")  # Otherwise an unattributed execution would still verify.
        if identity is not None and not (type(identity) is tuple and len(identity) == 2
                                         and all(type(part) is str and part for part in identity)):
            raise ValueError("Invalid identity")
        client = self.launch(alias)
        self._cleanup.callback(self.retire, alias)
        self._workers[alias] = client
        self._instances[alias] = client.instance_id
        if identity is not None:
            # Match issuer and subject together. The same subject from another issuer is another principal.
            self._agents[alias] = self._map.get(identity)
        if self._bindings:
            self._bindings.bind(alias, client)
            if identity is not None and self._agents[alias] is None:
                self._bindings.unbind(alias)  # An identity no trusted mapping names is never verified.
        return client

    def agent(self, alias):
        """The organizational agent an execution ran for, even after it retired."""
        return self._agents.get(alias)

    def executions(self, agent):
        return [alias for alias, bound in self._agents.items() if bound == agent and agent is not None]

    def worker(self, alias):
        return self._workers[alias]

    def unbind(self, alias):
        # Leave the channel open so an in-flight read can finish without releasing data.
        self._instances.pop(alias, None)
        if self._bindings:
            self._bindings.unbind(alias)

    def retire(self, alias, settled=None):
        """settled: for a planned retirement, the host's check that this execution leaves nothing unresolved.
        Anything but True, or a failed check, keeps it running, so no obligation is abandoned (P45)."""
        if settled is not None:
            try:
                ready = settled(alias) is True
            except Exception:
                ready = False
            if not ready:
                raise RuntimeError("Unresolved obligations")
        self.unbind(alias)
        client = self._workers[alias]
        if client is not None:
            self._workers[alias] = None  # Reserve the alias even after its worker exits.
            client.close()

    def verify(self, channel):
        if self._bindings:
            return self._bindings.verify(channel)  # Rust decides whom a channel proves, also when there is none.
        if channel is None:
            return None
        matches = []
        for alias, instance in self._instances.items():
            client = self._workers[alias]
            if alias in self._agents and self._agents[alias] is None:
                continue  # An identity no trusted mapping names is never verified.
            if instance is not None and client.instance_id == instance and client.proves(channel):
                matches.append(alias)
        return matches[0] if len(matches) == 1 else None

    def close(self):
        for alias in list(self._instances):
            self.unbind(alias)
        self._cleanup.close()
