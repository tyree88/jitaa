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
- Host-local `flock` serializes cooperating coordinators on one host;
  repository-wide merge freshness atomicity still requires enabling
  `strict_required_status_checks_policy: true` on GitHub `dev` ruleset
  `30180626` (human ruleset gate).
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
