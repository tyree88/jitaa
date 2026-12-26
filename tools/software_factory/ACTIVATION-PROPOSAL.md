# Reviewer GitHub App — Action-Time Activation Proposal

> **Status:** Proposal only. No private key has been generated, no GitHub App
> installation has been performed, and no repository ruleset has been modified.

## Prerequisites (Completed Locally)
- `tools/software_factory/publish_review.py` implemented, unit-tested (`11/11`
  including HTTP error redaction and `5/5` removal negative controls), and
  independently reviewed (`Ready`, 0 blocking findings).
- Read-only `verify_live_pr()` verified against live GitHub REST API schemas.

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
   repositories). Record the resulting `APP_ID` and `INSTALLATION_ID`.

## Step 2 — Generate Private Key into Safe Key Boundary (Human Action)
1. Generate a single private key in GitHub App settings; download once to an
   encrypted/private location and immediately load base64-encoded PEM into macOS
   Keychain (recommended), then delete the downloaded `.pem` file:
   ```sh
   security add-generic-password -U -s ea-reviewer-publisher -a app-key \
     -w "$(base64 < ~/Downloads/ephemeral-agents-reviewer.*.pem | tr -d '\n')"
   rm -P ~/Downloads/ephemeral-agents-reviewer.*.pem
   ```
   *(Fallback if file-backed storage is preferred: `mkdir -m 0700 ~/.config/ea-reviewer-publisher && install -m 0600 <pem> ~/.config/ea-reviewer-publisher/app-private-key.pem` — never inside any git repo, `/tmp`, or `~/.local/share/ea-local-ci`.)*
2. Freeze a read-only host snapshot of the reviewed `publish_review.py` commit
   under `~/.local/share/ea-reviewer-publisher/trusted-<sha>` (`chmod -R a-w,go-rwx`).

## Step 3 — Live Positive & `403` Negative-Control Proofs (Before Any Ruleset Change)
1. **Dry-run verification (read-only token minted & revoked):**
   Run `publish_review.py <artifact.json> --app-id <APP_ID> --installation-id <INST_ID> --key-spec keychain:ea-reviewer-publisher:app-key --dry-run` against an open, current-base, reviewed PR and confirm `state == "dry-run"` and `token_revoked == true`.
2. **Live `403` scope negative controls:**
   Verify a newly minted installation token returns **HTTP `403`** on:
   - `POST /repos/tyree88/ephemeral-agents/issues/<pr>/comments` (issues write refused)
   - `PUT /repos/tyree88/ephemeral-agents/pulls/<pr>/merge` (merge refused)
   - `POST /repos/tyree88/ephemeral-agents/git/refs` (contents write refused)
   - Any other repository under `@tyree88` (403/404).
   Revoke the probe token in `finally` (`DELETE /installation/token` -> HTTP `204`).
3. **Live `agent-review=success` publication:**
   Publish `agent-review=success` on one ready, independently reviewed PR head SHA and confirm the commit status shows the **Ephemeral Agents Reviewer** App identity, `target_url` links the review comment, and `audit.jsonl` records `token_revoked: true`.

## Step 4 — Proposed `dev` Ruleset `30180626` Update (Separate Human Gate After Step 3)
Only after Step 3 proofs succeed:
1. Pin `agent-review`'s `integration_id` in ruleset `30180626` (`dev: reviewed pull requests`) to `<APP_ID>` so personal tokens and authors can no longer forge `agent-review`.
2. Enable `strict_required_status_checks_policy: true` on ruleset `30180626` so GitHub enforces merge-time branch freshness on `dev`.
3. Preserve `main: releases from dev` (`30180627`) unchanged (maintainer-only merge commit release).
