# [RUST25] Publish the provider and client compatibility matrix

[GitHub #140](https://github.com/tyree88/ephemeral-agents/issues/140) · [Milestone spec](spec.md) · [Prompt](prompt-140.txt)

Part of #1 · [Rust M9 · Integration and recovery parity](https://github.com/tyree88/ephemeral-agents/milestone/16)

Blocked by: #136, #137, #138

## Scope

Record supported and deferred paths with exact build, commands, environment and observed evidence. Include the separate SQLite gate if enabled. Distinguish live, simulated, skipped and unsupported paths. See #139 for SQLite.

## Acceptance

- [ ] Map each claimed route to actual results for M3 and M7 outcomes, provider counters, identity and cleanup. Record optional inference separately and retain the reference route for unverified paths.
- [ ] A skipped or failing path cannot be reported as transferred. Require the separate recovery check before switching SQLite. Record any remaining Python enforcement explicitly.

## Verification

```sh
python3 -B -m unittest discover -s tests -v
```

Add the relevant assertions to the indicated suites. Include the exact host selection and prove which engine ran. Use synthetic inputs. Record revision, environment, redacted observations and any skipped paths. Review PFL-014, PFL-018, PFL-022, PFL-042–045 in PITFALLS.md.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST25] Publish the provider and
client compatibility matrix. https://github.com/tyree88/ephemeral-agents/issues/140

Implement this issue only after its prerequisites are satisfied. Begin with a failing
acceptance check. Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant
principles and PITFALLS.md. Verify the issue, comments and dependencies on GitHub against
current main. Check prerequisites #136, #137, #138. Check #125 for explicit maintainer
approval covering this work before implementation. A closed ticket is insufficient. If
blocked, return the missing decision or evidence and stop.

Produce a route-by-route compatibility matrix from #136–138. Include #139 only where
persistent storage is claimed. Distinguish live, controlled, skipped and unsupported
paths. Record proof strength, provider counts, M3/M7 outcomes, cleanup and retained
reference routes.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
