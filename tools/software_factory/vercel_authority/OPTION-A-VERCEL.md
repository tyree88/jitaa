# Stage 2 Option A — Vercel Serverless Remote Merge Authority Boundary

> [!CAUTION]
> **Status: LOCAL PROTOTYPE & OFFLINE NEGATIVE CONTROLS ONLY — NOT DEPLOYED, ZERO REAL KEYS CREATED.**
> This directory implements **ONLY Project 1 (`ea-merge-authority`): the remote `dev-merge[bot]`
> merge-webhook authority** (`MERGE_APP_PRIVATE_KEY_B64` ONLY — explicitly rejects cohabitation with
> `REVIEWER_APP_PRIVATE_KEY_B64` or `REVIEW_INGEST_HMAC_SECRET`). Project 2 (`ea-reviewer-authority`,
> in `tools/software_factory/vercel_reviewer_authority/`) runs as a **separate Vercel project** with
> zero shared keys and consumes controller-attested independent review receipts.
> Production `--execute` (`EA_ALLOW_LIVE_MERGE=1`) remains **BLOCKED** until:
> 1. Both separate Vercel projects (`ea-merge-authority` and `ea-reviewer-authority`) are deployed
>    from protected `main` in dry-run with locked deployment permissions and `vercel logout` on
>    `uid=503` builder hosts,
> 2. `@tyree88` credentials are removed from builder environments (`U5`),
> 3. Live negative controls pass (`NC-0.1`–`NC-0.4`, replay/concurrency, `NC-P11` release/asset
>    mutation under `Contents: Write`, and harmless canary `agent-review` source enforcement), and
> 4. Step 6a binds `agent-review` on `30180626` to `<REVIEWER_APP_ID>` and proves one manually
>    controlled `dev` merge BEFORE Step 6b enables `EA_ALLOW_LIVE_MERGE=1`.

## 1. Exact Scope: What This Prototype Closes vs. What Remains Blocked

| Threat (`NC-1`–`NC-4`) | Why Local Mac Failed (`uid=503`) | Status in `vercel_authority/` |
| --- | --- | --- |
| **`B-ISO-1` (`dev-merge[bot]` key extraction)** | Same-UID builders read local `0600` PEM files and macOS Keychain via `/usr/bin/security`. | **Closed for `dev-merge[bot]` once deployed + `vercel logout`:** `MERGE_APP_PRIVATE_KEY_B64`, `GITHUB_WEBHOOK_SECRET`, and `UPSTASH_REDIS_REST_TOKEN` live strictly as write-only `production` Vercel Secrets (`vercel env pull` and dashboard never return Production Secrets). |
| **`B-ISO-VERCEL` (CLI exfil hazard)** | Logged-in `vercel` CLI on `uid=503` lets a builder deploy a rogue function to read Production Secrets. | **Closed operationally (mandatory before key upload):** Connect project ONLY to maintainer-protected `main` (`AGENTS.md` Rule 4); keep Production Secrets off Preview; run **`vercel logout`** on every builder workstation immediately after setup. |
| **`B-ISO-2` (Merge trigger authenticity)** | Same-UID builders could invoke local merge scripts directly. | **Closed for merge webhook:** Every `POST /api/merge_webhook` requires constant-time HMAC-SHA256 (`X-Hub-Signature-256`) verified BEFORE unhandled-event/config logic, and re-verifies PR, `dev`, 5 Actions checks, `.github/workflows/offline.yml` SHA-256, `merge_commit_sha`, and pinned Reviewer App status directly from `api.github.com`. |
| **`B-ISO-3` / `NC-3` (Reviewer App key & review provenance)** | Shared `@tyree88` comments + local `ephemeral-agents-reviewer[bot]` key were forgeable. | **Enforced in separate Project 2 (`tools/software_factory/vercel_reviewer_authority/`):** Zero shared runtime or keys with `ea-merge-authority` (`load_config_from_env` fails closed if Reviewer secrets appear here). Live `--execute` stays `0` until both projects pass live controls and Step 6a manual merge proof. |
| **Serverless crash/timeout fence (`P07`, `PFL-054`)** | Serverless `/tmp` is ephemeral across cold starts / timeouts. | **Closed via durable `FenceStore`:** Persists a durable global `"merging"` fence (`ea:merge:fence`) atomically via `SET ... NX` (`set_fence_if_absent`) **before** minting Phase 2's write token, and clears it via atomic compare-and-delete Lua ONLY after `PUT` + `DELETE /installation/token (204)` + `record_attempt("merged")` succeed. Any crash, timeout, `FenceStore` failure, corrupt attempt state, or revocation error leaves the global fence active (`423`/`503`). |

## 2. Production Environment Variables (`dev-merge[bot]` Authority Only)

| Variable | Vercel Type | Environment | Purpose |
| --- | --- | --- | --- |
| `MERGE_APP_PRIVATE_KEY_B64` | **Secret** (write-only) | `production` only | Base64-encoded RSA PEM for `dev-merge[bot]` (never on workstation disk/Keychain) |
| `GITHUB_WEBHOOK_SECRET` | **Secret** (write-only) | `production` only | >= 32-byte random HMAC secret shared solely with GitHub repository webhook |
| `UPSTASH_REDIS_REST_TOKEN` | **Secret** (write-only) | `production` only | Durable remote `FenceStore` auth token |
| `UPSTASH_REDIS_REST_URL` | Config | `production` only | Clean `https://...` Upstash Redis REST origin (no credentials/query/fragment) |
| `MERGE_APP_ID`, `MERGE_INSTALLATION_ID`, `REVIEWER_APP_ID`, `REVIEWER_BOT_ID`, `REVIEWER_BOT_LOGIN` | Config | `production` only | Pinned non-owner App & bot identities (`merge_app_id != reviewer_app_id`) |
| `APPROVED_WORKFLOW_SHA256` | Config (optional) | `production` only | Optional 64-hex SHA-256 allowlist for explicitly reviewed `.github/workflows/offline.yml` change |
| `EA_ALLOW_LIVE_MERGE` | Config (`"0"` default) | `production` only | Must stay `"0"` (dry-run) until `B-ISO-3` Reviewer isolation + Stage 3 approval complete |
| `AUTHORITY_KILL_SWITCH` | Config (`"0"` default) | `production` only | Set to `"1"` for immediate remote halt (0 token mints) |

## 3. Mandatory Cross-Boundary Live Proofs Before Unblocking (`NC-0.1`–`NC-0.4`)
- **`NC-0.1`:** From a builder shell on `uid=503` (after `vercel logout`), `vercel env pull` / `vercel ls` / filesystem / Keychain searches fail to obtain any App PEM or webhook secret.
- **`NC-0.2`:** Builder on `uid=503` attempts `POST /api/merge_webhook` with forged/missing `X-Hub-Signature-256` → HTTP `401`, `0` tokens minted.
- **`NC-0.3`:** Preview PR branch deployment on Vercel cannot read `production` Secrets → HTTP `500`, `0` keys accessible.
- **`NC-0.4`:** Setting `AUTHORITY_KILL_SWITCH=1` or leaving a durable global `"merging"`/`"uncertain"` fence halts all subsequent valid webhooks (`503`/`423`) with `0` tokens minted.
