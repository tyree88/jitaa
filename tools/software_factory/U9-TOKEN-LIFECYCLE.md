# U9 — Static `EA_MERGE_TOKEN` Risk Analysis & Short-Lived Isolated Merge Credential Lifecycle

> [!CAUTION]
> **Status: DESIGN & FAKE-API PROTOTYPE ONLY — LIVE `--execute` REMAINS BLOCKED.**
>
> This branch (`factory/dev-merge-ephemeral-token`, isolated local worktree `wt-merge-u9`)
> prototypes and offline-tests a two-phase ephemeral GitHub App token lifecycle using
> **only synthetic ephemeral RSA keys and fake in-process APIs**. Zero real credentials
> were accessed, generated, minted, or configured; zero GitHub settings or rulesets were
> changed; zero live proofs have been run.

---

## 1. Why Static `EA_MERGE_TOKEN` Is a Blocker (`P03`, `P04`, `P05`, `P07`, `P16`)

1. **Unverified principal & admin privilege over-grant (`P03`, `P05`, `P16`):**
   An opaque static `EA_MERGE_TOKEN` env var cannot prove to the coordinator whether it
   belongs to a narrow `dev-merge[bot]` App or to `@tyree88` (who holds `RepositoryRole: 5`
   Admin and would bypass a future `main` Ruleset 2!), or whether it holds `statuses: write`,
   `workflows: write`, `administration: write`, or multi-repo write scope.
2. **Ambient persistent lifetime & zero revocation (`P04`, `P07`, `P16.2`):**
   Environment variables survive across runs and child processes and are never revoked when
   a run halts on `STOP`, fails verification, or fences `"uncertain"`.
3. **Combined read + write blast radius (`P04`, `P16`):**
   Every read-only verification request (`repos`, `pulls`, `git/trees`, `contents`,
   `check-runs`, `actions/jobs`, `actions/runs`, `statuses`, `issues/comments`) previously
   carried the same write-capable token even when verification failed before `PUT /merge`.
4. **Ambient leak surface (`P14`, `PFL-009`):**
   Leaving `EA_MERGE_TOKEN` exported in a shell environment invites accidental reuse by
   unrelated commands or child processes.

---

## 2. Verified GitHub Documentation Facts vs. Unproven Platform Hypotheses

### Documented Platform Facts (`docs.github.com`, Verified Read-Only)
- **GitHub App JWT:** `RS256` signature, `iss` = App ID / Client ID, `iat` backdated up to
  60s for clock skew, `exp` max 10 minutes (`merge_token_lifecycle.py` uses `iat = now - 30`,
  `exp = now + 60` via zero-disk anonymous pipe to `/usr/bin/openssl`).
- **Installation access token mint (`POST /app/installations/{installation_id}/access_tokens`):**
  - Accepts `repository_ids: [REPO_ID]` and `permissions: {...}` narrowed to a subset of the
    App's granted installation permissions.
  - **Fixed 1-hour expiry:** GitHub does **not** accept a custom shorter `expires_at` request
    parameter; short sub-minute lifetime MUST be enforced by explicit `DELETE /installation/token`.
  - **2026 stateless format:** Tokens may use `ghs_<APP_ID>_<JWT>` (~520 chars, 1-hour expiry).
    `validate_bearer_token_syntax` bounds tokens to `<= 2048` printable ASCII non-whitespace
    chars, and `SECRET_PATTERNS` scrubs both classic `ghs_` and stateless `ghs_<APP_ID>_<JWT>`.
- **Token revocation (`DELETE /installation/token`):** Returns HTTP `204 No Content` and
  remains officially supported for stateless installation access tokens.
- **Read permissions for `verify_merge_candidate()`:** `actions: read` (`/actions/runs`,
  `/actions/jobs`), `checks: read` (`/commits/{sha}/check-runs`), `statuses: read`
  (`/commits/{sha}/statuses`), `issues: read` (`/issues/comments/{id}`), `contents: read`
  (`/contents`, `/git/trees`, `/git/ref`, `/compare`), `pull_requests: read` (`/pulls`),
  `metadata: read` (mandatory baseline).
- **No per-branch GitHub App permissions:** `contents: write` is repository-wide; `main`
  exclusion MUST still come from platform rulesets (see `github_merge_atomicity_investigation.md`).

### Unproven Platform Hypotheses (NOT Proved by Fake-API Tests!)
- **`U9-H1` (Minimum write permission for `PUT /pulls/{n}/merge`):** Official docs state
  `PUT /pulls/{n}/merge` requires `contents: write` and list `pull_requests` as `"read or write"`.
  Our prototype intentionally requests the strictest scope (`MERGE_WRITE_PERMISSIONS = {"metadata": "read", "contents": "write", "pull_requests": "read"}`)
  — **omitting `pull_requests: write`** so a compromised `dev-merge[bot]` cannot retarget PRs,
  flip Draft -> Ready, close/reopen PRs, or submit `APPROVE` reviews (`U8`). Whether GitHub
  accepts `PUT /pulls/{n}/merge` for a GitHub App with `pull_requests: read` ONLY is
  **unproven** until tested live in a disposable sandbox repo.
- **`U9-H2` (Immediate `401` on revoked 2026 stateless `ghs_` tokens):** Whether `DELETE /installation/token`
  immediately invalidates stateless `ghs_<APP_ID>_<JWT>` tokens with zero propagation window
  requires a live `204` -> `401` negative control (`P16.2`).
