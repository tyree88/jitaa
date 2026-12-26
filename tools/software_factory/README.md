# Reviewer GitHub App Publisher Boundary

> [!CAUTION]
> **TRUST-BOUNDARY BLOCKER — DO NOT GENERATE A PRIVATE KEY OR INSTALL THIS APP ON A HOST WHERE BUILDERS RUN AS THE SAME OS USER OR SHARE `@tyree88`.**
>
> Isolated negative controls on a single OS user (`test_trust_boundary_negative_controls.py`)
> prove that `0700`/`0600` file permissions, macOS Keychain access via
> `/usr/bin/security`, `0500`/`0400` user-owned snapshots, and unsigned JSON
> artifacts do **not** isolate the App key, the publisher, or reviewer provenance
> from an untrusted builder running as the same OS user or sharing `@tyree88`.

`publish_review.py` is a deterministic, narrow-scope GitHub status publisher for
the **Ephemeral Agents Reviewer** GitHub App. It enforces GitHub-side token
minimization and pre-publish PR/workflow checks, **conditioned on an external
principal/host isolation boundary that is not yet established on a single-user
workstation**.

## What `publish_review.py` DOES vs DOES NOT Isolate Today

### Enforced today (verified by unit tests and pre-App read-only API checks)
- **GitHub-side installation-token blast radius:** Any installation token minted
  by `publish_review.py` is restricted to `REPO_ID=1499025359`
  (`repository_selection == "selected"`) with narrow permissions (`metadata` +
  read-only `contents`/`issues`/`pull_requests` for verification, then
  `metadata: read` + `statuses: write` for publication) and revoked via
  `DELETE /installation/token` in `finally`. The App cannot push code, merge PRs,
  edit comments, change rulesets, or access other repositories.
- **Cooperative & accidental safety checks:** Rejects non-passing or blocking
  artifacts, matching `author`/`reviewer` names, draft/closed/stale/diverged PRs,
  mismatched test-merge parents, unreviewed `.github/workflows` edits (checked
  via both `pulls/files` and immutable Git Trees), and unsafe key paths (`/tmp`,
  git workspaces, `~/.local/share/ea-local-ci`, symlinks, hardlinks, FIFOs).
- **Transport & secret hygiene:** Disables HTTP proxies and redirects, pins
  `https://api.github.com`, signs 60s RS256 JWTs via `/usr/bin/openssl` over an
  anonymous pipe without writing key bytes to disk, and suppresses raw tokens
  from exceptions and `audit.jsonl`.

### NOT isolated today — proven blockers (`P03`, `P04`, `P05`, `P16`)
1. **B-ISO-1 — Same-UID key theft (`file:` and macOS `keychain:`):**
   - `0700`/`0600` file permissions isolate *other* OS users, not another process
     running as the same OS user. A same-UID builder child process directly reads
     a valid `0700`/`0600` `file:` PEM key and signs a verified RS256 GitHub App
     JWT, bypassing `publish_review.py` and ruleset `30180626` `integration_id`
     pinning completely.
   - macOS Keychain (`keychain:<service>:<account>`) via `security -i` /
     `add-generic-password` trusts `/usr/bin/security`, and `publish_review.py`
     itself calls `/usr/bin/security find-generic-password -w`. A same-UID
     builder child process invokes `/usr/bin/security find-generic-password -w`
     and extracts the raw base64 PEM with exit code `0`, zero prompt, and zero
     keychain password.
2. **B-ISO-2 — Same-UID publisher invocation, snapshot modification & audit tampering:**
   - Even if the App key were unextractable (e.g., HSM), a same-UID builder can
     invoke `publish_review.py` directly, `chmod u+w` user-owned `0500`/`0400`
     snapshots, and truncate or delete `0600` `audit.jsonl`.
3. **B-ISO-3 — Shared `@tyree88` GitHub account & unsigned artifact provenance forgery:**
   - All local sessions currently share the `@tyree88` GitHub identity
     (`OWNER_ID=24638772`, `gh` token scopes `repo`, `workflow` in the same login
     Keychain). Even with an unextractable App key, a builder can post a
     self-authored PR comment as `@tyree88` (`comment.user.id == OWNER_ID`),
     write an unsigned `artifact.json` claiming distinct `"author"` and
     `"reviewer"` strings, and pass every `publish_review.py` check to obtain a
     genuine Reviewer-App-signed `agent-review=success`.

## Required Isolation Architectures Before Key Generation

Do **not** generate or install any Reviewer GitHub App private key until one of
the following real boundaries is implemented and proven with cross-boundary
negative controls (where a real builder execution fails to read the key, fails to
invoke the publisher, and fails to forge reviewer comments/attestations):

- **Option A — Dedicated remote reviewer/publisher trust domain (recommended):**
  Hold the App private key only in a protected remote environment (e.g., a
  dedicated GitHub Actions protected environment or cloud service using OIDC/WIF)
  that runs the independent reviewer directly over immutable `dev...head` diffs
  and publishes `agent-review=success` itself — zero local private key on any
  builder workstation and zero trust in builder-supplied artifacts or comments.
- **Option B — Separate OS/VM principal boundary + isolated builders:**
  Run all builders inside isolated VMs/containers with **no** `@tyree88` `gh`
  credentials, **no** host home/Keychain access, and only a narrow branch-scoped
  builder token; run the independent reviewer and `publish_review.py` under a
  dedicated separate OS user or separate VM holding the App key (`0700`/`0600`
  owned by that distinct UID) and verifying cryptographic reviewer provenance.
- **Option C — Human-only review gate (current safe fallback):**
  Keep the Reviewer App unactivated with no generated private key until Option A
  or Option B is proven.

## Approved GitHub App scope (when an isolated boundary exists)

- **Repository:** `tyree88/ephemeral-agents` only (`REPO_ID=1499025359`),
  `repository_selection == "selected"`.
- **Permissions:** `commit statuses: write`; `contents: read`; `issues: read`;
  `pull_requests: read` (plus GitHub's mandatory `metadata: read` on all
  repository-scoped installation tokens).

## Verification

Run unit tests and isolated trust-boundary negative controls:

```sh
python3 -W error -m unittest discover -s tools/software_factory -p 'test_publish_review.py' -v
python3 -W error -m unittest discover -s tools/software_factory -p 'test_trust_boundary_negative_controls.py' -v
```

On macOS, set `EA_TEST_KEYCHAIN_BOUNDARY=1` to also run the isolated throwaway
`.keychain-db` same-UID Keychain extraction negative control (never modifies the
user's login keychain or search list).
