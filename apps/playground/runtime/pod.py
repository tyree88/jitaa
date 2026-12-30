"""Disposable cluster workers. Only the host has Kubernetes credentials."""
from contextlib import ExitStack, contextmanager, suppress
import json
from pathlib import Path
import secrets
import select
import subprocess
import sys
import threading
import time
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
CONFIG = ROOT / ".scratch/operations/kubeconfig"
NAMESPACE = "ea-research"
CONTEXT = "kind-ea-824c"
IMAGE = "python:3.12-slim"
KUBE = ["kubectl", "--kubeconfig", str(CONFIG), "--context", CONTEXT, "-n", NAMESPACE]
OUTPUT = threading.Lock()


def send(alias, kind, **fields):
    with OUTPUT:
        print(json.dumps(dict(alias=alias, kind=kind, **fields)), flush=True)


def kube(*args, data=None, timeout=12):
    return subprocess.run([*KUBE, "--request-timeout=10s", *args], input=data or "", text=True,
                          capture_output=True, check=True, timeout=timeout).stdout


@contextmanager
def local_api():
    from kubernetes import config
    with config.new_client_from_config(config_file=str(CONFIG), context=CONTEXT, persist_config=False) as api:
        endpoint = urlparse(api.configuration.host)
        if endpoint.scheme != "https" or endpoint.hostname != "127.0.0.1":
            raise ValueError("Expected the local kind endpoint")
        yield api


def delete_worker(name, uid):
    """A name can be reused between the last identity check and deletion."""
    from kubernetes.client import CoreV1Api
    from kubernetes.client.exceptions import ApiException
    if not isinstance(uid, str) or not uid:
        raise ValueError("Missing worker UID")
    with local_api() as api:
        pods = CoreV1Api(api)
        try:
            pods.delete_namespaced_pod(name, NAMESPACE, body={"preconditions": {"uid": uid}},
                                       _request_timeout=6)
        except ApiException as error:
            if error.status == 404:
                return
            if error.status != 409:
                raise
            # A conflict is safe only once we confirm the original pod is gone.
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                current = pods.read_namespaced_pod(name, NAMESPACE, _request_timeout=3)
            except ApiException as error:
                if error.status == 404:
                    return
                raise
            if current.metadata.uid and current.metadata.uid != uid:
                return
            time.sleep(0.2)
        raise TimeoutError("Worker exit unconfirmed")


def pod_spec(name):
    return {
        "apiVersion": "v1", "kind": "Pod",
        "metadata": {"name": name, "labels": {"app": "ea-research"}},
        "spec": {"automountServiceAccountToken": False, "enableServiceLinks": False,
                 "activeDeadlineSeconds": 300, "terminationGracePeriodSeconds": 0, "restartPolicy": "Never",
                 "securityContext": {"runAsNonRoot": True, "runAsUser": 10001,
                                     "seccompProfile": {"type": "RuntimeDefault"}},
                 "containers": [{"name": "agent", "image": IMAGE, "imagePullPolicy": "Never",
                                 "command": ["python", "-I", "-B", "-c", "import signal; signal.pause()"],
                                 "resources": {"limits": {"cpu": "250m", "memory": "96Mi"}},
                                 "securityContext": {"readOnlyRootFilesystem": True,
                                                     "allowPrivilegeEscalation": False,
                                                     "capabilities": {"drop": ["ALL"]}}}]}}


class Stopped(Exception):
    pass


def bindings():
    # Not at the top: observe.py and other scripts import this file without the repository root on the path.
    from workers import bindings
    return bindings()


class _PodWorker:
    """One bound pod exec stream for the compiled Workers table."""

    def __init__(self, channel, instance_id):
        self._channel = channel
        self.instance_id = instance_id

    def proves(self, channel):
        return channel is not None and channel is self._channel and channel.poll() is None


