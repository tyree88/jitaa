# Reviewer GitHub App — Action-Time Activation Proposal (BLOCKED ON ISOLATION)

> [!CAUTION]
> **Status: BLOCKED — DO NOT GENERATE A PRIVATE KEY OR INSTALL ON A SAME-UID / SHARED-ACCOUNT BUILDER HOST.**
>
> No private key has been generated, no GitHub App installation has been
> performed, and no repository ruleset has been modified. Isolated negative
> controls (`test_trust_boundary_negative_controls.py`) empirically proved that
> on a single OS user (same UID) sharing `@tyree88`, a builder can:
> 1. Read a `0700`/`0600` `file:` private key and sign a forged RS256 App JWT (`NC-1`).
> 2. Read a macOS Keychain secret via `/usr/bin/security find-generic-password -w`
>    with zero prompt and zero keychain password and sign a forged App JWT (`NC-2`).
> 3. Even assuming an unextractable HSM key, post a self-authored PR comment as
>    `@tyree88` (`OWNER_ID=24638772`) and submit a forged unsigned `artifact.json`
>    to `publish_review.py`, obtaining a genuine Reviewer-App-signed
>    `agent-review=success` (`NC-3`).
> 4. `chmod u+w` user-owned `0500`/`0400` snapshots and truncate `0600`
>    `audit.jsonl` (`NC-4`).

## Step 0 — Mandatory Pre-Key Isolation Gate (CURRENTLY UNSATISFIED — BLOCKER)

Before executing Step 1 or Step 2 below, establish a real trust boundary between
builders and the reviewer/publisher (either a **dedicated remote/cloud OIDC/WIF
reviewer+publisher service** with zero local private key, OR **isolated builder
VMs/containers with zero `@tyree88` credentials** paired with a **separate OS
principal / separate VM** for the reviewer/publisher and non-forgeable reviewer
provenance), and pass all four cross-boundary negative controls using a real
builder execution environment:

- [ ] **NC-0.1 (Key isolation):** Builder execution receives `EACCES` / `ENOENT`
      (or has no filesystem/Keychain reachability) for the Reviewer App key
      storage location.
- [ ] **NC-0.2 (Publisher execution isolation):** Builder execution cannot invoke
      the publisher binary/service or overwrite its frozen snapshot or `audit.jsonl`.
- [ ] **NC-0.3 (GitHub account / comment isolation):** Builder execution holds
      no `@tyree88` `gh` token and cannot post comments under the reviewer's
      verified principal.
- [ ] **NC-0.4 (Non-forgeable reviewer provenance):** Publisher rejects any
      artifact or review comment not cryptographically or principal-bound to an
      independent reviewer execution outside the builder's trust domain.

**Stop here until Step 0 is satisfied and verified.** Steps 1–4 below apply ONLY
inside the isolated publisher trust domain established in Step 0.

---

## Prerequisites (Completed Locally, Pre-App — Publisher Logic Only)
- `tools/software_factory/publish_review.py` implemented, unit-tested (`11/11`
  in `test_publish_review.py`, including bearer-token redaction across
  `HTTPError`/`URLError` and key/scope/tree/comment boundaries), and
  independently reviewed (`Ready`, 0 blocking findings on publisher code).
- Pre-App read-only schema check: `verify_live_pr()` was exercised against live
  GitHub REST API responses via a read-only `gh api` shim (zero App
  credentials, zero writes). Live installation-token minting, scope verification,
  and revocation remain unproven until Step 3 below.

## Step 1 — Install App on Single Repository Only (Human Action, After Step 0)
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

## Step 2 — Generate Private Key into Isolated Publisher Trust Domain (Human Action, After Step 0)
1. Generate a single private key in GitHub App settings **strictly inside the
   Step 0 isolated publisher trust domain** (remote secret store or dedicated
   non-builder OS principal / separate VM — never inside a same-UID workstation
   login Keychain or directory accessible to builder sessions).
2. If using an isolated dedicated macOS publisher user account (distinct UID
   unreachable by builder VMs/accounts), load base64-encoded PEM without
   placing key bytes in process `argv` and securely remove the downloaded file:
   ```sh
   PEM_PATH="<isolated-publisher-download-path>.pem"
   { printf 'add-generic-password -U -s ea-reviewer-publisher -a app-key -w '; base64 < "$PEM_PATH" | tr -d '\n'; printf '\n'; } | security -i
   rm -P "$PEM_PATH"
   ```
   *(Fallback if isolated file storage under the dedicated publisher UID is
   preferred: `mkdir -m 0700 ~/.config/ea-reviewer-publisher && install -m 0600 "$PEM_PATH" ~/.config/ea-reviewer-publisher/app-private-key.pem`.)*
