# Stage 2 Option A — Vercel Serverless Remote Authority Boundary

> [!CAUTION]
> **Status: LOCAL PROTOTYPE & OFFLINE NEGATIVE CONTROLS ONLY — NOT DEPLOYED, ZERO REAL KEYS CREATED.**
> Production `--execute` remains **BLOCKED** until Vercel Production deployment, `vercel logout`
> on builder workstations, durable fence store provisioning, and live cross-boundary negative
> controls (`NC-0.1`–`NC-0.4`) pass.

## 1. How Vercel Pro Closes Same-UID Key Theft (`B-ISO-1`, `B-ISO-2`, `B-ISO-3`)

| Threat (`NC-1`–`NC-4`) | Why Local Mac Failed (`uid=503`) | How Vercel Option A Closes It |
| --- | --- | --- |
| **`NC-1`/`NC-2` (Key extraction)** | Same-UID builders read `0600` PEM files and macOS Keychain via `/usr/bin/security`. | `MERGE_APP_PRIVATE_KEY_B64`, `REVIEWER_APP_PRIVATE_KEY_B64`, `GITHUB_WEBHOOK_SECRET`, and `UPSTASH_REDIS_REST_TOKEN` are stored **solely as write-only `production` Vercel Secrets** (`vercel env add ... production --type secret < file`). `vercel env pull` and the dashboard NEVER return Production Secrets. |
| **`B-ISO-VERCEL` (CLI exfil hazard)** | If `vercel` CLI remains logged in on a builder host, a same-UID builder could deploy a rogue function to read Production Secrets. | **Mandatory setup rule:** (1) Connect the Vercel authority project ONLY to maintainer-protected `main` (`AGENTS.md` Rule 4); (2) Do NOT expose Production Secrets to Preview deployments; (3) Run **`vercel logout`** on every workstation running builder agents immediately after setup. |
| **`NC-3` (Forged trigger / review)** | Shared `@tyree88` comments + unsigned local artifacts were forgeable. | Every webhook requires constant-time HMAC-SHA256 (`X-Hub-Signature-256`) using a Production Secret unknown to builders; the service NEVER trusts webhook fields and re-fetches PR, `dev`, 5 Actions checks, `.github/workflows/offline.yml` SHA-256, and pinned `ephemeral-agents-reviewer[bot]` status directly from `api.github.com`. |
| **Serverless ephemeral disk (`P07`, `PFL-054`)** | Serverless `/tmp` is ephemeral across cold starts / concurrent instances. | Serialization (`SET NX EX`), delivery replay dedup, and persistent `"uncertain"` fencing live in an external durable `FenceStore` (Vercel Marketplace Upstash Redis REST). Any store error fails closed (`503`) BEFORE `PUT /merge`. |

## 2. Production Environment Variables (All Write-Only Secrets Except Non-Secret IDs)

| Variable | Vercel Type | Environment | Purpose |
| --- | --- | --- | --- |
| `MERGE_APP_PRIVATE_KEY_B64` | **Secret** (write-only) | `production` only | Base64-encoded RSA PEM for `dev-merge[bot]` (never on workstation disk/Keychain) |
| `GITHUB_WEBHOOK_SECRET` | **Secret** (write-only) | `production` only | >= 32-byte random HMAC secret shared solely with GitHub repository webhook |
| `UPSTASH_REDIS_REST_TOKEN` | **Secret** (write-only) | `production` only | Durable remote `FenceStore` auth token |
| `UPSTASH_REDIS_REST_URL` | Config | `production` only | `https://...` Upstash Redis REST endpoint |
| `MERGE_APP_ID`, `MERGE_INSTALLATION_ID`, `REVIEWER_APP_ID`, `REVIEWER_BOT_ID`, `REVIEWER_BOT_LOGIN` | Config | `production` only | Pinned non-owner App & bot identities (`merge_app_id != reviewer_app_id`) |
| `EA_ALLOW_LIVE_MERGE` | Config (`"0"` default) | `production` only | Must be explicitly flipped to `"1"` ONLY after Stage 3 approval |
| `AUTHORITY_KILL_SWITCH` | Config (`"0"` default) | `production` only | Set to `"1"` for immediate remote halt (0 token mints) |

## 3. Mandatory Cross-Boundary Live Proofs Before Unblocking (`NC-0.1`–`NC-0.4`)
- **`NC-0.1`:** From a builder shell on `uid=503` (after `vercel logout`), `vercel env pull` / `vercel ls` / filesystem / Keychain searches fail to obtain any App PEM or webhook secret.
- **`NC-0.2`:** Builder on `uid=503` attempts `POST /api/merge_webhook` with forged/missing `X-Hub-Signature-256` → HTTP `401`, `0` tokens minted.
- **`NC-0.3`:** Preview PR branch deployment on Vercel cannot read `production` Secrets → HTTP `500`/`503`, `0` keys accessible.
- **`NC-0.4`:** Setting `AUTHORITY_KILL_SWITCH=1` or injecting a durable fence record halts all subsequent valid webhooks (`503`/`423`) with `0` tokens minted.
