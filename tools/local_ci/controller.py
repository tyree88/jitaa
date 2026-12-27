"""Provision one disposable runner for an eligible queued dev CI job.

Execute this from a reviewed, trusted checkout on the Mac, never from PR code.
The guest receives a short-lived registration token, never the host's GitHub login.
"""
import argparse
import base64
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
OFFLINE = ".github/workflows/offline.yml"
INTEGRATION = ".github/workflows/dev-integration.yml"
INTEGRATION_JOBS = ("dev-docker", "dev-spire")
JOBS = ("acceptance", "rust-decisions", "rust-python-binding", "postgres", "playground")
HERE = Path(__file__).resolve().parent
STATE = Path.home() / ".local/share/ea-local-ci"


class JobStaleError(RuntimeError):
    """Raised when a queued job loses eligibility before runner execution."""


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
    integration = run.get("path") == INTEGRATION
    if integration and (run.get("event") != "pull_request"
                        or run.get("status") not in ("queued", "in_progress")
                        or type(job.get("runner_id")) is not int or job["runner_id"] != 0
                        or job.get("runner_name") != ""):
        return False
    if (run.get("path") not in (OFFLINE, INTEGRATION)
            or run.get("head_repository", {}).get("id") != REPO_ID
            or run.get("actor", {}).get("id") != OWNER_ID
            or run.get("triggering_actor", {}).get("id") != OWNER_ID
            or job.get("status") != "queued" or job.get("name") not in (INTEGRATION_JOBS if integration else JOBS)
            or job.get("run_id") != run.get("id")
            or job.get("run_attempt") != run.get("run_attempt")
            or job.get("head_sha") != run.get("head_sha")):
        return False
    if set(job.get("labels", ())) != {label_for(run, job["name"])}:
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
        and bool(dev_sha) and pr["base"]["sha"] == dev_sha
        and pr["head"]["ref"] == association["head"]["ref"] == run["head_branch"]
        and pr["head"]["sha"] == association["head"]["sha"] == run["head_sha"]
    )


def authorize(run, job, *, fail_on_workflow_mismatch=False):
    trusted_repo()
    pr = dev_sha = None
    if run["event"] == "pull_request" and len(run.get("pull_requests", [])) == 1:
        pr = api(repo_path(f"pulls/{run['pull_requests'][0]['number']}"))
    if run["event"] in ("pull_request", "push"):
        dev_sha = api(repo_path("git/ref/heads/dev"))["object"]["sha"]
    if not eligible(run, job, pr, dev_sha):
        return None
    if pr:
        comparison = api(repo_path(f"compare/{dev_sha}...{run['head_sha']}"))
        if (comparison.get("status") not in ("ahead", "identical")
                or (comparison.get("base_commit") or {}).get("sha") != dev_sha
                or (comparison.get("merge_base_commit") or {}).get("sha") != dev_sha):
            return None
    checkout = pr["merge_commit_sha"] if pr else dev_sha
    if not checkout:
        return None
    if pr:
        commit = api(repo_path(f"git/commits/{checkout}"))
        if (commit.get("sha") != checkout
                or [(parent or {}).get("sha") for parent in (commit.get("parents") or [])] != [dev_sha, run["head_sha"]]):
            return None
    path = run["path"]  # eligible() restricts this to the two exact workflow paths.
    files = (path, ".github/check-suite.sh") if path == INTEGRATION else (path,)
    for filename in files:
        trusted = (HERE.parent.parent / filename).read_bytes()
        for ref in {run["head_sha"], checkout}:
            actual = api(repo_path(f"contents/{filename}?ref={ref}"))
            if actual["encoding"] != "base64" or base64.b64decode(actual["content"]) != trusted:
                if fail_on_workflow_mismatch:
                    raise RuntimeError("Approved workflow snapshot no longer matches")
                return None
    return {
        "GITHUB_REPOSITORY_ID": str(REPO_ID), "GITHUB_ACTOR_ID": str(OWNER_ID),
        "GITHUB_RUN_ID": str(run["id"]), "GITHUB_RUN_ATTEMPT": str(run["run_attempt"]),
        "GITHUB_JOB": job["name"], "GITHUB_EVENT_NAME": run["event"],
        "GITHUB_SHA": checkout, "GITHUB_WORKFLOW_SHA": checkout,
        "GITHUB_WORKFLOW_REF": f"{REPO}/{path}@" +
        (f"refs/pull/{pr['number']}/merge" if pr else "refs/heads/dev"),
        "GITHUB_REF": f"refs/pull/{pr['number']}/merge" if pr else "refs/heads/dev",
        "GITHUB_BASE_REF": "dev" if pr else "",
        "GITHUB_HEAD_REF": run["head_branch"] if pr else "",
    }


