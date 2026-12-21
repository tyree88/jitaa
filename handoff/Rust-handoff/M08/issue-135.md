# [RUST20] Connect the JavaScript worker and compare both clients

[GitHub #135](https://github.com/tyree88/ephemeral-agents/issues/135) · [Milestone spec](spec.md) · [Prompt](prompt-135.txt)

Part of #1 · [Rust M8 · Python and JavaScript clients](https://github.com/tyree88/ephemeral-agents/milestone/15)

Blocked by: #133, #134

## Scope

Connect the Playground bridge and independent JavaScript worker to the same Rust host as the Python SDK. Keep supervisor and worker channels separate and preserve the worker-facing response contract.

## Acceptance

- [ ] Demonstrate a JavaScript read without a Python authorization service. Compare both clients on the M3 and M7 cases with the same external outcomes and effect counts.
- [ ] Bypass the wrapper, change the target, replay an old response and stop the host mid-request. No stale release or publication is possible and both clients report safe errors.

## Verification

```sh
python3 -B -m unittest discover -s tests -v && (cd examples/example-app && npm test)
```

Add the relevant assertions to the indicated suites. Include the exact host selection and prove which engine ran. Use synthetic inputs. Record revision, environment, redacted observations and any skipped paths. Review PFL-029, PFL-032–034, PFL-042 in PITFALLS.md.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST20] Connect the JavaScript
worker and compare both clients. https://github.com/tyree88/ephemeral-agents/issues/135

Implement this issue only after its prerequisites are satisfied. Begin with a failing
acceptance check. Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant
principles and PITFALLS.md. Verify the issue, comments and dependencies on GitHub against
current main. Check prerequisites #133, #134. Check #125 for explicit maintainer approval
covering this work before implementation. A closed ticket is insufficient. If blocked,
return the missing decision or evidence and stop.

Connect the JavaScript worker and Playground bridge to the same Rust protocol as Python.
Reproduce M3 and M7 with each client. Demonstrate a successful JS read and a revoked read
without a Python authorization service.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
