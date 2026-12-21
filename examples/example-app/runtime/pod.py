"""Disposable cluster workers. Only the host has Kubernetes credentials."""
from contextlib import ExitStack, suppress
import json
from pathlib import Path
import secrets
import select
import subprocess
import sys
import threading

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


class PodAgent:
    def __init__(self, alias, role, script, plan):
        self.alias = alias
        self.pod = f"ea-{role}-{secrets.token_hex(5)}"
        self.script = script
        self.plan = plan
        self.channel = self.handle = None
        self.lock = threading.Lock()
        self.ended = False

    def failure_reason(self, error):
        return type(error).__name__

    def emit(self, kind, **fields):
        send(self.alias, kind, **fields)

    def verify(self, channel):
        return self.alias if channel is self.channel and channel.poll() is None else None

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

    def work(self):
        created = False
        try:
            self.check()
            self.emit("launching", pod=self.pod)
            pod = json.loads(kube("create", "-f", "-", "-o", "json", data=json.dumps(pod_spec(self.pod))))
            created = True
            uid = pod["metadata"]["uid"]
            kube("wait", "--for=condition=Ready", "pod/"+self.pod, "--timeout=30s", timeout=35)
            self.check()
            self.emit("started", pod=self.pod, uid=uid, image=IMAGE)
            command = [*KUBE, "exec", "-i", self.pod, "--", "python", "-I", "-B", "-u", "-c",
                       (HERE/self.script).read_text()]
            with ExitStack() as cleanup:
                self.channel = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                stderr=subprocess.DEVNULL, text=True)
                cleanup.callback(self.stop)
                actual = json.loads(kube("get", "pod", self.pod, "-o", "json"))
                if actual["metadata"]["uid"] != uid or actual["status"]["phase"] != "Running":
                    raise ValueError
                with self.lock:
                    self.check()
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
                    kube("delete", "pod", self.pod, "--ignore-not-found", "--wait=true")
                self.emit("exited" if created else "notStarted")
            except Exception:
                self.emit("exitFailed")

    def stop(self):
        with suppress(BrokenPipeError):
            self.channel.stdin.close()
        try:
            self.channel.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.channel.kill()
            self.channel.wait()
        self.channel.stdout.close()


def supervise(agents, decide):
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
