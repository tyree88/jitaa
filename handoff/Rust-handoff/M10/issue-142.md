# [RUST27] Rehearse controlled cutover and rollback on synthetic work

[GitHub #142](https://github.com/tyree88/ephemeral-agents/issues/142) · [Milestone spec](spec.md) · [Prompt](prompt-142.txt)

Part of #1 · [Rust M10 · Default runtime and rollback](https://github.com/tyree88/ephemeral-agents/milestone/17)

Blocked by: #141

## Scope

Switch between the previous compatible build and the Rust candidate under controlled shutdown. Stop admission, account for pending work, retire the active authority, invalidate prior handles and require fresh approval. Repeat in reverse.

## Acceptance

- [ ] Record both directions, one live writer at a time, complete audit correlation and the M3 and M7 effect matrix. Compare the same M4 workload and budget. Verify persistence separately if enabled.
- [ ] Interrupt an in-flight request during switch. No request changes engines mid-flight, no old handle revives, and uncertain retirement blocks replacement. Document a recovery procedure.

## Verification

```sh
cargo test --manifest-path rust/Cargo.toml --locked --offline --release && python3 -B -m unittest discover -s tests -v && (cd examples/example-app && npm ci && npm test && npm run build && npm run browser)
```

Include the exact clean-install and cutover commands for the candidate in addition to these regression checks. Use synthetic inputs. Record revision, environment, redacted observations and any skipped paths. Review PFL-011–015, PFL-042–045 in PITFALLS.md.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST27] Rehearse controlled
cutover and rollback on synthetic work.
https://github.com/tyree88/ephemeral-agents/issues/142

Implement this issue only after its prerequisites are satisfied. Begin with a failing
acceptance check. Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant
principles and PITFALLS.md. Verify the issue, comments and dependencies on GitHub against
current main. Check prerequisites #141. Check #125 for explicit maintainer approval
covering this work before implementation. A closed ticket is insufficient. If blocked,
return the missing decision or evidence and stop.

Rehearse forward cutover and rollback only on synthetic work. Stop admission, account for
pending effects, retire the old writer and invalidate handles before starting the next.
Reconcile audit, rerun M3/M7 and compare M4 budgets in both directions.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