class PodAgent:
    def __init__(self, alias, role, script, plan, *, workers=None):
        self.alias = alias
        self.pod = f"ea-{role}-{secrets.token_hex(5)}"
        self.script = script
        self.plan = plan
        self._bindings = bindings() if workers is None else workers
        self._worker = None
        self._uid = None
        self._channel = None
        self.handle = self.execution_ref = None
        self.lock = threading.Lock()
        self.ended = False

    @property
    def channel(self):
        return self._channel

    @channel.setter
    def channel(self, value):
        self._channel = value
        if value is not None and self._worker is None:
            worker = _PodWorker(value, object() if self._uid is None else self._uid)
            if self._bindings is not None and not self._bindings.bind(self.alias, worker):
                return
            self._worker = worker

    def failure_reason(self, error):
        return type(error).__name__

    def emit(self, kind, **fields):
        send(self.alias, kind, **fields)

    def verify(self, channel):
        if self._bindings is not None:
            return self._bindings.verify(channel)
        return self.alias if channel is not None and channel is self._channel and channel.poll() is None else None

    def check(self):
        if self.ended:
            raise Stopped

    def reply(self, value):
        self.channel.stdin.write(json.dumps(value)+"\n")
        self.channel.stdin.flush()

    def receive(self):
        if not select.select([self.channel.stdout], [], [], 15)[0]:
            raise TimeoutError
        value = json.loads(self.channel.stdout.readline(4096))
        self.check()
        return value

    def verify_pod(self, uid):
        actual = json.loads(kube("get", "pod", self.pod, "-o", "json"))
        if not uid or actual["metadata"]["uid"] != uid or actual["status"]["phase"] != "Running":
            if self._worker is not None:
                self._worker.instance_id = None
            raise ValueError("Worker replaced or stopped")

    def work(self):
        uid = None
        created = False
        try:
            self.check()
            self.emit("launching", pod=self.pod)
            pod = json.loads(kube("create", "-f", "-", "-o", "json", data=json.dumps(pod_spec(self.pod))))
            created = True
            uid = pod["metadata"]["uid"]
            self._uid = uid
            kube("wait", "--for=condition=Ready", "pod/"+self.pod, "--timeout=30s", timeout=35)
            self.check()
            self.verify_pod(uid)
            self.emit("started", pod=self.pod, uid=uid, image=IMAGE)
            command = [*KUBE, "exec", "-i", self.pod, "--", "python", "-I", "-B", "-u", "-c",
                       (HERE/self.script).read_text()]
            with ExitStack() as cleanup:
                self.channel = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                stderr=subprocess.DEVNULL, text=True)
                cleanup.callback(self.stop)
                self.verify_pod(uid)
                with self.lock:
                    self.check()
                    self.execution_ref = uid
                    self.emit("bound", pod=self.pod, uid=uid)
                    self.reply(self.plan)
                self.inspect(cleanup)
        except Stopped:
            pass
        except Exception as error:
            reason = self.failure_reason(error) if created else "Check the local kind cluster and kubeconfig."
            self.emit("failure", reason=reason)
        finally:
            self.cancel(cleanup=True)
            try:
                if created:
                    delete_worker(self.pod, uid)
                self.emit("exited" if created else "notStarted")
            except Exception:
                self.emit("exitFailed")

    def stop(self):
        if self._bindings is not None:
            self._bindings.unbind(self.alias)
        with suppress(BrokenPipeError):
            self.channel.stdin.close()
        try:
            self.channel.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.channel.kill()
            self.channel.wait()
        self.channel.stdout.close()


def supervise(agents, decide):
    shared = bindings()
    if shared is not None:
        for agent in agents.values():
            if agent._worker is None:
                agent._bindings = shared
    threads = [threading.Thread(target=agent.work) for agent in agents.values()]
    for thread in threads:
        thread.start()
    for line in sys.stdin:
        command = json.loads(line)
        if command == "close":
            break
        decide(agents, command)
    for agent in agents.values():
        agent.cancel()
    for thread in threads:
        thread.join()
