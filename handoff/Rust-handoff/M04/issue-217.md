# [RUST-PARITY] Reconcile Python and native test coverage before the runtime decision

[GitHub #217](https://github.com/tyree88/ephemeral-agents/issues/217) · [Milestone spec](spec.md) · [Prompt](prompt-217.txt)

Part of #1 · [Rust M4 · Performance and migration decision](https://github.com/tyree88/ephemeral-agents/milestone/11) · Evidence for #125 · Follow-up to #120

## Scope

Establish whether the current Python local authorization and broken-client cases are actually collected and exercised with the compiled native evaluator. Keep the Python default and current trust boundary. This test-only task can start before the M5 decision.

At cb875da the local Python authorization class collected 158 cases. One case in that class was absent from the native class, `test_a_cancelled_provider_keeps_the_channel_in_step`. An isolated run of that case with a native binding succeeded. Reproduce independently. A missing test is a coverage gap, not evidence of a wrong production decision.

## Acceptance

- [ ] Compare collected case names between the matching Python and Rust local authorization classes and both broken-client classes. Explain exclusions and binding-only tests. Aggregate test counts alone are insufficient.
- [ ] Preserve the original Python test. Verify the same client can read on its next request after the provider cancels the prior call. Separately verify an owner cancellation during a held read withholds the result. Check native execution at both decision phases.
- [ ] Add a regression that detects an omitted reference case. Show the failure on the prior selection and the passing result on the candidate. Keep SQLite and Docker scope distinct.
- [ ] Record the exact revision, environment, redacted outcomes and remaining differences for #125. No change to runtime ownership, benchmark limits or the default.

## Verification

Follow the [binding setup](https://github.com/tyree88/ephemeral-agents/blob/main/rust/README.md) from a clean checkout and rebuild from the tested revision. Run the Python reference and compiled binding separately. Check P06, P30, PFL-012, PFL-014, PFL-057 and PFL-062.

```sh
python3 -B -m unittest discover -s tests -v
cargo test --manifest-path rust/Cargo.toml --locked --offline --release
.venv/bin/python -B -m unittest discover -s tests -p rust_binding_suite.py -v
```

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST-PARITY]
https://github.com/tyree88/ephemeral-agents/issues/217. This is a test-only assignment.
Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant principles and
PITFALLS.md. Verify the issue, comments and dependencies on GitHub against current main.

Rebuild the native extension from this checkout. Compare collected local Python and native
authorization and broken-client case names. Reproduce the missing provider-cancellation
channel test at cb875da. Verify current main independently. Run it against both engines
and add a durable check for missing reference cases. Confirm actual native invocation and
release and distinguish provider cancellation from owner revocation.

Follow the issue acceptance and verification steps. Deliver a minimal test change with a
before/after case matrix for #125. Leave runtime behavior and the M5 decision unchanged.
Return a reviewable diff or evidence report with revision, commands, expected and observed
outcomes, skips, risks and next eligible issue. Redact credentials and payloads. Do not
merge, deploy, change defaults or approve decisions.
```
