# Single Serialized `dev` Merge Coordinator & Trusted-Workflow Gate

> [!CAUTION]
> **Status: BLOCKED FOR LIVE EXECUTION — NOT PROOF OF PRODUCTION READINESS.**
>
> Live merge execution remains blocked behind: (1) Step 0 cross-boundary
> isolation and live Reviewer GitHub App installation (required to supply a
> real, verified `(reviewer_bot_id, reviewer_bot_login)` — every executable and
> library path now refuses omitted, partial, owner, or invalid identities fail
> closed), and (2) separate human review of `dev` ruleset `30180626` hardening.

`merge_coordinator.py` enforces `AGENTS.md` merge-time ownership, freshness,
and **trusted workflow execution provenance** for PRs targeting `dev`. It
**never** merges into `main` (which remains maintainer-only per `AGENTS.md`
Rule 4).

## Why GitHub Actions Source Pinning Alone Is Not Enough

Pinning required status checks to `GitHub Actions` (`integration_id: 15368`) in
a GitHub ruleset proves only that GitHub Actions reported a check with that
context name — **not** that trusted workflow content ran:
- A PR can edit `.github/workflows/offline.yml` to replace tests with `echo ok`
  or change `runs-on` to `ubuntu-latest` while keeping the exact same 5 job names.
- A PR can delete `.github/workflows/offline.yml` and add a shadow workflow
  (`.github/workflows/spoof.yml`) emitting the same 5 check names (`app.id == 15368`).
- A PR can leave `offline.yml` unchanged and add a shadow workflow emitting a
  colliding check name (e.g., `acceptance = success`) in a separate `check_suite`.

## Enforced invariants

1. **Hard `dev`-only boundary (including pre-`PUT` recheck):** Refuses any PR
   whose `base.ref != "dev"`. Immediately before recording `"merging"` and
   sending `PUT /pulls/{n}/merge`, re-checks `<state_dir>/STOP` (`dir_fd`),
   re-reads live `heads/dev`, and re-reads `pulls/{n}` to confirm `base.ref == "dev"`,
   `base.sha == dev_sha`, `head.sha == head_sha`, `state == "open"`,
   `draft is False`, `mergeable is True`, `mergeable_state == "clean"`
   (intentionally rejecting `"unknown"` and `"unstable"`), and unchanged
   `merge_commit_sha`.
2. **Fail-closed trusted-workflow & Actions run/job/runner provenance gate:**
   - Fetches exact `.github/workflows/offline.yml` blob bytes at `dev_sha`,
     `head_sha`, and `merge_commit_sha`, cross-checked against all three
     immutable recursive Git Trees (refusing missing, renamed, symlinked, or
     divergent test-merge workflow entries).
   - **Fails closed by default** if `offline.yml` differs from live `dev`; an
     intentional `offline.yml` change requires BOTH an explicit pinned digest
     (`--trusted-snapshot <frozen_dir>` or `--approved-workflow-sha256 <64-hex>`)
     AND a verified workflow review comment naming `head_sha`, every changed
     workflow path, and an explicit non-weakening attestation.
   - Traces all 5 required check runs (`acceptance`, `rust-decisions`,
     `rust-python-binding`, `postgres`, `playground`) from
     `commits/{head_sha}/check-runs` -> `actions/jobs/{id}` ->
     `actions/runs/{run_id}` -> `actions/runs/{run_id}/attempts/{attempt}/jobs`:
     - All 5 must belong to a **single `check_suite.id` (matching
       `wf_run.check_suite_id`) and single `(run_id, run_attempt)`** on **5
       distinct disposable runners**. *(Operational note: GitHub's partial
       "Re-run failed jobs" mixing attempt 1 and attempt 2, or reopening a PR
       on the same `head_sha` creating a second `check_suite`, intentionally
       fails closed until one clean full attempt succeeds.)*
     - **Any** competing or shadow check run emitting one of the 5 required
       context names from another `check_suite.id` or non-Actions app fails closed.
     - Parent workflow run must have `path == ".github/workflows/offline.yml"`,
       `event == "pull_request"`, `status == "completed"`, `conclusion == "success"`,
       `repository.id == head_repository.id == REPO_ID`,
       `actor.id == triggering_actor.id == OWNER_ID`, and `pull_requests`
       matching `pr_number`, live `dev_sha`, and `head_sha`.
     - Every job must have `labels == ["ea-dev-<run_id>-<attempt>-<name>"]` and
       `runner_name` matching `^ea-dev-<run_id>-<attempt>-[0-9a-f]{8}$`
       (rejecting `ubuntu-latest` runner escapes).
   - Optional `--local-ci-state <0700_dir>` cross-checks local controller
     receipt JSON files (`state == "success"`, exact `run`, `attempt`, `job`,
     `head`, `name`, `vm`, `runner_id`).
