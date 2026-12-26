# Single Serialized `dev` Merge Coordinator & Trusted-Workflow Gate

> [!CAUTION]
> **Status: BLOCKED FOR LIVE EXECUTION — NOT PROOF OF PRODUCTION READINESS.**
>
> Live merge execution remains blocked behind three unresolved gates:
> 1. **Step 0 cross-boundary isolation & live Reviewer GitHub App installation:**
>    Required to isolate credentials/provenance from same-OS-user or
>    shared-`@tyree88` builders and supply a real, verified
>    `(reviewer_bot_id, reviewer_bot_login)` (every CLI and library path fails
>    closed without a complete, valid non-owner bot identity).
> 2. **UNRESOLVED atomic target/base enforcement (pre-`PUT` TOCTOU race):**
>    Last-moment rereads of `heads/dev`, `pulls/{n}`, and `STOP` **reduce but do
>    not eliminate** the race between check and `PUT /pulls/{n}/merge`. GitHub's
>    merge API atomically checks only head `sha` — NOT `base.ref`, `base.sha`,
>    or host-local `STOP`. Treat atomic protection against landing on `main` or
>    a changed `dev` base as **unresolved** until a verified platform permission
>    or branch gate prevents the merge actor from landing on `main` or a changed
>    base between check and `PUT`.
> 3. **Separate human review of ruleset hardening (`30180626` on `dev` and
>    `30180627` on `main`).**

`merge_coordinator.py` enforces `AGENTS.md` merge-time ownership, freshness,
and **trusted workflow execution provenance** for PRs targeting `dev`. It
refuses any PR targeting `main` (atomic exclusion on a post-recheck retarget
race remains **unresolved** pending a verified platform gate; `main` remains
maintainer-only per `AGENTS.md` Rule 4).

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

1. **Pre-`PUT` `dev`-target, freshness, draft, and kill-switch rechecks
   (race-narrowing only — NOT atomic):** Refuses any PR whose `base.ref != "dev"`.
   Re-checks `pulls/{n}` after `pulls/files` pagination (`pr_after`), and right
   before recording `"merging"` and sending `PUT /pulls/{n}/merge` re-checks
   `STOP`, live `heads/dev`, `pulls/{n}` (`number`, `state == "open"`,
   `draft is False`, `mergeable is True`, `mergeable_state == "clean"`,
   `user.id == OWNER_ID`, `base.ref == "dev"`, `base.sha == dev_sha`,
   `base.repo.id == head.repo.id == REPO_ID`, `head.sha == head_sha`,
   `merge_commit_sha`), and `STOP` a final time after those network reads.
   **Boundary:** These checks catch pre-dispatch retargets, draft/state flips,
   base advances, and kill-switch creation with 0 `PUT`s and 0 `"merging"`
   records, but **cannot** prevent a race occurring after the final reread and
   before `PUT /merge` is processed on GitHub (see TOCTOU section below).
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
3. **Host kill switch & serialization (pre-dispatch gate only):** Any file or
   symlink at `<state_dir>/STOP` (or `--kill-switch`) halts before any API call,
   under the host lock, before the final rereads, and immediately after
   `pr_final` right before recording `"merging"` and sending `PUT /merge`. Once
   `PUT /merge` is dispatched on the wire, `STOP` cannot recall the in-flight
   HTTP request; it halts all subsequent invocations with 0 API calls. Acquires
   `fcntl.flock(LOCK_EX | LOCK_NB)` on a private `0700` state directory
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
5. **Strict state log, fail-closed U10 error classification & uncertain-merge fence:**
   Appends `fsync`-backed JSONL records with validated timestamps and a strict
   state allowlist (`dry-run-eligible`, `merging`, `merged`, `merge-error`,
   `uncertain`, `reconciled`).
   - **Fail-closed merge error classification (U10):** Every non-200 merge
     response (including `405`, `409`, `422`, `403`, `5xx`) and any malformed
     `200` response defaults to fencing `"uncertain"`—preserving bounded,
     credential-scrubbed diagnostics (`http_status`, `error_class`,
     `uncertainty_reason`, redacted `error_message`, allowlisted
     `github_request_id`, and safe `post_error_base_ref`). A `405` or `409` is
     recorded as non-fencing `"merge-error"` (still blocking blind retries on
     the same `(pr, head, dev)` tuple) **only** when BOTH: (a) the bounded
     JSON body has an exact allowlisted canonical benign message (no `422`, no
     structured `errors` array, no ruleset/update/in-progress wording, no
     redacted secret), AND (b) read-only post-error corroboration (`GET /pulls/{n}`
     + `GET /git/ref/heads/dev`) proves the PR is still open, unmerged
     (`merged: false`, `merged_at: null`), targeting `dev` on `REPO_ID`, and
     matches the exact claimed drift/conflict (`head.sha` changed, `dev`
     advanced, `draft: true`, or `mergeable: false` + `mergeable_state: "dirty"`).
   - Any unknown/corrupted record or unresolved `merging`/`uncertain` record
     fences **all** subsequent runs (same PR retry or any other PR, dry-run or
     execute, 0 API calls) until an operator appends an explicit reconciliation
     record:
   ```json
   {"dev_sha": "<40-hex>", "head_sha": "<40-hex>", "pr_number": 336, "state": "reconciled", "timestamp": 1700000000}
   ```
