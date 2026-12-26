# Reviewer GitHub App — Action-Time Activation Proposal

> **Status:** Proposal only. No private key has been generated, no GitHub App
> installation has been performed, and no repository ruleset has been modified.

## Prerequisites (Completed Locally, Pre-App)
- `tools/software_factory/publish_review.py` implemented, unit-tested (`11/11`
  in `test_publish_review.py`, including bearer-token redaction across
  `HTTPError`/`URLError` and key/scope/tree/comment boundaries), and
  independently reviewed (`Ready`, 0 blocking findings).
- Pre-App read-only schema check: `verify_live_pr()` was exercised against live
  GitHub REST API responses via a read-only `gh api` shim (zero App
  credentials, zero writes). Live installation-token minting, scope verification,
  and revocation remain unproven until Step 3 below.

## Step 1 — Install App on Single Repository Only (Human Action)
1. Open the registered **Ephemeral Agents Reviewer** GitHub App settings in the
   GitHub UI (`@tyree88`).
2. Confirm exact permissions before installing:
   - **Commit statuses:** Read and write (`statuses: write`)
   - **Contents:** Read-only (`contents: read`)
   - **Issues:** Read-only (`issues: read`)
   - **Pull requests:** Read-only (`pull_requests: read`)
   - **Metadata:** Read-only (mandatory GitHub baseline)
   - Every other permission: **No access**.
3. Install **Only select repositories -> `tyree88/ephemeral-agents`** (never All
   repositories). Record the resulting `APP_ID`, `INSTALLATION_ID`, and the
   App's bot creator identity (`creator.id` and `creator.login`) once observed.

## Step 2 — Generate Private Key into Safe Key Boundary (Human Action)
1. Generate a single private key in GitHub App settings and download it to an
   explicit single file path (for example, `PEM_PATH="$HOME/Downloads/<exact-file>.pem"`).
   Load base64-encoded PEM into macOS Keychain **without placing key bytes in
   process `argv`**, then securely remove the downloaded `.pem` file:
   ```sh
   PEM_PATH="$HOME/Downloads/<exact-key-filename>.pem"
   { printf 'add-generic-password -U -s ea-reviewer-publisher -a app-key -w '; base64 < "$PEM_PATH" | tr -d '\n'; printf '\n'; } | security -i
   rm -P "$PEM_PATH"
   ```
   *(Or run `security add-generic-password -U -s ea-reviewer-publisher -a app-key -w`
   interactively on a TTY and paste the single-line base64 output; avoid passing
   `-w "$(...)"` as a command-line argument to `security`. Fallback if
   file-backed storage is preferred:
   `mkdir -m 0700 ~/.config/ea-reviewer-publisher && install -m 0600 "$PEM_PATH" ~/.config/ea-reviewer-publisher/app-private-key.pem`
   — never inside any git repo, `/tmp`, or `~/.local/share/ea-local-ci`.)*
2. Freeze a read-only host snapshot of the reviewed `publish_review.py` commit
   under a separate immutable directory outside mutable `DEFAULT_STATE`
   (`~/.local/lib/ea-reviewer-publisher/trusted-<sha>`, `chmod -R a-w,go-rwx`),
   leaving `~/.local/share/ea-reviewer-publisher` (`0700`) exclusively for
   mutable `lock` and `audit.jsonl`.

## Step 3 — Live Positive & `403`/`401` Negative-Control Proofs (Before Any Ruleset Change)
1. **Dry-run verification (read-only token minted & revoked):**
   Run `publish_review.py <artifact.json> --app-id <APP_ID> --installation-id <INST_ID> --key-spec keychain:ea-reviewer-publisher:app-key --dry-run` against an open, current-base, reviewed PR and confirm `state == "dry-run"` and `token_revoked == true`.
2. **Live `403` scope & `401` revocation negative controls:**
   - Mint one probe token with the **App's full granted installation permissions**
     (not narrowed permissions) restricted to `REPO_ID=1499025359`, and verify
     HTTP **`403`** on:
     - `POST /repos/tyree88/ephemeral-agents/issues/<pr>/comments` (issues write denied)
     - `PUT /repos/tyree88/ephemeral-agents/pulls/<pr>/merge` (merge denied)
     - `POST /repos/tyree88/ephemeral-agents/git/refs` (contents write denied)
     - Any other repository under `@tyree88` (`403`/`404`, single-repo install enforced).
   - Verify a `READ_PERMISSIONS`-narrowed token gets HTTP **`403`** on
     `POST /repos/tyree88/ephemeral-agents/statuses/<sha>`.
   - Revoke each probe token in `finally` (`DELETE /installation/token` -> HTTP
     `204`) and confirm reusing the revoked token returns HTTP **`401`** (P16.2).
3. **Live `agent-review=success` publication:**
   Publish `agent-review=success` on one ready, independently reviewed PR head
   SHA and confirm `/commits/<sha>/statuses` reports `creator.type == "Bot"` for
   the **Ephemeral Agents Reviewer** App, `target_url` links the review comment,
   and `audit.jsonl` records `token_revoked: true`.

## Step 4 — Proposed `dev` Ruleset `30180626` Update (Separate Human Gate After Step 3)
Only after Step 3 proofs succeed:
1. Pin `agent-review`'s `integration_id` in ruleset `30180626` (`dev: reviewed pull requests`) to `<APP_ID>` so personal tokens and authors can no longer forge `agent-review`.
   *(Operational note: open PRs carrying prior `@tyree88`-posted `agent-review` statuses will require re-publication by the Reviewer App after `integration_id` is pinned.)*
2. Enable `strict_required_status_checks_policy: true` on ruleset `30180626` so GitHub enforces merge-time branch freshness on `dev`.
3. Preserve `main: releases from dev` (`30180627`) unchanged (maintainer-only merge commit release).