def guest(vm, *args, data=None, timeout=120):
    return command("limactl", "shell", "--workdir", "/tmp", vm, "--", *args, data=data, timeout=timeout)


def matching_runners(vm, label=None):
    """A duplicate pilot label is a stop signal, not a distributed reservation."""
    return [runner for runner in pages(repo_path("actions/runners?per_page=100"), "runners")
            if runner["name"] == vm or (label and any(
                item["name"].casefold() == label.casefold() for item in runner["labels"]))]


def lifecycle(vm, run, job, log):
    label = label_for(run, job["name"])
    command("limactl", "start", "--tty=false", "--name", vm, str(HERE / "lima.yaml"), timeout=240)
    # Trusted scripts are installed before untrusted code is accessible. Provision
    # packages first, without registration credentials in the VM.
    for target, source in (("provision", "provision.sh"), ("job", "guest-job.sh")):
        dest = f"/root/ea-ci-{target}.sh"
        guest(vm, "sudo", "install", "-m", "700", "/dev/null", dest)
        guest(vm, "sudo", "tee", dest, data=(HERE / source).read_bytes())
    hook = "/usr/local/bin/ea-ci-prejob.sh"
    guest(vm, "sudo", "install", "-m", "755", "/dev/null", hook)
    guest(vm, "sudo", "tee", hook, data=(HERE / "prejob.sh").read_bytes())
    guest(vm, "sudo", "systemd-run", "--wait", "--unit=ea-ci-provision",
          "--property=RuntimeMaxSec=15min", "/bin/bash", "/root/ea-ci-provision.sh", job["name"], timeout=930)
    # Re-read eligibility after provisioning, immediately before issuing credentials.
    latest = api(repo_path(f"actions/runs/{run['id']}"))
    current = api(repo_path(f"actions/jobs/{job['id']}"))
    if current.get("runner_id") or current.get("runner_name"):
        raise RuntimeError("Queued job was already claimed by an unexpected runner")
    expected = authorize(latest, current, fail_on_workflow_mismatch=True)
    if (not expected or latest["run_attempt"] != run["run_attempt"]
            or latest["id"] != run["id"] or latest["head_sha"] != run["head_sha"]
            or current["id"] != job["id"] or current["name"] != job["name"]):
        raise JobStaleError("Queued job no longer matches the approved run")
    guest(vm, "sudo", "install", "-m", "644", "/dev/null", "/etc/ea-ci-job.json")
    guest(vm, "sudo", "tee", "/etc/ea-ci-job.json", data=json.dumps(expected).encode())
    # Negative control: exercise the installed hook with no GitHub identity.
    try:
        guest(vm, "sudo", "-u", "ea-ci", "env", "-i", hook)
    except subprocess.CalledProcessError as error:
        if error.returncode != 1 or b"mismatched GITHUB_REPOSITORY_ID" not in error.stderr:
            raise
    else:
        raise RuntimeError("Pre-job identity hook admitted a missing identity")
    pilot_label = label if run.get("path") == INTEGRATION else None
    if pilot_label and matching_runners(vm, pilot_label):
        raise RuntimeError("Integration label is already registered")
    guest(vm, "sudo", "install", "-m", "600", "/dev/null", "/root/ea-ci-token")
    token = command("gh", "api", "--method", "POST", repo_path("actions/runners/registration-token"), "--jq", ".token")
    guest(vm, "sudo", "tee", "/root/ea-ci-token", data=token)
    del token
    guest(vm, "sudo", "/bin/bash", "/root/ea-ci-job.sh", "register", job["name"], vm, label)
    registered = matching_runners(vm, pilot_label)
    if (len(registered) != 1 or registered[0]["name"] != vm or registered[0]["busy"]
            or {listed["name"] for listed in registered[0]["labels"]} != {label}):
        raise RuntimeError("Runner registration did not have exactly the one approved label")
    runner_id = registered[0]["id"]
    # Last check before listening; a root-owned pre-job hook also enforces identity
    # inside the runner before checkout or candidate steps.
    prelisten_run = api(repo_path(f"actions/runs/{run['id']}"))
    prelisten_job = api(repo_path(f"actions/jobs/{job['id']}"))
    if prelisten_job.get("runner_id") or prelisten_job.get("runner_name"):
        raise RuntimeError("Queued job was claimed by an unexpected runner before listening")
    if (prelisten_job["id"] != job["id"] or prelisten_run["head_sha"] != run["head_sha"]
            or authorize(prelisten_run, prelisten_job, fail_on_workflow_mismatch=True) != expected):
        raise JobStaleError("Job changed after registration")
    guest(vm, "sudo", "systemd-run", "--unit=ea-ci-job", "--property=RuntimeMaxSec=30min",
          "--property=TimeoutStopSec=15s", "/bin/bash", "/root/ea-ci-job.sh", "run", job["name"], vm, label)
    deadline = time.monotonic() + 33 * 60
    while time.monotonic() < deadline:
        current = api(repo_path(f"actions/jobs/{job['id']}"))
        if current["status"] == "completed":
            if current.get("runner_name") != vm or current.get("runner_id") != runner_id:
                raise RuntimeError("Job completed on an unexpected runner")
            return current.get("conclusion"), runner_id
        unit = guest(vm, "sudo", "systemctl", "show", "ea-ci-job", "-p", "ActiveState", "--value").strip()
        if unit not in (b"active", b"activating"):
            # GitHub may finish recording a job just after the runner exits.
            time.sleep(10)
            current = api(repo_path(f"actions/jobs/{job['id']}"))
            if current["status"] == "completed" and current.get("runner_name") == vm and current.get("runner_id") == runner_id:
                return current.get("conclusion"), runner_id
            raise RuntimeError(f"Runner stopped before GitHub recorded completion: {unit.decode()}")
        time.sleep(15)
    raise TimeoutError("Runner exceeded its bounded lifetime")


