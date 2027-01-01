# Local dev CI

The five existing required suites in `offline.yml` use a local ephemeral Linux ARM64 runner for the owner's own pull requests into `dev` and pushes to `dev`. Pull requests from forks or other people, and main, still use GitHub-hosted runners, and `release.yml` is unchanged. A missing runner leaves a job queued; it never fabricates or bypasses a required check.

## Dev integration pilot

Only an explicitly selected `dev-docker` or `dev-spire` job from a PR into `dev` can use this pilot. The watcher and `--run-id` alone still serve only `offline.yml`. Before any live attempt, independently review and verify a frozen snapshot of the exact PR head against Git, confirm the current base and merge parents, and agree on one operator across all hosts. The local lock and duplicate label checks cannot reserve the job across hosts.

After separate authorization, use `--run-id RUN_ID --integration-job-id JOB_ID --verify-snapshot` on that snapshot for one queued job. Never combine it with `--watch`. Each attempt uses a fresh guest with rootless Docker. SPIRE also needs Buildx. Verify GitHub's actual runner, checkout, both engine results and cleanup before considering the next job. These jobs are experimental. Do not require them until execution and ongoing capacity are verified.

## Controller boundary

Run `python3 tools/local_ci/controller.py --watch` on the maintainer's Mac from a **reviewed, frozen checkout**, outside iCloud. It requires Python 3.12, GitHub CLI with the maintainer's existing repo administration access, Lima 2.0+ with VZ, and enough space for one isolated 4-CPU/8-GiB VM. It uses the existing login on the Mac, never sends that login to the guest. No project dependencies, data migrations or application changes. A single instance owns the private local state directory and polls for authorized queued jobs. Use `--run-id RUN_ID` for a bounded validation of one workflow run. It refuses other repositories, actors, events, main, stale PR heads/bases and unmatched labels, and workflow bytes that differ from the reviewed controller snapshot. An authorized workflow change requires a new review and an operator update of that snapshot.

Each VM is fresh, with no host mounts, forwarded SSH agent, host Docker socket or long-lived credentials. Its runner operates as non-root, with private-network egress blocked and ephemeral registration scoped to one unique run/attempt/job label. PostgreSQL and the two pilot jobs use guest rootless Docker. Provisioning uses the pinned Ubuntu image, runner and Rust versions. A failed or interrupted attempt is recorded and never automatically retried. The controller collects logs and destroys the guest and runner registration; cleanup failures stop the queue. Inspect the exact run, fix the cause and explicitly request a new attempt. A stopped or sleeping Mac means jobs wait.

## Public repository

The repository is public, so a fork can edit its workflow and request the label of a waiting local runner. GitHub may then assign that job to the guest. The root-owned pre-job hook compares the repository, actor, run, attempt, job and commit with the approved ones. On a mismatch it kills the runner processes, because a failed hook alone still lets steps with `always()` or `failure()` run. The controller then stops and needs an inspection. The guest holds no host login, no host files and no private-network access. Keep **Settings > Actions > General > Require approval for all external contributors** on, so such a job does not start without the maintainer. No real fork run has tested this.

The local machines are ARM64. A change into `dev` therefore gets no Linux x64 run until its release pull request into `main`, which uses GitHub's machines.

## Runtime identity (local pilot finding)

The actions/setup-python release binary for 3.12.16 contains an absolute loader path under `/opt/hostedtoolcache/Python/3.12.16/arm64/lib`. The former local cache under the runner home allowed subprocesses that strip the environment to load Ubuntu's 3.12.3 library instead. On a fresh ARM64 guest, the actual Python SDK worker segfaulted on both malformed-frame cases 10/10 each; the same binary and source passed 20/20 with the correct library. The official cache path fixes this without changing application code, tests or restricted subprocess environments. Each local workflow job now checks the interpreter and linker in an empty environment before the original suite.

## Acceptance and rollback