3. Freeze a read-only snapshot of the reviewed `publish_review.py` commit owned
   by the dedicated publisher principal outside mutable `DEFAULT_STATE`
   (`~/.local/lib/ea-reviewer-publisher/trusted-<sha>`, `chmod -R a-w,go-rwx`),
   leaving `~/.local/share/ea-reviewer-publisher` (`0700`) exclusively for
   mutable `lock` and `audit.jsonl`.

## Step 3 — Live Positive & `403`/`401` Negative-Control Proofs (Before Any Ruleset Change)
1. **Dry-run verification (read-only token minted & revoked):**
   Run `publish_review.py` with `--dry-run` against an open, current-base,
   independently reviewed PR and confirm `state == "dry-run"` and
   `token_revoked == true`.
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

## Step 4 — Proposed `dev` Ruleset `30180626` & `main` Release-Gate Constraints (Separate Human Gate — DO NOT CHANGE YET)
Point-in-time read-only GitHub UI settings observation (2026-12-26 02:17 UTC;
**configuration observation only, NOT an enforcement test**):
- **`dev` ruleset `30180626` (`dev: reviewed pull requests`):** active, bypass
  empty, PR required, approvals `0`, up-to-date-before-merge unchecked
  (`strict_required_status_checks_policy: false`), the five CI checks sourced
  to GitHub Actions (`integration_id: 15368`), and **`agent-review` = `Any source`**.
- **`main` ruleset `30180627` (`main: releases from dev`):** active, bypass
  empty, PR required, approvals `0`, stale-dismissal unchecked,
  up-to-date-before-merge unchecked, five CI + `release-source`/`release-docker`/
  `release-spire` sourced to GitHub Actions (`15368`), **`code-scanning-results`
  unchecked**, and zero `security-quality.yml` or `agent-review` contexts.

Consequently, **distinct reviewer enforcement, merge-time freshness, scanner
gating, and atomic `main` exclusion are all currently UNPROVEN** at GitHub as
well as locally, and human release authorization on `main` remains procedural
only (`AGENTS.md` Rule 4).

Do **not** modify either ruleset (`30180626` or `30180627`) until Step 0
(isolated publisher boundary) and Step 3 (live App positive + `403`/`401`
negative controls) are proven AND each concrete ruleset diff is reviewed and
approved:
1. **`dev` ruleset `30180626` (proposed diff, gated behind Step 0 + Step 3):**
   - Pin `agent-review`'s `integration_id` to `<APP_ID>` so personal tokens and
     authors can no longer satisfy `agent-review`.
     *(Operational note: open PRs carrying prior `@tyree88`-posted `agent-review`
     statuses will require re-publication by the Reviewer App after pinning.)*
   - Enable `strict_required_status_checks_policy: true` (up-to-date before
     merging) so GitHub enforces merge-time branch freshness on `dev`.
   - **Mandatory post-change enforcement tests (do not rely on UI settings
     alone):** verify live that GitHub rejects (a) a personal-token
     `agent-review=success` status and (b) a stale-base merge into `dev`.
2. **`main` ruleset `30180627` (separate release-gate proposal — DO NOT CHANGE YET):**
   Preserve `30180627` unchanged during Step 4. Any future `main` release-gate
   proposal must explicitly resolve and live-test:
   - **Human release approval vs. personal-repo self-approval:** setting
     `approvals >= 1` + `dismiss_stale_reviews_on_push: true` prevents `@tyree88`
     from approving a PR authored by `@tyree88`; platform-enforced human
     approval requires either separating release-PR authorship (e.g., an
     automated release-PR App opens `dev -> main` PRs for `@tyree88` to approve)
     or a live-verified platform actor/branch restriction blocking every
     non-maintainer actor on `main`.
   - **Atomic `main` exclusion for automated `dev` merge actors:** verify live
     with a negative control that any `dev` merge coordinator actor receives a
     platform denial if a PR is retargeted to `main` between check and `PUT`.
   - **Scanner gating (`code-scanning-results` vs. Actions status checks):**
     `code-scanning-results` is currently unchecked and `security-quality.yml`
     does not currently upload SARIF (and is blocked on hosted-runner billing).
     Either add and verify SARIF uploads before enabling `code-scanning-results`,
     or require the Actions-pinned `security-opengrep`/`security-secrets`/
     `security-dependencies`/`security-workflows` contexts after billing and
     `#322` findings are resolved — plus enable up-to-date-before-merge and run
     live enforcement negative controls.
