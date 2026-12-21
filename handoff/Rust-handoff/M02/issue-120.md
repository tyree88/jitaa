# [RUST5] Verify both engines and fail closed on binding errors

[GitHub #120](https://github.com/tyree88/ephemeral-agents/issues/120) · [Milestone spec](spec.md) · [Prompt](prompt-120.txt)

Part of #1 · [Rust M2 · Native decisions in the Python host](https://github.com/tyree88/ephemeral-agents/milestone/9)

Blocked by: #119

## Scope

Run the shared Python tool suite in independent Python and Rust configurations. Keep launch and bind on the reference path until explicitly covered. Test failure handling at both phases.

## Acceptance

- [ ] Compare reasons, redacted events, transitions, provider counts and client outputs. The wrong caller leaves state unchanged at the deadline. The authorized caller expires exactly once.
- [ ] Inject missing proof, nonfinite time, a missing binding and invalid output. Deny or refuse startup with no per-request fallback to Python. A Python-only install still runs.

## Verification

```sh
python3 -B -m unittest discover -s tests -p test_authorization.py -v
```

Add the relevant assertions to the indicated suites. Include the exact host selection and prove which engine ran. Use synthetic inputs. Record revision, environment, redacted observations and any skipped paths. Review PFL-008–013, PFL-056 in PITFALLS.md.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST5] Verify both engines and
fail closed on binding errors. https://github.com/tyree88/ephemeral-agents/issues/120

Reverify this completed issue. Report drift without reopening it. Read AGENTS.md, ADR
0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant principles and PITFALLS.md. Verify the
issue, comments and dependencies on GitHub against current main. Check prerequisites #119.

Reconcile Python and native test selection. Compare reason, event order, state, provider
effects and worker output. Confirm both phases deny on binding failure, with no retry
through Python. Include exact-deadline behavior.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
