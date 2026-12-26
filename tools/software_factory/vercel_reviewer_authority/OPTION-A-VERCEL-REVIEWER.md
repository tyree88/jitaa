# Stage 2 Option A — Project 2: Isolated Remote Reviewer Authority (`ea-reviewer-authority`)

> [!CAUTION]
> **Status: LOCAL PROTOTYPE & OFFLINE NEGATIVE CONTROLS ONLY — NOT DEPLOYED, ZERO REAL KEYS CREATED.**
> This directory implements **Project 2 (`ea-reviewer-authority`)**, a completely separate Vercel
> runtime holding ONLY `ephemeral-agents-reviewer[bot]` (`REVIEWER_APP_PRIVATE_KEY_B64`). It
> explicitly refuses to run if ANY `ea-merge-authority` secret or the controller's private signing
> key is present in its environment. Live publishing (`EA_ALLOW_LIVE_REVIEW_PUBLISH=1`) remains
> **BLOCKED** until dry-run deployment, cross-boundary negative controls (`NC-0.1`–`NC-0.4`,
> `NC-P11`), and Step 6a ruleset binding + manual `dev` merge proof pass.

## 1. Security Boundary: Closing `B-ISO-3` Without Shared Keys or Comment-Only Trust

| Threat | Why Local / Comment-Only Failed | How `ea-reviewer-authority` Closes It |
| --- | --- | --- |
| **Compromised merger forges review** | Sharing both App keys in one Vercel project lets a compromised merger sign `agent-review=success`. | **Separate Vercel project (`ea-reviewer-authority`):** Zero shared keys, zero shared Redis credentials, and fail-closed env guard rejecting `MERGE_APP_*`, `GITHUB_WEBHOOK_SECRET`, `UPSTASH_REDIS_REST_*`, and `EA_MERGE_TOKEN`. |
| **Builder forges PR comment + unsigned artifact (`NC-3`)** | Different App keys alone do not prove independent review if the publisher trusts a builder-authored PR comment or unsigned JSON. | **Dual cryptographic gate + live tree check:** Every request requires (1) constant-time transport HMAC (`X-EA-Controller-Signature-256`) verified before JSON/`openssl`/Redis/GitHub, AND (2) an asymmetric **RS256 (>=2048-bit) controller-attested receipt (`ea-review-receipt/v1`)** signed strictly by the isolated review controller (this service holds ONLY `REVIEW_CONTROLLER_PUBLIC_KEY_B64`, NEVER the controller private key), tying distinct `(author_session_id != reviewer_session_id, author_principal != reviewer_principal)` to exact `(pr_number, head_sha, base_sha, reviewed_checkout_tree_sha, workflow_audit, comment_id)` within a strict `<= 900s` TTL. |
| **Checkout tampering / stale review** | A reviewer could inspect an older tree or stale base while the PR moved. | **Live GitHub verification (`Phase 1` read-only token):** Fetches `GET /repos/{REPO}/git/commits/{head_sha}` and verifies `commit.tree.sha == reviewed_checkout_tree_sha`, live `refs/heads/dev == base_sha`, ordered test-merge parents `[base_sha, head_sha]`, exact `pulls/{n}/files` count + immutable `.github/workflows/` trees, and re-checks receipt `expires_at` before Phase 2. |
| **Receipt replay or crash mid-publish** | Ephemeral serverless `/tmp` loses replay/fence state across cold starts. | **Dedicated durable `ReceiptStore` (`ea:reviewer:`):** Consumes `receipt_id` once (`SET ... NX EX 86400`), locks per-PR, blocks duplicate `(pr, head, base)` publishes (`409`), sets an atomic global `"publishing"` fence (`SET ... NX`) BEFORE minting Phase 2's narrow (`metadata: read` + `statuses: write`) token, and clears it via atomic Lua ONLY after `POST /statuses` (`201`) + `DELETE /installation/token` (`204`) + durable audit record succeed. |
| **Builder replaces production code** | Logged-in `vercel` CLI on `uid=503` or mutable branch deploys let builders exfiltrate Secrets. | **Locked `main`-only deploys + `vercel logout`:** Connect `ea-reviewer-authority` strictly to maintainer-protected `main` (`AGENTS.md` Rule 4), keep Production Secrets off Preview, lock deployment permissions, and run `vercel logout` on every builder workstation. |

## 2. Explicit Residual Trust Assumption (Honest Boundary)
Cryptographic verification of `ea-review-receipt/v1` proves that **the holder of the controller's
RS256 private signing key attested that an independent reviewer session inspected `reviewed_checkout_tree_sha`**.
Therefore:
- The controller private signing key and `REVIEW_INGEST_HMAC_SECRET` **MUST reside strictly outside
  every builder's OS UID, filesystem, environment, and Keychain** (e.g., isolated controller host/VM
  or remote KMS/OIDC signer). If a builder can read the controller signing key, it can mint valid
  receipts.
- PR comments (`comment_id`, `comment_url`) are verified strictly as the human-visible transparency
  link required by `AGENTS.md` Rule 2 — never as the authentication root of independent review.

## 3. Production Environment Variables (`ea-reviewer-authority` Only)

| Variable | Vercel Type | Environment | Purpose |
| --- | --- | --- | --- |
| `REVIEWER_APP_PRIVATE_KEY_B64` | **Secret** (write-only) | `production` only | Base64 RSA PEM for `ephemeral-agents-reviewer[bot]` (`statuses: write` + read-only metadata/contents/issues/PRs) |
| `REVIEW_INGEST_HMAC_SECRET` | **Secret** (write-only) | `production` only | >= 32-byte random transport HMAC secret shared ONLY with the isolated review controller |
| `REVIEWER_REDIS_REST_TOKEN` | **Secret** (write-only) | `production` only | Dedicated Upstash Redis REST auth token (separate DB from `ea-merge-authority`) |
| `REVIEW_CONTROLLER_PUBLIC_KEY_B64` | Config | `production` only | Base64 PEM RSA >= 2048-bit **public** key of the isolated review controller (never private key) |
| `REVIEWER_REDIS_REST_URL` | Config | `production` only | Clean `https://...` dedicated Upstash Redis REST origin |
| `REVIEWER_APP_ID`, `REVIEWER_INSTALLATION_ID` | Config | `production` only | Pinned `ephemeral-agents-reviewer[bot]` IDs (`!= OWNER_ID`) |
| `EXPECTED_CONTROLLER_ID` | Config | `production` only | Pinned isolated review controller identifier |
| `ALLOWED_PR_AUTHOR_IDS`, `ALLOWED_COMMENT_AUTHOR_IDS` | Config | `production` only | Explicit comma-separated allowlist of GitHub user/bot IDs |
| `EA_ALLOW_LIVE_REVIEW_PUBLISH` | Config (`"0"` default) | `production` only | Must stay `"0"` (dry-run) until live dry-run + negative controls pass |
| `REVIEW_AUTHORITY_KILL_SWITCH` | Config (`"0"` default) | `production` only | Set to `"1"` for immediate remote halt (`503`, `0` token mints) |
