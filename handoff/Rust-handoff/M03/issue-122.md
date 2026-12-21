# [RUST7] Prove client mistakes cannot bypass the protected provider

[GitHub #122](https://github.com/tyree88/ephemeral-agents/issues/122) · [Milestone spec](spec.md) · [Prompt](prompt-122.txt)

Part of #1 · [Rust M3 · Enforcement with a broken SDK](https://github.com/tyree88/ephemeral-agents/milestone/10)

Blocked by: #121

## Scope

Extend the isolated client fixture with skipped checks, copied handles, changed targets, stale approvals, outages and direct access attempts. Keep credentials and provider routes exclusive to the trusted host.

## Acceptance

- [ ] A valid call returns only the permitted field. Each pre-call denial adds zero reads. During an outage after admission the response stays withheld. The peer retains independent access.
- [ ] Test the provider route from the actual client process. Fail if it can access the fixture directly or see any withheld canary. Correlate actual bytes, reads and restricted events.

## Verification

```sh
python3 -B -m unittest discover -s tests -v
```

Add the relevant assertions to the indicated suites. Include the exact host selection and prove which engine ran. Use synthetic inputs. Record revision, environment, redacted observations and any skipped paths. Review PFL-010–013, PFL-022–023 in PITFALLS.md.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST7] Prove client mistakes
cannot bypass the protected provider.
https://github.com/tyree88/ephemeral-agents/issues/122

Reverify this completed issue. Report drift without reopening it. Read AGENTS.md, ADR
0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant principles and PITFALLS.md. Verify the
issue, comments and dependencies on GitHub against current main. Check prerequisites #121.

Verify the existing broken-client fixtures against both engines. Compare successful
projection, zero calls on pre-admission denial, withheld output during authority loss, and
continued independent peer access. Keep the fixture local.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
