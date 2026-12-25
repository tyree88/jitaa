"""Provision one disposable runner for an eligible queued dev CI job.

Execute this from a reviewed, trusted checkout on the Mac, never from PR code.
The guest receives a short-lived registration token, never the host's GitHub login.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time

REPO = "tyree88/ephemeral-agents"
REPO_ID = 1499025359
OWNER_ID = 24638772
JOBS = ("acceptance", "rust-decisions", "rust-python-binding", "postgres", "playground")
HERE = Path(__file__).resolve().parent
STATE = Path.home() / ".local/share/ea-local-ci"


def command(*args, data=None, timeout=120):
    return subprocess.run(args, input=data, capture_output=True, check=True, timeout=timeout).stdout


def api(path):
    return json.loads(command("gh", "api", path))


def pages(path, key):
    return [item for page in json.loads(command("gh", "api", "--paginate", "--slurp", path))
            for item in page[key]]


def repo_path(path):
    return f"repos/{REPO}/{path}"


def trusted_repo():
    repo = api(f"repos/{REPO}")
    if repo["id"] != REPO_ID or not repo["private"] or repo["owner"]["id"] != OWNER_ID:
        raise RuntimeError("Repository identity or visibility changed")


def label_for(run, name):
    return f"ea-dev-{run['id']}-{run['run_attempt']}-{name}"


def eligible(run, job, pr=None, dev_sha=None):
    """No arbitrary code, event or cross-repository job can request a local runner."""
    if (run.get("path") != ".github/workflows/offline.yml"
            or run.get("head_repository", {}).get("id") != REPO_ID
            or run.get("actor", {}).get("id") != OWNER_ID
            or run.get("triggering_actor", {}).get("id") != OWNER_ID
            or job.get("status") != "queued" or job.get("name") not in JOBS
            or job.get("run_id") != run.get("id")
            or job.get("run_attempt") != run.get("run_attempt")
            or job.get("head_sha") != run.get("head_sha")):
        return False
    if set(job.get("labels", ())) != {"self-hosted", "linux", "ARM64", label_for(run, job["name"])}:
        return False
    if run.get("event") == "push":
        return run.get("head_branch") == "dev" and run["head_sha"] == dev_sha
    if run.get("event") != "pull_request" or not pr or len(run.get("pull_requests", [])) != 1:
        return False
    association = run["pull_requests"][0]
    return (
        pr["number"] == association["number"] and pr["state"] == "open"
        and pr["base"]["repo"]["id"] == pr["head"]["repo"]["id"] == REPO_ID
        and pr["user"]["id"] == OWNER_ID
        and pr["base"]["ref"] == association["base"]["ref"] == "dev"
        and pr["base"]["sha"] == association["base"]["sha"]
        and pr["head"]["ref"] == association["head"]["ref"] == run["head_branch"]
        and pr["head"]["sha"] == association["head"]["sha"] == run["head_sha"]
    )


def verify(run, job):
    trusted_repo()
    pr = dev_sha = None
    if run["event"] == "pull_request" and len(run.get("pull_requests", [])) == 1:
        pr = api(repo_path(f"pulls/{run['pull_requests'][0]['number']}"))
    elif run["event"] == "push":
        dev_sha = api(repo_path("git/ref/heads/dev"))["object"]["sha"]
    return eligible(run, job, pr, dev_sha)


def guest(vm, *args, data=None, timeout=120):
    return command("limactl", "shell", "--workdir", "/tmp", vm, "--", *args, data=data, timeout=timeout)


def lifecycle(vm, run, job, log):
    label = label_for(run, job["name"])
    command("limactl", "start", "--tty=false", "--name", vm, str(HERE / "lima.yaml"), timeout=240)
    # Re-read eligibility after provisioning the VM, before issuing any credentials.
    latest = api(repo_path(f"actions/runs/{run['id']}"))
    current = api(repo_path(f"actions/jobs/{job['id']}"))
    if not verify(latest, current) or latest["run_attempt"] != run["run_attempt"]:
        raise RuntimeError("Queued job no longer matches the approved run")
    for target, source in (("provision", "provision.sh"), ("job", "guest-job.sh")):
        dest = f"/root/ea-ci-{target}.sh"
        guest(vm, "sudo", "install", "-m", "700", "/dev/null", dest)
        guest(vm, "sudo", "tee", dest, data=(HERE / source).read_bytes())
    guest(vm, "sudo", "install", "-m", "600", "/dev/null", "/root/ea-ci-token")
    token = command("gh", "api", "--method", "POST", repo_path("actions/runners/registration-token"), "--jq", ".token")
    guest(vm, "sudo", "tee", "/root/ea-ci-token", data=token)
    del token
    guest(vm, "sudo", "systemd-run", "--unit=ea-ci-job", "--property=RuntimeMaxSec=40min",
          "--property=TimeoutStopSec=15s", "/bin/bash", "/root/ea-ci-job.sh", job["name"], vm, label)
    deadline = time.monotonic() + 43 * 60
    while time.monotonic() < deadline:
        current = api(repo_path(f"actions/jobs/{job['id']}"))
        if current["status"] == "completed":
            if current.get("runner_name") != vm:
                raise RuntimeError("Job completed on an unexpected runner")
            return current.get("conclusion")
        unit = guest(vm, "sudo", "systemctl", "show", "ea-ci-job", "-p", "ActiveState", "--value").strip()
        if unit not in (b"active", b"activating"):
            # GitHub may finish recording a job just after the runner exits.
            time.sleep(10)
            current = api(repo_path(f"actions/jobs/{job['id']}"))
            if current["status"] == "completed" and current.get("runner_name") == vm:
                return current.get("conclusion")
            raise RuntimeError(f"Runner stopped before GitHub recorded completion: {unit.decode()}")
        time.sleep(15)
    raise TimeoutError("Runner exceeded its bounded lifetime")


def cleanup(vm, log):
    # Capture runner service logs privately, then delete only this controller's VM.
    try:
        log.write_bytes(guest(vm, "sudo", "journalctl", "-u", "ea-ci-job", "--no-pager"))
    except (subprocess.SubprocessError, OSError):
        pass
    names = command("limactl", "list", "-q").decode().split()
    if vm in names:
        command("limactl", "stop", "--force", vm, timeout=120)
        command("limactl", "delete", "--force", vm, timeout=120)
    for runner in pages(repo_path("actions/runners?per_page=100"), "runners"):
        if runner["name"] == vm:
            if runner["busy"] or runner["status"] != "offline":
                raise RuntimeError("Temporary runner still appears online or busy; inspect before continuing")
            command("gh", "api", "--method", "DELETE", repo_path(f"actions/runners/{runner['id']}"))


def run_job(run, job):
    # A durable record prevents blind retries of an unchanged run/attempt even after restart.
    record = STATE / f"{run['id']}-{run['run_attempt']}-{job['id']}.json"
    if record.exists():
        return False
    vm = f"ea-dev-{run['id']}-{run['run_attempt']}-{secrets.token_hex(4)}"
    state = {"vm": vm, "run": run["id"], "attempt": run["run_attempt"], "job": job["id"],
             "head": run["head_sha"], "name": job["name"], "state": "started"}
    with record.open("x") as f:
        json.dump(state, f)
    print(f"Starting {job['name']} on {vm} at {run['head_sha']}", flush=True)
    try:
        state["state"] = lifecycle(vm, run, job, record.with_suffix(".log"))
    except BaseException:
        state["state"] = "controller-error"
        raise
    finally:
        try:
            cleanup(vm, record.with_suffix(".log"))
        except BaseException:
            state["state"] = "cleanup-error"
            raise
        finally:
            record.write_text(json.dumps(state))
            print(f"{job['name']}: {state['state']}", flush=True)
    return True


def candidates(run_id=None):
    if run_id:
        runs = [api(repo_path(f"actions/runs/{run_id}"))]
    else:
        runs = [run for status in ("queued", "in_progress")
                for run in pages(repo_path(f"actions/workflows/offline.yml/runs?status={status}&per_page=100"), "workflow_runs")]
    for run in sorted(runs, key=lambda run: run["created_at"]):
        if run["status"] == "completed":
            continue
        for job in pages(repo_path(f"actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs?per_page=100"), "jobs"):
            if verify(run, job):
                yield run, job


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", type=int)
    parser.add_argument("--watch", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    if STATE.stat().st_mode & 0o077:
        raise RuntimeError("Local controller state must be private")
    with (STATE / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        trusted_repo()
        stale = [p for p in STATE.glob("*.json") if json.loads(p.read_text())["state"] in {"started", "cleanup-error"}]
        if stale:
            raise RuntimeError("An interrupted runner needs cleanup before starting another job")
        while True:
            for run, job in candidates(args.run_id):
                if run_job(run, job):
                    break  # Read a fresh queue after each job.
            else:
                if not args.watch:
                    return
                time.sleep(20)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, subprocess.SubprocessError, OSError) as error:
        # Command exceptions can contain credentials via stdin; never print raw command output.
        print(f"Controller stopped: {type(error).__name__}", file=sys.stderr)
        sys.exit(1)