6. **Dry-run by default & U9 ephemeral credential boundary (`U9-TOKEN-LIFECYCLE.md`):**
   Defaults to read-only `ReadOnlyGhClient` (`gh api --method GET --`). Ambient
   static `EA_MERGE_TOKEN` is **prohibited** on the CLI. `--execute` requires
   short-lived two-phase `dev-merge[bot]` App credentials (`--merge-app-id`,
   `--merge-installation-id`, `--merge-key-spec`, `--reviewer-app-id` inside a
   Step 0 external isolation boundary): Phase 1 mints a single-repo read-only token and revokes
   it (`204`) before Phase 2; Phase 2 mints a single-repo narrow write token
   (`contents: write`, `pull_requests: read`, `metadata: read`; hypothesis
   `U9-H1` requires disposable-sandbox live proof) and revokes it (`204`)
   before recording terminal `"merged"` or `"merge-error"` (revocation failure
   fences `"uncertain"`). **Credential rule (P16):** `dev-merge[bot]` must
   never hold admin bypass or permission to merge into `main`.

## Pre-`PUT` TOCTOU Race Analysis & Trusted Boundary (UNRESOLVED)

GitHub's `PUT /repos/{owner}/{repo}/pulls/{pull_number}/merge` request body
accepts `{"sha": "<head_sha>", "merge_method": "merge"}`. It provides an atomic
server-side guard for **`head_sha` only** — **not** for `base.ref`, `base.sha`,
or a host-local kill switch. Analogous to `P06`/`P07` (where a sent write can
outlive revocation unless the authoritative store enforces a server-side commit
gate), client-side rereads narrow the race window but cannot close it.

| Mutation between final reread (`pr_final` / `STOP`) and `PUT /merge` | What the coordinator can enforce | What GitHub enforces today (verified read-only) | Status |
| --- | --- | --- | --- |
| **PR retargeted `dev` -> `main` (or another branch)** | Caught if before `pr_final` (0 `PUT`s). **Cannot block** once `PUT` is dispatched. | `main` ruleset `30180627` has `required_approving_review_count: 0`, `dismiss_stale_reviews_on_push: false`, `strict_required_status_checks_policy: false`, and no verified actor restriction separating an automated merge actor from `@tyree88`. If `main`'s 8 checks pass on `head_sha`, a `repo`-write actor can land on `main`. | **UNRESOLVED (Blocker)** — requires a verified platform permission or branch gate blocking the merge actor on `main`. |
| **Base branch `dev` advances (`dev_sha` -> `dev_sha_2`)** | Caught if before `live_dev`/`pr_final` (0 `PUT`s). **Cannot block** once `PUT` is dispatched (`PUT` has no `base_sha` CAS field). | `dev` ruleset `30180626` currently has `strict_required_status_checks_policy: false` (*up-to-date before merging* unchecked), so GitHub can merge onto `dev_sha_2` without re-testing unless a git conflict returns 409. | **UNRESOLVED (Blocker)** — requires verified server-side strict up-to-date enforcement (or merge queue) on `dev`. |
| **PR converted to `draft` / closed / non-clean** | Caught if before `pr_final` (0 `PUT`s, 0 `"merging"` records). | GitHub rejects draft/closed/conflicting PRs at `PUT` time (only canonical benign `405`/`409` messages corroborated on `dev` as open & unmerged record `"merge-error"` and block blind retry; all `422`, missing/malformed/ambiguous `405`/`409`, ruleset blocks, and uncorroborated or retargeted post-error states fence `"uncertain"`). Non-required check degradation (`unstable`) is not blocked by GitHub unless required in `30180626`. | **Partially guarded** by GitHub 405/409 for draft/closed; non-clean state depends on active ruleset checks; coordinator fails closed on ambiguity. |
| **Host kill switch (`STOP` / `--kill-switch`) created** | Caught at 4 pre-dispatch points (pre-lock, post-lock, pre-final-GETs, post-`pr_final`) with 0 `PUT`s. **Cannot recall** an already-dispatched HTTP `PUT`; halts all subsequent runs with 0 API calls. | GitHub cannot see host-local `STOP`. | **Pre-dispatch only** (inherent remote-HTTP boundary; see `P07`). |
| **Platform gate denies `PUT` with HTTP `403`, `422`, or ruleset/update `405`/`409` (or `5xx`/timeout)** | Records `"uncertain"` (with bounded redacted diagnostics: `http_status`, `error_class`, `uncertainty_reason`, safe `github_request_id`, redacted `error_message`) and **fences all subsequent coordinator runs** until operator investigation & explicit reconciliation. | Requires verified live platform gate returning `403`/`405`/`422` on unauthorized target/base. | **Fail-closed coordinator handling (U10 closed locally)**; platform gate itself remains **UNRESOLVED**. |

