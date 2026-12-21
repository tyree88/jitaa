# [RUST4] Route one protected Python read through Rust

[GitHub #119](https://github.com/tyree88/ephemeral-agents/issues/119) · [Milestone spec](spec.md) · [Prompt](prompt-119.txt)

Part of #1 · [Rust M2 · Native decisions in the Python host](https://github.com/tyree88/ephemeral-agents/milestone/9)

Blocked by: #118

## Scope

Add an opt-in native binding at Authority.authorize. Keep Python as the default. Verify the caller, resolve fresh facts under the host lock and apply any expiry there. Release the lock during provider I/O. Pass no handles, credentials or provider data into Rust. Start only after M1 review and CI.

## Acceptance

- [ ] A successful read reaches Rust twice and returns only the approved field. Show engine selection in the test trace.
- [ ] Pause the provider and cancel before resuming. Observe exactly one provider call and no delivery, with release denied in Rust.

## Verification

```sh
python3 -B -m unittest discover -s tests -p test_authorization.py -v
```

Add the relevant assertions to the indicated suites. Include the exact host selection and prove which engine ran. Use synthetic inputs. Record revision, environment, redacted observations and any skipped paths. Review PFL-012, PFL-056 in PITFALLS.md.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST4] Route one protected Python
read through Rust. https://github.com/tyree88/ephemeral-agents/issues/119

Reverify this completed issue. Report drift without reopening it. Read AGENTS.md, ADR
0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant principles and PITFALLS.md. Verify the
issue, comments and dependencies on GitHub against current main. Check prerequisites #118.

Trace a protected read through the opt-in binding. Observe exactly one native invocation
check and one fresh release check. Pause the provider, cancel, then verify one provider
call and zero recipient fields. Keep Python the default.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