3. **Host kill switch & serialization:** Any file or symlink at `<state_dir>/STOP`
   (or `--kill-switch`) halts before any API call and again before `PUT /merge`.
   Acquires `fcntl.flock(LOCK_EX | LOCK_NB)` on a private `0700` state directory
   (`~/.local/share/ea-merge-coordinator`, `O_DIRECTORY | O_NOFOLLOW`, no
   ancestor symlinks, single-link `0600` `lock` and `merges.jsonl`).
4. **Mandatory trusted Reviewer App bot identity & workflow-tree audit:**
   **Unconditionally** requires BOTH `--reviewer-bot-id` (positive non-owner
   integer) AND `--reviewer-bot-login` (strict `<slug>[bot]`) on every CLI,
   `coordinate_merge()`, and `verify_merge_candidate()` path — omitted, partial,
   human/owner, or wrong identities fail closed before any merge request.
   Verifies newest `agent-review=success` from `/commits/{sha}/statuses` has
   `creator.type == "Bot"`, exact `creator.id == reviewer_bot_id`, and exact
   `creator.login == reviewer_bot_login`, and audits all `.github/workflows/`
   changes across `pulls/files` and the Git Trees of `dev`, `head`, and
   `merge_commit_sha`.
5. **Strict state log, deduplication & uncertain-merge fence:** Appends
   `fsync`-backed JSONL records with validated timestamps and a strict state
   allowlist (`dry-run-eligible`, `merging`, `merged`, `merge-error`,
   `uncertain`, `reconciled`). Any unknown/corrupted record or unresolved
   `merging`/`uncertain` record fences all subsequent runs until an operator
   appends an explicit reconciliation record:
   ```json
   {"dev_sha": "<40-hex>", "head_sha": "<40-hex>", "pr_number": 336, "state": "reconciled", "timestamp": 1700000000}
   ```
6. **Dry-run by default & credential boundary:** Defaults to read-only
   `ReadOnlyGhClient` (`gh api --method GET --`). `--execute` requires
   `EA_MERGE_TOKEN` via `GitHubHttpsClient` (no proxies/redirects, pinned HTTPS
   origin, redacted errors). **Credential rule (P16):** `EA_MERGE_TOKEN` must
   never hold permission to merge into `main`.

## Precise Trust Assumptions & Remaining Gaps

- **Gap 1 — Test/code weakening outside `.github/workflows/`:** Even when
  `.github/workflows/offline.yml` is byte-identical to `dev` and ran on the
  ephemeral local-CI VM, `offline.yml` executes test code, scripts, and build
  configs from the PR checkout (`tests/`, `rust/guards.py`, `rust/package.sh`,
  `examples/postgres/run.sh`, `examples/example-app/`). Workflow provenance
  cannot detect deleted test assertions inside product/test code; that still
  depends on independent code review.
- **Gap 2 — Same-OS-user / shared-GitHub-account blocker (matches PR #335):**
  `0700`/`0600` host state, `--trusted-snapshot`, `--local-ci-state`,
  `EA_MERGE_TOKEN`, and `comment.user.id == OWNER_ID` enforce cooperative
  verification only while builders run as the same OS user or share `@tyree88`'s
  `gh` token (`repo`, `workflow`). Unattended `--execute` is blocked behind the
  same Step 0 cross-boundary isolation gate as PR #335.
- **Gap 3 — GitHub rulesets cannot pin workflow paths/digests natively, and live
  rulesets do not yet enforce freshness or distinct reviewers:**
  - Live `dev` ruleset `30180626` currently has `required_approving_review_count: 0`,
    `strict_required_status_checks_policy: false`, 5 Actions-pinned CI contexts
    (`15368`), and `agent-review` = `Any source`. Because GitHub rulesets cannot
    pin a check context to `.github/workflows/offline.yml` bytes, repository-wide
    enforcement requires routing merge authority exclusively through an isolated
    coordinator/App OR requiring a pinned status from an isolated gate App that
    runs this provenance check.
  - Live `main` ruleset `30180627` currently has `required_approving_review_count: 0`,
    `dismiss_stale_reviews_on_push: false`, `strict_required_status_checks_policy: false`,
    8 Actions checks (5 offline + `release-source`/`docker`/`spire`), and **zero
    security scanner or `agent-review` contexts**, making human release
    authorization on `main` procedural only (`AGENTS.md` Rule 4).
- **Gap 4 — GitHub API & third-party runtime dependencies:** The gate trusts
  GitHub's REST API responses for `actions/runs`, `actions/jobs`, `contents`,
  and `git/trees` (partially cross-checked by `--local-ci-state` for local CI
  runs), and `offline.yml` still fetches pinned third-party Actions/packages
  (`kubernetes==29.0.0`, `npm ci`, Playwright Chromium, container images) whose
  integrity is outside the workflow YAML digest alone.
- **Gap 5 — Security scanner workflows (`security-quality.yml`) are not yet
  required checks:** Changes to `security-quality.yml` trigger the `.github/workflows/`
  tree audit, but scanner execution itself is currently blocked on hosted
  runners by billing/spending limits and not required by `30180626`/`30180627`.

## Verification

```sh
python3 -W error -m unittest discover -s tools/software_factory -p test_merge_coordinator.py -v
```