### Trusted Boundary Summary
- **Inside what `merge_coordinator.py` enforces locally (covered by isolated tests):**
  single-host cooperative serialization (`flock`), mandatory non-owner Reviewer
  App bot identity (`reviewer_bot_id` + `reviewer_bot_login`), immutable
  `offline.yml` byte/blob & Actions run/job/runner provenance verification,
  pre-dispatch window narrowing across 3 PR reads + 4 kill-switch checks, and
  `fsync`-backed `"merging"` / `"uncertain"` fencing.
- **Outside the coordinator's trust boundary (remains UNRESOLVED / BLOCKED):**
  1. **Atomic target (`main` exclusion) & base-SHA enforcement** between check
     and `PUT` — requires a **live-verified** platform permission or branch gate
     preventing the merge actor from landing on `main` or a changed base (do not
     assume a GitHub personal-repo permission or ruleset feature enforces this
     until empirically proven with a negative control).
  2. **Same-OS-user / shared-`@tyree88` isolation (Step 0 blocker)** — matches
     PR #335 (`B-ISO-1`–`B-ISO-3`).
  3. **In-flight HTTP cancellation** — host `STOP` cannot abort an in-flight
     `PUT /merge`.

## Precise Trust Assumptions & Remaining Gaps

- **Gap 1 — Test/code weakening outside `.github/workflows/`:** Even when
  `.github/workflows/offline.yml` is byte-identical to `dev` and ran on the
  ephemeral local-CI VM, `offline.yml` executes test code, scripts, and build
  configs from the PR checkout (`tests/`, `rust/guards.py`, `rust/package.sh`,
  `examples/postgres/run.sh`, `examples/example-app/`). Workflow provenance
  cannot detect deleted test assertions inside product/test code; that still
  depends on independent code review.
- **Gap 2 — Same-OS-user / shared-GitHub-account blocker (matches PR #335):**
  `0700`/`0600` host state, `--trusted-snapshot`, `--local-ci-state`, local
  `dev-merge[bot]` App keys (`--merge-key-spec`), and `comment.user.id == OWNER_ID`
  enforce cooperative verification only while builders run as the same OS user
  or share `@tyree88`'s `gh` token (`repo`, `workflow`). Unattended `--execute`
  is blocked behind the same Step 0 cross-boundary isolation gate as PR #335.
- **Gap 3 — GitHub rulesets cannot pin workflow paths/digests natively, and
  point-in-time ruleset settings (observed read-only in GitHub UI at
  2026-12-26 02:17 UTC — NOT live enforcement tests) do not enforce freshness,
  distinct reviewers, scanner gating, or atomic `main` exclusion:**
  - `dev` ruleset `30180626`: active, bypass empty, PR required, approvals `0`,
    up-to-date-before-merge unchecked (`strict_required_status_checks_policy: false`),
    5 CI contexts sourced to GitHub Actions (`15368`), and `agent-review` = `Any source`.
    Because GitHub rulesets cannot pin a check context to
    `.github/workflows/offline.yml` bytes, repository-wide workflow provenance
    enforcement requires routing merge authority exclusively through an isolated
    coordinator/App OR requiring a pinned status from an isolated gate App that
    runs this provenance check.
  - `main` ruleset `30180627`: active, bypass empty, PR required, approvals `0`,
    stale-dismissal unchecked, up-to-date-before-merge unchecked, 8 Actions
    checks (5 offline + `release-source`/`release-docker`/`release-spire`),
    **`code-scanning-results` unchecked**, and **zero `security-quality.yml` or
    `agent-review` contexts**, making human release authorization on `main`
    procedural only (`AGENTS.md` Rule 4).
  - **Platform-boundary & release-gate requirement:** UI/API settings checks are
    point-in-time observations only, not enforcement tests. Any future approved
    change to `30180626` or `30180627` must be followed by live enforcement
    negative controls (e.g., non-App `agent-review` rejected, stale-base merge
    rejected, automated merge actor rejected on `main`). On a personal repo
    (`tyree88/ephemeral-agents`), enforcing `approvals >= 1` + stale dismissal
    on `main` also requires separating release-PR authorship from `@tyree88`
    (since an author cannot approve their own PR) or verifying a platform
    actor/branch restriction live; and enabling `code-scanning-results` alone
    does not gate `security-quality.yml` unless SARIF uploads are emitted and
    verified (distinct from requiring the 4 Actions scanner check contexts).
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
python3 -W error -m unittest discover -s tools/software_factory -p 'test_merge_*.py' -v
```
