# [RUST19] Expose protected execution through a thin Python SDK

[GitHub #134](https://github.com/tyree88/ephemeral-agents/issues/134) · [Milestone spec](spec.md) · [Prompt](prompt-134.txt)

Part of #1 · [Rust M8 · Python and JavaScript clients](https://github.com/tyree88/ephemeral-agents/milestone/15)

Blocked by: #133

## Scope

Provide assignment.invoke and one bound storage method over the worker protocol. Route both through the same trusted host, keep credentials out of the client and expose no client-controlled release step.

## Acceptance

- [ ] Run the M3 client fixtures and M7 publication cases through the SDK. A bound call and direct invoke have identical effects and approved output.
- [ ] After cancellation and a new approval, the old bound object still fails. A wrapper bypass or outage cannot change the effective scope or release unapproved fields.

## Verification

```sh
python3 -B -m unittest discover -s tests -v
```

Add the relevant assertions to the indicated suites. Include the exact host selection and prove which engine ran. Use synthetic inputs. Record revision, environment, redacted observations and any skipped paths. Review PFL-010–013, PFL-023 in PITFALLS.md.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST19] Expose protected execution
through a thin Python SDK. https://github.com/tyree88/ephemeral-agents/issues/134

Implement this issue only after its prerequisites are satisfied. Begin with a failing
acceptance check. Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant
principles and PITFALLS.md. Verify the issue, comments and dependencies on GitHub against
current main. Check prerequisites #133. Check #125 for explicit maintainer approval
covering this work before implementation. A closed ticket is insufficient. If blocked,
return the missing decision or evidence and stop.

Expose assignment.invoke and one bound storage method in a thin Python SDK. Match the
direct invocation and wrapper outcomes for M3 and M7. A cancelled wrapper must remain
unusable after fresh approval. Keep decisions and provider credentials in the host.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
