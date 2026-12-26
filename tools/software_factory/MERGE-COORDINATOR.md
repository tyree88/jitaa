# Single Serialized `dev` Merge Coordinator

`merge_coordinator.py` enforces `AGENTS.md` merge-time ownership and freshness
for PRs targeting `dev`. It **never** merges into `main` (which remains
maintainer-only per `AGENTS.md` Rule 4).

## Enforced invariants

1. **Hard `dev`-only boundary:** Refuses any PR whose `base.ref != "dev"`.
2. **Host kill switch:** Any file or symlink at `<state_dir>/STOP` (or
   `--kill-switch`) halts immediately before any GitHub API call.
3. **Host serialization:** Acquires `fcntl.flock(LOCK_EX | LOCK_NB)` on a
   private `0700` state directory (`~/.local/share/ea-merge-coordinator`),
   distinct from `~/.local/share/ea-local-ci` and `~/.local/share/ea-reviewer-publisher`.
4. **Live merge-time freshness & checks:** Verifies repo identity/visibility,
   open non-draft clean PR, exact `head_sha`, fresh live `dev` base, strictly
   `ahead` compare with `merge_base == dev`, `[dev, head]` test-merge parents,
   all 5 required GitHub Actions checks (`app.id == 15368`, newest check run per
   name `completed/success`), newest `agent-review=success` commit status from
   `/commits/{sha}/statuses` (with optional pinned `--reviewer-bot-id` /
   `--reviewer-bot-login` enforcing `creator.type == "Bot"`), and immutable Git
   Tree workflow-change review comment verification.
5. **Deduplication & uncertain-merge fence:** Appends `fsync`-backed JSONL
   records (`merging` -> `merged` / `merge-error` / `uncertain`). Any unresolved
   `merging` or `uncertain` record fences all subsequent runs until reconciled;
   duplicate `(pr, head, dev)` retries are refused.
6. **Dry-run by default:** `--execute` is required to send `PUT /pulls/{n}/merge`
   with `{"sha": head_sha, "merge_method": "merge"}` after a final live `dev`
   re-read.

## Known limits

- Host-local `flock` serializes cooperating coordinators on one host; repository-wide
  merge freshness atomicity still requires enabling `strict_required_status_checks_policy: true`
  on GitHub `dev` ruleset `30180626` (human ruleset gate).
- Pinning `--reviewer-bot-id` / `--reviewer-bot-login` enforces the Reviewer
  GitHub App's bot creator identity (`creator.type == "Bot"`) from
  `/commits/{sha}/statuses` at coordinator time (GitHub's commit status REST
  API exposes the App's bot user rather than `app_id`); repository-level
  enforcement additionally requires pinning `agent-review`'s `integration_id`
  in ruleset `30180626`.

## Verification

```sh
python3 -m unittest discover -s tools/software_factory -p test_merge_coordinator.py -v
```