RUNNER_OFFLINE_ATTEMPTS = 5
RUNNER_OFFLINE_DELAY = 3


def cleanup(vm, log):
    # Capture runner service logs privately, then delete only this controller's VM.
    try:
        log.write_bytes(guest(vm, "sudo", "journalctl", "-u", "ea-ci-job", "-u", "ea-ci-provision", "--no-pager"))
    except (subprocess.SubprocessError, OSError):
        pass
    names = command("limactl", "list", "-q").decode().split()
    if vm in names:
        try:
            command("limactl", "stop", "--force", vm, timeout=120)
        except subprocess.CalledProcessError:
            pass
        command("limactl", "delete", "--force", vm, timeout=120)
    if vm in command("limactl", "list", "-q").decode().split():
        raise RuntimeError("Temporary VM still listed after deletion")
    runners = []
    for attempt in range(RUNNER_OFFLINE_ATTEMPTS):
        runners = [r for r in pages(repo_path("actions/runners?per_page=100"), "runners") if r["name"] == vm]
        if not runners or all(not r["busy"] and r["status"] == "offline" for r in runners):
            break
        if attempt + 1 < RUNNER_OFFLINE_ATTEMPTS:
            time.sleep(RUNNER_OFFLINE_DELAY)
    for runner in runners:
        if runner["busy"] or runner["status"] != "offline":
            raise RuntimeError("Temporary runner still appears online or busy; inspect before continuing")
        command("gh", "api", "--method", "DELETE", repo_path(f"actions/runners/{runner['id']}"))
    if any(runner["name"] == vm for runner in pages(repo_path("actions/runners?per_page=100"), "runners")):
        raise RuntimeError("Temporary runner still listed after deletion")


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
        state["state"], state["runner_id"] = lifecycle(vm, run, job, record.with_suffix(".log"))
    except JobStaleError:
        state["state"] = "stale-before-run"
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
    if run.get("path") == INTEGRATION and state["state"] != "success":
        raise RuntimeError("Integration job did not succeed")
    return True


