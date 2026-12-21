# [RUST26] Package the Rust host and clients for clean installation

[GitHub #141](https://github.com/tyree88/ephemeral-agents/issues/141) · [Milestone spec](spec.md) · [Prompt](prompt-141.txt)

Part of #1 · [Rust M10 · Default runtime and rollback](https://github.com/tyree88/ephemeral-agents/milestone/17)

Blocked by: #140

## Scope

Prepare reproducible builds for the eligible host and client combinations. Rehearse install, read, cancellation, restart and reapproval from a clean environment. Keep packages local until separately approved for publication.

## Acceptance

- [ ] Record commands and versions. Both clients work against the packaged Rust host without Python making live decisions. Reproduce M3 and M7 counts and compare installation and execution with M4.
- [ ] Missing components or incompatible versions must stop startup or deny safely. A stale handle never works after restart. No silent fallback to Python.

## Verification

```sh
cargo test --manifest-path rust/Cargo.toml --locked --offline --release && python3 -B -m unittest discover -s tests -v && (cd examples/example-app && npm ci && npm test && npm run build && npm run browser)
```

Include the exact clean-install and cutover commands for the candidate in addition to these regression checks. Use synthetic inputs. Record revision, environment, redacted observations and any skipped paths. Review PFL-013–015, PFL-023 in PITFALLS.md.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST26] Package the Rust host and
clients for clean installation. https://github.com/tyree88/ephemeral-agents/issues/141

Implement this issue only after its prerequisites are satisfied. Begin with a failing
acceptance check. Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant
principles and PITFALLS.md. Verify the issue, comments and dependencies on GitHub against
current main. Check prerequisites #140. Check #125 for explicit maintainer approval
covering this work before implementation. A closed ticket is insufficient. If blocked,
return the missing decision or evidence and stop.

Build local reproducible packages for eligible runtime and client combinations. From clean
environments verify first read, cancellation, restart and reapproval. Compare installation
cost, M3 and M7 behavior and packaging limits. Do not publish packages.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
