"""Protect one read of a real Kubernetes API server for one Task. docs/first-protected-tool.md explains each step.

It needs Docker and both installed packages of one commit. From the root of that commit's export:

    .venv/bin/python examples/task/first_tool.py

It starts one API server and two workers in containers, and removes them. It fails if the records do not agree."""

import subprocess
import sys
from contextlib import closing
from pathlib import Path
from time import monotonic

# No package holds these files. Last on the path, so that the two installed packages come before their source.
ROOT = Path(__file__).resolve().parents[2]
sys.path += [str(ROOT), str(ROOT / "src"), str(ROOT / "apps/playground/runtime"), str(ROOT / "apps/playground/test")]

from _ephemeral_authorization import Workers  # noqa: E402
from authorization import Authority, binding  # noqa: E402
from task_status import DEFINITION, TaskStatus, approve_status, status_tool  # noqa: E402
from task_status_live import IMAGE, Server  # noqa: E402
from workers import DockerWorker, Host  # noqa: E402


def connect(server):
    """The provider. Only the host has the address, the certificate, the token and the names behind the aliases."""
    return TaskStatus(f"https://127.0.0.1:{server.port}", server.certificate, server.targets(), server.token)


def protect(provider, verify):
    """One engine and one tool in front of the provider. Permissions say what the owner may approve, and grant nothing."""
    permissions = {("ann", "worker-a", "alpha"), ("ann", "worker-a", "beta"), ("ann", "worker-b", "beta")}
    authority = Authority(permissions, monotonic, engine="rust", capabilities=(DEFINITION,))
    tool = status_tool(authority, verify, provider)
    authority.adapters = {binding(tool.adapter, tool.configuration): {DEFINITION.digest}}
    return authority, tool


def run(server):
    provider = connect(server)
    aliases = {target["name"]: alias for alias, target in provider.configuration["targets"].items()}

    with closing(Host(lambda alias: DockerWorker(), bindings=Workers())) as host:
        authority, tool = protect(provider, host.verify)

        def ask(title, worker, grant, resource):
            """One request of a worker, with what the engine and the API server recorded about it."""
            decided, served = len(authority.events), len(server.requests())
            try:
                answer = worker.invoke(tool, dict(handle=grant, action="metadata.read", resource=resource))
            except PermissionError as error:
                answer = error
            events = authority.events[decided:]
            requests = [(verb, aliases[path.split("/")[-2]], code) for _, verb, path, code in server.requests()[served:]]
            print(title)
            print("  answer:    ", answer)
            print("  engine:    ", "; ".join(
                f"{event['phase']} {event['requested_resource']} {event['decision']} ({event['reason']})"
                for event in events))
            print("  API server:", "; ".join(f"{verb} {alias} {code}" for verb, alias, code in requests) or "no request")
            admitted = [event["requested_resource"] for event in events
                        if (event["phase"], event["decision"]) == ("invoke", "allow")]
            if admitted != [alias for _, alias, _ in requests]:
                raise SystemExit("The engine and the API server do not agree.")

        a, b = host.start("worker-a"), host.start("worker-b")
        task_a, task_b = authority.task("ann"), authority.task("ann")
        grant_a = approve_status(authority, "ann", tool, "worker-a", "alpha", duration=60, request_key="a", task=task_a)
        grant_b = approve_status(authority, "ann", tool, "worker-b", "beta", duration=60, request_key="b", task=task_b)

        ask("Worker A reads alpha in Task A", a, grant_a, "alpha")
        ask("Worker A asks for beta with the same Grant", a, grant_a, "beta")
        authority.end_task("ann", task_a)
        ask("Task A has ended. Worker A asks for alpha again", a, grant_a, "alpha")
        ask("Worker B reads beta in Task B", b, grant_b, "beta")
    print("The engine and the API server agree on every step.")


def main():
    if subprocess.run(["docker", "pull", "-q", IMAGE], stdout=subprocess.DEVNULL).returncode:
        raise SystemExit("Kubernetes API required: Docker could not get the k3s image.")
    server = Server()
    try:
        server.start()
        run(server)
    finally:
        server.close()


if __name__ == "__main__":
    main()
