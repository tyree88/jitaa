# Reviewer GitHub App Publisher Boundary

`publish_review.py` isolates the **Ephemeral Agents Reviewer** GitHub App private
key behind a deterministic, host-owned publisher. Neither builder agents, PR
workflows, nor reviewer models hold the App private key or mint installation
tokens.

## Approved GitHub App scope

- **Repository:** `tyree88/ephemeral-agents` only (`REPO_ID=1499025359`).
- **Permissions:** `commit statuses: write`; `contents: read`; `issues: read`;
  `pull_requests: read`.
- Because `issues` and `pull_requests` are read-only, the App cannot modify
  branches, issues, or PRs and cannot post PR comments. The independent reviewer
  posts its PR comment naming itself and the exact head commit; the publisher
  verifies that comment exists and matches the live PR before writing the single
  `agent-review` commit status.

## Safe private key storage

Store the App private key ONLY in one of two host-private locations (never in a
git workspace, `/tmp`, or `~/.local/share/ea-local-ci`):

1. **Primary (recommended on macOS):** macOS Keychain (`keychain:<service>:<account>`),
   storing either raw PEM or single-line base64-encoded PEM so `security` returns
   clean bytes without writing to disk.
2. **Isolated file fallback:** `file:<absolute_path>` inside a `0700` directory
   owned by the host user, with a `0600`/`0400` regular file, zero symlinks, and
   no `.git` ancestor.

The publisher signs a 60-second RS256 App JWT via `openssl` over an anonymous
pipe (`/dev/fd`), never writing key bytes to a temporary file.

## Pre-publish verification and token lifecycle

1. **Static validation (0 tokens minted on refusal):** exact artifact schema,
   `verdict == "pass"`, empty `blocking_findings`, reviewer distinct from author,
   40-hex `head_sha`, and exact PR comment URL.
2. **Read-only live verification:** mints a single-repository read-only
   installation token (`contents`, `issues`, `pull_requests`), verifies repo
   identity/visibility, open non-draft PR targeting `dev`, fresh live `dev` base,
   `ahead`/`identical` comparison with `merge_base == dev`, test-merge parents
   `[dev, head]`, exact `.github/workflows/*` audit attestation when workflows
   changed, and the cited PR comment's head SHA, reviewer name, and non-blocked
   text. Revokes the read token in `finally`.
3. **Scoped status write:** mints a single-repository `statuses: write`-only
   installation token, verifies GitHub returned no broader scope, posts
   `agent-review=success` on the exact `head_sha`, revokes the token in
   `finally`, and appends a redacted record to `~/.local/share/ea-reviewer-publisher/audit.jsonl` (`0600`).

## Verification boundaries

Run unit and negative-control tests:

```sh
python3 -m unittest discover -s tools/software_factory -v
```

Unit tests verify local schema, key-path, signing, scoping, and revocation logic
only. Live GitHub App installation, key generation, `403` scope negative checks,
and pinning `integration_id` on `dev` ruleset `30180626` each require explicit
human action-time authorization.
