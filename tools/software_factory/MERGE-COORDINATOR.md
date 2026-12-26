# Single Serialized `dev` Merge Coordinator

`merge_coordinator.py` enforces `AGENTS.md` merge-time ownership and freshness
for PRs targeting `dev`. It **never** merges into `main` (which remains
maintainer-only per `AGENTS.md` Rule 4).

## Enforced invariants

1. **Hard `dev`-only boundary (including pre-`PUT` recheck):** Refuses any PR
   whose `base.ref != "dev"`. Immediately before recording `"merging"` and
   sending `PUT /pulls/{n}/merge`, re-checks `<state_dir>/STOP` (`dir_fd`),
   re-reads live `heads/dev`, and re-reads `pulls/{n}` to confirm `base.ref == "dev"`,
   `base.sha == dev_sha`, `head.sha == head_sha`, `state == "open"`,
   `draft is False`, `mergeable is True`, `mergeable_state == "clean"`
   (intentionally rejecting `"unknown"` and `"unstable"`), and unchanged
   `merge_commit_sha`.
2. **Host kill switch:** Any file or symlink at `<state_dir>/STOP` (or
   `--kill-switch`) halts immediately before any GitHub API call and again
   immediately before `PUT /merge`.
3. **Host serialization:** Acquires `fcntl.flock(LOCK_EX | LOCK_NB)` on a
   private `0700` state directory (`~/.local/share/ea-merge-coordinator`,
   distinct from `~/.local/share/ea-local-ci` and `~/.local/share/ea-reviewer-publisher`)
   opened with `O_DIRECTORY | O_NOFOLLOW` (no ancestor symlinks; single-link
   `0600` regular `lock` and `merges.jsonl`).
4. **Live merge-time freshness, checks & workflow audit:** Verifies repo
   identity/visibility, open non-draft clean PR, exact `head_sha`, fresh live
   `dev` base, strictly `ahead` compare with `merge_base == dev`, `[dev, head]`
   test-merge parents, all 5 required GitHub Actions checks (`app.id == 15368`,
   matching `head_sha`, newest check run per name `completed/success`), newest
   `agent-review=success` commit status from `/commits/{sha}/statuses` (with
   optional pinned `--reviewer-bot-id` / `--reviewer-bot-login` enforcing
   `creator.type == "Bot"`), and immutable Git Tree workflow-change review
   comment verification (requiring exact `html_url`, `head_sha`, every changed
   workflow path, an explicit non-weakening attestation, and consistency with
   `agent-review`'s `target_url` when set).
5. **Strict state log, deduplication & uncertain-merge fence:** Appends
   `fsync`-backed JSONL records with validated timestamps and a strict state
   allowlist (`dry-run-eligible`, `merging`, `merged`, `merge-error`,
   `uncertain`, `reconciled`). Any unknown/corrupted record or unresolved
   `merging`/`uncertain` record fences all subsequent runs until an operator
   appends an explicit reconciliation record with exact `(pr_number, head_sha, dev_sha)`:
   ```json
   {"dev_sha": "<40-hex>", "head_sha": "<40-hex>", "pr_number": 336, "state": "reconciled", "timestamp": 1700000000}
   ```
   Duplicate `(pr, head, dev)` retries after `merged` or `merge-error` are refused.
6. **Dry-run by default & credential boundary:** Defaults to read-only
   `ReadOnlyGhClient` (`gh api --method GET --`). `--execute` requires
   `EA_MERGE_TOKEN` via `GitHubHttpsClient` (no proxies, no redirects, pinned
   HTTPS origin, redacted errors). **Credential rule (P16):** `EA_MERGE_TOKEN`
   must hold only the minimum merge permission needed for `dev` and must
   **never** hold `main`-branch bypass privileges, because GitHub's
   `PUT /pulls/{n}/merge` API cannot atomically assert `base.ref`.

## Known limits & trust-boundary prerequisite

- **Same-OS-user / shared-GitHub-account blocker (matches PR #335):**
  `0700`/`0600` host state (`lock`, `merges.jsonl`, `STOP`), `EA_MERGE_TOKEN`,
  and `comment.user.id == OWNER_ID` enforce cooperative serialization and
  accidental-error prevention only; they do **not** isolate the merge
  coordinator from an untrusted builder running as the same OS user or sharing
  `@tyree88`'s `gh` token (`repo`, `workflow`). Unattended `--execute` requires
  the same real principal/VM/remote isolation boundary as PR #335's Step 0 gate
  before granting any automated merge credential.
- **Live `dev` ruleset `30180626` baseline (distinct reviewer & merge-time freshness UNPROVEN):**
  Read-only inspection of ruleset `30180626` confirms `required_approving_review_count: 0`,
  `strict_required_status_checks_policy: false` (up-to-date before merging
  unchecked), five CI contexts pinned to GitHub Actions (`integration_id: 15368`),
  and `agent-review` set to `Any source` (no `integration_id`). Host-local
  `flock` only serializes cooperating coordinators on one host; **both distinct
  reviewer enforcement and repository-wide merge-time freshness remain UNPROVEN**
  until the isolated publisher boundary (PR #335 Step 0 + live App proofs) is
  proven and a concrete ruleset `30180626` change (`strict_required_status_checks_policy: true`
  and `agent-review` `integration_id` pinning) is separately reviewed and applied.
- **Live `main` ruleset `30180627` baseline (human release gate is PROCEDURAL ONLY):**
  Read-only inspection of ruleset `30180627` (`main: releases from dev`) confirms
  `required_approving_review_count: 0`, `dismiss_stale_reviews_on_push: false`,
  `strict_required_status_checks_policy: false`, `allowed_merge_methods: ["merge"]`,
  8 GitHub Actions (`15368`) checks (`acceptance`, `rust-decisions`,
  `rust-python-binding`, `postgres`, `playground`, `release-source`,
  `release-docker`, `release-spire`), and **zero security scanner or
  `agent-review` contexts**. Consequently, human release authorization on `main`
  is currently procedural (`AGENTS.md` Rule 4) rather than independently
  enforced by GitHub; this reinforces the requirement that `EA_MERGE_TOKEN` must
  never hold permission to merge into `main`. Do not alter ruleset `30180627`
  until separately reviewed and approved.
- Pinning `--reviewer-bot-id` / `--reviewer-bot-login` enforces the Reviewer
  GitHub App's bot creator identity (`creator.type == "Bot"`) from
  `/commits/{sha}/statuses` at coordinator time (GitHub's commit status REST
  API exposes the App's bot user rather than `app_id`); repository-level
  enforcement additionally requires pinning `agent-review`'s `integration_id`
  in ruleset `30180626`.

## Verification

```sh
python3 -W error -m unittest discover -s tools/software_factory -p test_merge_coordinator.py -v
```