Run the controller policy tests: `python3 -m unittest discover -s tools/local_ci -v`. Unit tests are not delivery proof. On the routing PR, confirm all five original required jobs executed on different disposable local runners, exact checkout SHA, full results, zero remaining VMs/registrations, and independent review of the workflow changes. Compare main workflow routing with the preceding commit; do not run a release or change branch rules. After merge, repeat the five jobs on the dev push. If the controller is unavailable, leave checks queued; a reviewed revert of the routing commit is the rollback, subject to hosted quota availability.

## Current-base and ownership scope

For PR jobs, the run association and PR API base SHAs must match the freshly fetched
dev ref. The GitHub compare response for the exact dev and head SHAs must show
dev as the merge base with an ahead or identical status. The checkout commit
must also have exactly those dev and head SHAs as ordered parents. Missing or unavailable
evidence does not authorize the job. Authorization is repeated before registration
and before the runner listens. This is routing protection, not a merge gate: dev
can advance after the last read. Merge-time freshness still needs independent enforcement.

The local flock serializes cooperating controllers using the same state directory for this user on this host. It does not coordinate other users, hosts, alternative harnesses or merge writers. Do not enable unattended merging until exclusive repository-level authority and fresh merge-time checks are independently verified.

## Provisioning download retries

The explicit curl downloads in provisioning retry only curl's transient
conditions, including connection refusal, at most three times. Each transfer
has a 15-second connection timeout and a 180-second attempt timeout; no
retry starts after 600 seconds. The overall provisioning service also has a
runtime limit. Curl ignores per-user configuration. Existing integrity
checks remain outside the retry: a mismatch fails provisioning.

This does not retry apt, rustup's own downloads, workflow steps, or product
tests, and does not prove live recovery or cleanup. A failed job attempt is
still recorded and requires investigation before a new attempt.

## Cleanup postconditions

After deleting the named VM and any matching offline runner, the controller
re-queries Lima and GitHub for that name (verifying VM absence before runner
deletion). A remaining entry or a failed lookup records `cleanup-error` and
stops the controller. An online or busy runner is not deleted. If a queued job
loses eligibility before registration or listening without being claimed by an
unexpected runner or diverging in workflow contents, cleanup still runs and the
record is written as `stale-before-run` so `--watch` can continue serving fresh
runs; unexpected runner claims and workflow mismatches still halt the controller.
This is an inventory check, not proof of disk erasure, credential revocation, or
removal of renamed or untracked resources. Interrupted records still require
investigation; unattended crash recovery and real-run cleanup remain unproven.
Review and freeze the controller snapshot before deployment.

## Immutable snapshots and graceful `STOP` drain

Freeze and independently verify an exact reviewed commit outside the git
workspace before running a live watcher:

```sh
python3 tools/local_ci/snapshot.py freeze --repo . --commit <40-hex-sha> --dest ~/.local/lib/ea-local-ci/trusted-<sha>
python3 tools/local_ci/snapshot.py verify ~/.local/lib/ea-local-ci/trusted-<sha> --expected-commit <40-hex-sha> --repo .
python3 -u ~/.local/lib/ea-local-ci/trusted-<sha>/tools/local_ci/controller.py --watch --verify-snapshot
```

When `MANIFEST.json` is present at the snapshot root (or `--verify-snapshot` is
passed), `controller.py` verifies `0500`/`0400` permissions, zero symlinks,
exact file set, and SHA-256 digests of the six pinned runtime files under
`tools/local_ci/` (`controller.py`, `snapshot.py`, `provision.sh`,
`guest-job.sh`, `prejob.sh`, `lima.yaml`) plus `.github/workflows/offline.yml`,
`.github/workflows/dev-integration.yml` and `.github/check-suite.sh`
on startup. To drain a running `--watch`
controller cleanly between jobs without leaving a `started` record, create
`~/.local/share/ea-local-ci/STOP` (`touch ~/.local/share/ea-local-ci/STOP`).
Note: on a single OS user, `0500`/`0400` snapshots prevent accidental drift and
mixed checkouts, not tampering by another process running as the same OS user.