- **`U9-H3` (Step 0 external key isolation — same-UID blocker remains):** On a single shared
  workstation OS user (`uid=503`), `file:` (`0700`/`0600`) and macOS `keychain:` do **NOT**
  isolate the Merge App key from same-UID builders (empirically proved by PR #335 `NC-1`/`NC-2`/`NC-4`).
  Real isolation requires **Option A** (remote OIDC/KMS broker implementing the `read_client()` /
  `write_client()` provider protocol with zero local key) or **Option B** (isolated builder
  VMs/containers with zero access to a dedicated separate OS principal/VM holding the Merge App key).

---

## 3. Two-Phase Ephemeral Lifecycle & Fail-Closed Crash Ordering

1. **Zero ambient static token:** `main()` refuses `--execute` without ephemeral App
   credentials (`--merge-app-id`, `--merge-installation-id`, `--merge-key-spec`,
   `--reviewer-app-id` with mandatory `merge_app_id != reviewer_app_id`) and refuses
   execution whenever ambient `EA_MERGE_TOKEN` is set in `os.environ`.
2. **Pre-mint gates:** Before minting ANY token, coordinator checks clock, kill switch (`STOP`),
   mandatory `reviewer_bot_id` + `reviewer_bot_login`, private `0700` host `flock`, locked `STOP`,
   and prior `merges.jsonl` fence (`merging`/`uncertain`).
3. **Phase 1 (`MERGE_READ_PERMISSIONS`, read-only):** Runs `verify_merge_candidate()` and
   duplicate-attempt check, then unconditionally revokes the Phase 1 token (`DELETE /installation/token`
   -> `204`) BEFORE Phase 2 can start. `--dry-run` stops here (zero write tokens minted).
4. **Pre-write-mint `STOP` gate:** Re-checks `STOP` after Phase 1 revocation; aborts with
   zero write tokens minted if `STOP` appeared during verification.
5. **Phase 2 (`MERGE_WRITE_PERMISSIONS`, single-repo `REPO_ID`):** Minted only for final
   pre-`PUT` rereads, `PUT /pulls/{n}/merge`, and (if benign `405`/`409`) read-only post-error
   corroboration; unconditionally revoked (`204`) in `finally`.
6. **Crash-safe terminal state ordering (`P07`, `PFL-054`, `PFL-184`):**
   - `"merging"` is `fsync`-written immediately before `PUT /merge`.
   - Terminal `"merged"` or non-fencing `"merge-error"` is written **only AFTER** Phase 2
     write-token revocation confirms HTTP `204` (`read_token_revoked: true`,
     `write_token_revoked: true`).
   - If Phase 2 write-token revocation fails (non-`204`, network error, or interrupt), the
     coordinator appends an `fsync`-backed **`"uncertain"` fence record** (preserving
     `merged_sha` if `PUT` had already returned `200`, setting `write_token_revoked: false`,
     `error_class: "write_token_revocation_failed"`) and fences all subsequent runs until
     an operator confirms revocation/expiry and reconciles.

---

## 4. What Fake-API Tests Prove vs. Live Proofs Still Required

- **Proved locally (fake credentials + fake in-process APIs only):**
  - Zero-disk RS256 App JWT construction & signature verification against synthetic RSA-2048 keys.
  - Key-path boundary rejection (relative, `..`, symlinks, `/tmp`, shared state dirs, git repos,
    hardlinks, FIFOs, permissive modes, oversized/malformed keys, bad keychain specs).
  - Exact two-phase separation: failed verification, duplicate retry, `--dry-run`, locked fence,
    or late `STOP` mints **0 write tokens**.
  - Over-scoped permissions (`pull_requests: write`, `statuses: write`, `workflows: write`, etc.),
    wrong `repository_selection`, multi-repo or wrong `REPO_ID`, expired/excessive `expires_at`,
    and malformed/CR-LF tokens are rejected AND over-scoped minted tokens are still revoked in `finally`.
  - Phase 1 and Phase 2 revocation failures fail closed (Phase 1 blocks write-token minting;
    Phase 2 fences `"uncertain"` while preserving `merged_sha` if merge landed, blocking all
    subsequent runs with 0 API calls and 0 new tokens).
  - Zero leakage of PEM keys, App JWTs, or installation tokens (classic or stateless) into
    exceptions, `merges.jsonl`, `stdout`, or `stderr`.
- **Live Proofs Still Required Before Unblocking `--execute` (None Executed):**
  - **Step 0 (`NC-0.1`–`NC-0.4`):** Cross-boundary proof that real builders cannot access the
    Merge App key, Reviewer App key, or `@tyree88` token (`U5`, `U9-H3`).
  - **`U9-L1` (`U9-H1` live check in disposable sandbox repo):** Confirm whether a real GitHub
    App with `contents: write` + `pull_requests: read` (no `pull_requests: write`) can execute
    `PUT /pulls/{n}/merge` (and gets `403` on `PATCH /pulls/{n}` retarget and `POST /pulls/{n}/reviews`).
  - **`U9-L2` (`U9-H2` live revocation check):** Confirm `DELETE /installation/token` returns
    `204` and immediate reuse of the revoked (stateless) `ghs_` token returns `401`.
  - **`NC-P1`–`NC-P10`:** Disposable-sandbox live proof of layered `main` Ruleset 2, Tag Ruleset 3,
    `30180626` `strict: true` + `allowed_merge_methods: ["merge"]`, and live Ruleset 2 error payloads.
