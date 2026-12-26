# Reviewer GitHub App Publisher Boundary

`publish_review.py` isolates the **Ephemeral Agents Reviewer** GitHub App private
key behind a deterministic, host-owned publisher. Neither builder agents, PR
workflows, nor reviewer models hold the App private key or mint installation
tokens.

## Approved GitHub App scope

- **Repository:** `tyree88/ephemeral-agents` only (`REPO_ID=1499025359`),
  `repository_selection == "selected"`.
- **Permissions:** `commit statuses: write`; `contents: read`; `issues: read`;
  `pull_requests: read` (plus GitHub's mandatory `metadata: read` on all
  repository-scoped installation tokens).
- Because `issues` and `pull_requests` are read-only, the App cannot modify
  branches, issues, or PRs and cannot post PR comments. The independent reviewer
  posts its PR comment naming itself and the exact head commit; the publisher
  verifies that comment exists and matches the live PR before writing the single
  `agent-review` commit status.
- **Shared-account provenance note:** While all sessions share `@tyree88` on
  GitHub (`AGENTS.md`), `author` vs `reviewer` distinctness depends on host /
  orchestrator provenance of the artifact fields rather than builder-supplied
  JSON alone.

## Safe private key storage

Store the App private key ONLY in one of two host-private locations (never in a
git workspace, `/tmp`, `TMPDIR`, or `~/.local/share/ea-local-ci`):

1. **Primary (recommended on macOS):** macOS Keychain (`keychain:<service>:<account>`).
   Store single-line base64-encoded PEM (the publisher also handles macOS
   `security -w` hex-encoded multi-line output).
2. **Isolated file fallback:** `file:<canonical_absolute_path>` with zero
   symlinks along the entire path, no `..` components, no `.git` ancestor, `0700`
   host-user-owned parent opened via `O_DIRECTORY | O_NOFOLLOW`, and a `0600` or
   `0400` regular leaf with `st_nlink == 1` opened via `O_NOFOLLOW | O_NONBLOCK`.

The publisher signs a 60-second RS256 App JWT via `/usr/bin/openssl` over an
anonymous pipe (`/dev/fd`), never writing key bytes to disk, and disables HTTP
proxies and redirects on its GitHub HTTPS client.

## Pre-publish verification and token lifecycle

1. **Static validation (0 tokens minted on refusal):** exact artifact schema,
   `verdict == "pass"`, empty `blocking_findings`, printable ASCII `author` and
   `reviewer` distinct from each other, 40-hex `head_sha`, and exact PR comment URL.
2. **Read-only live verification:** acquires the private `0700` publisher lock,
   mints a single-repository read-only installation token (`metadata`, `contents`,
   `issues`, `pull_requests`), verifies repo identity/visibility, open non-draft
   mergeable PR targeting `dev`, fresh live `dev` base, strictly `ahead` compare
   with `merge_base == dev`, test-merge parents `[dev, head]`, workflow changes
   verified against both `pulls/{n}/files` (exact count `< 3000`, re-checked head)
   and immutable Git Trees for `dev` and `head`, and the cited PR comment's ID,
   owner, exact `head_sha`, reviewer name, and non-blocked text. Revokes the read
   token in `finally`.
3. **Scoped status write:** mints a single-repository `metadata: read` +
   `statuses: write` installation token, verifies exact narrow scope and
   `repository_selection == "selected"`, posts `agent-review=success` on the
   exact `head_sha`, revokes the token in `finally`, and records an `fsync`-backed
   redacted entry in `~/.local/share/ea-reviewer-publisher/audit.jsonl` (`0600`),
   including `token_revoked: false` if revocation fails after status creation.
   Residual read->write TOCTOU remains bounded by GitHub branch rulesets.

## Verification boundaries

Run unit and negative-control tests:

```sh
python3 -m unittest discover -s tools/software_factory -v
```

Unit tests verify local schema, key-path, signing, HTTP client, scoping, and
revocation logic only. Live GitHub App installation, key generation, `403` scope
negative checks, and pinning `integration_id` on `dev` ruleset `30180626` each
require explicit human action-time authorization.
