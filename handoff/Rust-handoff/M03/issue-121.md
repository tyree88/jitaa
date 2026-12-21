# [RUST6] Detect disclosure from a stale client in an isolated control

[GitHub #121](https://github.com/tyree88/ephemeral-agents/issues/121) · [Milestone spec](spec.md) · [Prompt](prompt-121.txt)

Part of #1 · [Rust M3 · Enforcement with a broken SDK](https://github.com/tyree88/ephemeral-agents/milestone/10)

Blocked by: #120

## Scope

Use a new synthetic canary per read and a separate client process. Reproduce cancellation during I/O with one deliberately stale test-only control and the protected runtime. Keep the control unreachable in normal use.

## Acceptance

- [ ] The test detects a client-visible canary only in the vulnerable control. Both paths record exactly one provider read. Check responses and errors independently of audit reasons.
- [ ] Remove the fresh release check in a disposable test copy and show the disclosure assertion fails. Confirm the healthy peer continues normally.

## Verification

```sh
python3 -B -m unittest discover -s tests -v
```

Add the relevant assertions to the indicated suites. Include the exact host selection and prove which engine ran. Use synthetic inputs. Record revision, environment, redacted observations and any skipped paths. Review PFL-002, PFL-011–012, PFL-022 in PITFALLS.md.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST6] Detect disclosure from a
stale client in an isolated control.
https://github.com/tyree88/ephemeral-agents/issues/121

Reverify this completed issue. Report drift without reopening it. Read AGENTS.md, ADR
0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant principles and PITFALLS.md. Verify the
issue, comments and dependencies on GitHub against current main. Check prerequisites #120.

Reproduce the existing isolated stale-client comparison on synthetic data. Check provider
counts and actual client receipts separately. One read must be visible at the provider on
both paths, with protected output withheld on the enforcing path.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