def integration_candidate(run_id, job_id, reviewed_head):
    """Admit one explicitly selected PR job from the reviewed snapshot commit."""
    run = api(repo_path(f"actions/runs/{run_id}"))
    job = api(repo_path(f"actions/jobs/{job_id}"))
    if (run.get("id") != run_id or job.get("id") != job_id or run.get("path") != INTEGRATION
            or run.get("head_sha") != reviewed_head
            or not authorize(run, job, fail_on_workflow_mismatch=True)):
        raise RuntimeError("Integration job is not eligible for this reviewed snapshot")
    return run, job


def candidates(run_id=None):
    if run_id:
        runs = [api(repo_path(f"actions/runs/{run_id}"))]
    else:
        runs = [run for status in ("queued", "in_progress")
                for run in pages(repo_path(f"actions/workflows/offline.yml/runs?status={status}&per_page=100"), "workflow_runs")]
    for run in sorted(runs, key=lambda run: run["created_at"]):
        if run["status"] == "completed" or run.get("path") != OFFLINE:
            continue
        for job in pages(repo_path(f"actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs?per_page=100"), "jobs"):
            if authorize(run, job):
                yield run, job


def check_kill_switch(*, pilot=False):
    """Return True if host STOP kill switch exists (file or symlink); fail closed on lstat error."""
    stop = STATE / "STOP"
    try:
        os.lstat(stop)
    except FileNotFoundError:
        return False
    except OSError:
        raise RuntimeError("Unable to verify kill-switch absence") from None
    if pilot:
        raise RuntimeError("Integration pilot stopped by STOP")
    return True


def verify_frozen_snapshot(*, require=False):
    """Verify MANIFEST.json integrity when running from a frozen snapshot or when required."""
    root = HERE.parent.parent
    manifest_path = root / "MANIFEST.json"
    if not manifest_path.exists() and not manifest_path.is_symlink():
        if require:
            raise RuntimeError("Snapshot MANIFEST.json is missing")
        return None
    import snapshot
    return snapshot.verify_snapshot(root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", type=int)
    parser.add_argument("--integration-job-id", type=int,
                        help="Pilot one dev integration job with --run-id and a verified snapshot")
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--verify-snapshot", action="store_true",
                        help="Require and verify MANIFEST.json frozen snapshot integrity before work")
    args = parser.parse_args()
    os.umask(0o077)
    pilot = args.integration_job_id is not None
    if pilot and (args.watch or not args.run_id or args.run_id < 1 or args.integration_job_id < 1):
        parser.error("--integration-job-id needs positive job and run IDs and cannot watch")
    manifest = verify_frozen_snapshot(require=args.verify_snapshot or pilot)
    if STATE.is_symlink():
        raise RuntimeError("Local controller state must not be a symlink")
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    if STATE.stat().st_mode & 0o077:
        raise RuntimeError("Local controller state must be private")
    if check_kill_switch(pilot=pilot):
        print("Controller halted cleanly by kill switch: STOP", flush=True)
        return
    with (STATE / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if check_kill_switch(pilot=pilot):
            print("Controller halted cleanly by kill switch: STOP", flush=True)
            return
        trusted_repo()
        stale = [p for p in STATE.glob("*.json") if json.loads(p.read_text())["state"] in {"started", "cleanup-error"}]
        if stale:
            raise RuntimeError("An interrupted runner needs cleanup before starting another job")
        if pilot:
            run, job = integration_candidate(args.run_id, args.integration_job_id, manifest["commit_sha"])
            check_kill_switch(pilot=True)
            if not run_job(run, job):
                raise RuntimeError("Integration pilot already attempted")
            return
        while True:
            if check_kill_switch():
                print("Controller halted cleanly by kill switch: STOP", flush=True)
                return
            for run, job in candidates(args.run_id):
                if check_kill_switch():
                    print("Controller halted cleanly by kill switch: STOP", flush=True)
                    return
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
