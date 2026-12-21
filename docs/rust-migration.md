# Rust migration · One authority for protected agent work

**Decision required.** Keep Python in charge of live work until the maintainer records a decision in [#125](https://github.com/tyree88/ephemeral-agents/issues/125). Approval there permits work on the independent runtime. Switching the default requires a separate decision in [#143](https://github.com/tyree88/ephemeral-agents/issues/143).

[Copy the agent prompt](#agent-prompt) · [Detailed build plan](../BUILD_PLAN.md#rust--transfer-the-trusted-authorization-runtime) · [Trust boundary](adr/0001-trusted-runtime.md) · [Operations spec](https://github.com/tyree88/ephemeral-agents/issues/201)

## Product outcome

An owner can withdraw one assignment while its worker stays online, another assignment continues and a peer retains independent access. The same behavior must hold with Python and JavaScript clients, including when a client ignores its own checks. An operator can follow each decision from the dashboard to independent evidence of the provider call and worker receipt.

**Why migrate?** One application-managed runtime can enforce that contract for different languages. A faster isolated decision is insufficient justification for moving authority. Measure correctness, operational cost, installation and rollback at the actual process boundary.

## What exists today

| Layer | Evidence on main at `cb875da` | Limit |
| --- | --- | --- |
| Python host | Owns identity, policy, assignment state, clocks, provider access, release and audit. The core cancellation control observes provider deltas `1,0,1,1`. | The in-memory and SQLite paths have different failure and recovery contracts. |
| Rust M1–M3 · #116–122 | A stateless evaluator, a private PyO3 binding and broken-client checks. The parity matrix compares 1,344 scenarios over 1,128 distinct inputs. | Python supplies live facts. The evaluator cannot verify their freshness. Binding tests exercise a Python host. |
| Rust M4 · #123–125 | The [archived comparison](rust-m4-results.md) observed matching authorization outcomes. Ten of twelve performance comparisons passed. | One-worker read p95 was 1.1357× and ten-worker close p99 was 1.0939×. Both were inconclusive across five pairs. No independent runtime was measured. |
| Operations · #199–216 | The gateway starts a private Python authority for each approved route. The current revoke control ends the whole execution. | A session key establishes a connection. Verified execution and selective revocation require separate proofs in #204 and #208–209. |

**Recommendation for #125.** Preserve the Python default. If the maintainer prioritizes language independence despite the unresolved binding budget, authorize only a reversible, isolated M5–M6 evaluation first. Compare the complete path against Python before expanding the transfer. Record the decision, scope, budget exceptions and rationale explicitly. A closed issue alone conveys no approval.

## Runtime contract

1. The organization sets policy. The supervisor authenticates the owner on a private channel, supervises workers, isolates credentials and starts one trusted local runtime per application. The SDK submits requests. The host decides.
2. Resolve a verified execution from its channel. Bind an immutable assignment to the authorized owner, execution, operation, canonical resource, recipient, deadline, budget and reviewed adapter. Identical owner-scoped retries preserve the original result. Changed retries conflict. A handle never proves identity.
3. Serialize admission, spending, cancellation and audit against current state. Reject at the exact deadline. Dispatch only the checked request. Keep provider I/O outside the authority lock so cancellation can commit while a response is held.
4. Recheck authority, execution and recipient before releasing projected fields. Authorize publication separately. Missing proof or uncertain state denies the affected operation. Never retry through a second engine. Acknowledge closure only after confirmation. A released result cannot be recalled.
5. Run Python and Rust comparisons on isolated fixtures. Never dispatch a real request twice. Inventory every currently supported behavior against the [architecture contract](../ARD.md) before retiring a path. Keep unsupported capabilities on their explicitly selected reference deployment, including writes and recovery. Never route an individual failed call around enforcement.

## Migration milestones

The Operations evaluation reads this table. Issue numbers refer to existing GitHub work. Completion requires the exit evidence and the approvals above.

| Stage | Issues | Exit evidence |
| --- | --- | --- |
| M1 · Decisions | 116–118 | Decisions, reasons and expiry transitions match the Python reference. |
| M2 · Binding | 119–120 | Native invocation and release are observed. Missing or invalid native results deny safely. |
| M3 · Client independence | 121–122 | A broken SDK cannot expand access. Positive controls still return the approved fields. |
| M4 · Decision | 123–125 | Reproduce the frozen comparison, report uncertainty and record the maintainer’s decision. |
| M5 · Assignment lifecycle | 126–128 | Rust owns approval, budgets, terminal state and ordered audit. Retried closure and restart never revive access. |
| M6 · Protected reads | 129–130 | Two real clients pass T1–T9 through Rust without Python decisions. Recheck the M4 workload including transport. |
| M7 · Commissioning | 131–132 | Launch, binding, release and publication each require their own permission. Prove all four cancellation outcomes. |
| M8 · Client protocol | 133–135 | Versioned private owner and worker interfaces stay separate. Python and JavaScript produce equivalent observations. |
| M9 · Integration parity | 136–140 | Publish per-adapter evidence for local, Docker, SPIRE, PostgreSQL and Playground. Gate SQLite separately on #139. |
| M10 · Default and rollback | 141–143 | Verify clean install, controlled stop, fresh approval and rollback. Obtain explicit approval before switching the default. |

Follow native issue dependencies. After #135, #136 and #137 can proceed independently. #138 follows #137. SQLite also requires #112, #114 and #128. A skipped adapter stays unverified. Retire duplicate live enforcement only after every supported consumer has migrated and recovery is proven.

## Acceptance contract

Use one supervised investigation and independent provider and client records. Preserve the [RQ1–RQ6 outcomes](../PRD.md) and [T1–T9 checks](../SPEC.md#testing-decisions). At M6 use real local processes. At M8 repeat through both clients. Use the operator UI for the integrated Operations check.

**Selective cancellation.** Approve A/alpha, A/beta and B/alpha. Hold A/alpha at the provider, cancel only that assignment, wait for confirmation and release the barrier. The provider saw one attempt and A received no fields. Retry A/alpha, then read A/beta and B/alpha on the original sessions. Expect additional calls of `0,1,1` and receipts of `no,yes,yes`. The current whole-execution control instead observes `0,0,1`. Keep these controls distinct.

| Cancellation committed | Provider reads | Results released | Findings published |
| --- | ---: | ---: | ---: |
| Before admission | 0 | 0 | 0 |
| During provider I/O, before release | 1 | 0 | 0 |
| After release, before publication | 1 | 1 | 0 |
| No cancellation | 1 | 1 | 1 |

**Stop conditions.** One unexplained authorization difference, unauthorized call, disclosure, fallback or unexpected error invalidates the comparison. Test duplicate approvals, changed scope, expiry, replacement, unavailable proof, interrupted audit, lost acknowledgements, stale handles and restart. An unknown effect stays unknown until reconciled.

**Performance.** Preserve the [frozen M4 protocol](rust-m4-comparison.md). At 1, 10 and 100 workers compare five paired runs. Read p95 and dedicated cancellation p99 each must be ≤1.10×, throughput ≥0.90× and peak RSS ≤1.20×. Require the median and at least four pairs to agree. Keep all trials and report inconclusive splits. At M6 measure the complete Rust process path with the same workload. Retain both runs separately.

## Dashboard and evidence

Operations → Evaluation reads the milestone table, product requirements and architecture register. The local report records the revision, working-tree status, timestamp, suite counts, archived M4 comparison and a controlled owner → SDK → gateway → provider exercise. Issue state is optional. Live graph events remain separate. A gateway invocation cannot establish provider receipt, and release cannot establish delivery.

From `examples/example-app` run `npm run evaluate` after setup. Use `npm run evaluate -- --issues` to include the public GitHub snapshot. This validates saved M4 trials. For fresh timings use the [full benchmark instructions](rust-m4-results.md#reproduce) on the specified machine. Report machine, build flags, revision, commands, expected and actual observations, omissions and remaining limits. Use synthetic identifiers. Exclude prompts, usable handles, credentials and provider payloads.

## First deliverable for #125

Submit a one-page decision record with a row per guarantee, Python and candidate observations, the applicable threshold, pass / miss / inconclusive / untested, and a link to redacted evidence. Include the binding build and supported targets, the deployment cost of a separate process, a rollback path, unresolved differences, and the smallest scope a maintainer could authorize. Leave the decision field for the maintainer.

Use the [binding setup](../rust/README.md) first. The minimum correctness checks from the repository root are

```sh
python3 -B -m unittest discover -s tests
cargo test --manifest-path rust/Cargo.toml --locked --offline --release
.venv/bin/python -B -m unittest discover -s tests -p rust_binding_suite.py
python3 -B -m unittest discover -s rust/bench
python3 -B rust/bench/report.py < rust/bench/m4-v1.jsonl
```

A case collected by both suites establishes coverage only. Require a native trace for invocation and release. Preserve the provider cancellation regression, cancellation between phases and denial on unavailable authority. Report permanent and transient effects separately. Consult P03–P07, P10, P13, P17, P20–P22, P28 and P47. Check PFL-012, PFL-014, PFL-054, PFL-056–062, PFL-067–069 and PFL-177.

## Agent prompt

```text
Work on the Ephemeral Agents Rust migration in this checkout. Read AGENTS.md,
docs/rust-migration.md, ADR 0001, BUILD_PLAN.md, ARD.md, PRD.md, SPEC.md,
the relevant architecture principles and PITFALLS.md. Fetch origin/main,
inspect local changes, and read GitHub #125 including comments, the relevant
milestone issues and their blockers. Preserve unrelated work.

First identify who owns each live decision in the current code. Trace one read
from the operator and SDK through the gateway to the provider and back. Check
approval, admission, cancellation, release, publication and recovery separately.

If #125 lacks explicit maintainer approval to proceed, deliver the M4 decision
packet. Rebuild the binding from this checkout. Run Python, Rust release, parity,
binding and broken-client checks. Compare actual case names and confirm native
execution. Validate the archived M4 trials and reproduce fresh timings only
under the frozen protocol. Label any missing prerequisites and uncertain results.
Compare keeping Python with a bounded M5–M6 trial. Recommend one, state the
costs and stop before transferring authority. Never approve #125 yourself.

If approval exists, take the first authorized, unblocked, unfinished issue.
Start with #126 if M5 is untouched. For #126 write failing tests for concurrent
identical approvals, changed inputs, distinct owners and wrong principals.
Implement the smallest Rust assignment owner that passes its acceptance
criteria. Preserve the private supervisor interface and Python default.
For later issues use their own acceptance checks. Do not skip dependencies.

Use isolated providers, independent call counters and worker receipts. Exercise
revocation during a held response without sleeps. Compare the current
whole-execution control with selective cancellation at the appropriate stage.
Never shadow-dispatch a live request, fall back to Python on a Rust denial,
or infer authorization from SDK state, issue closure or a dashboard event.

Deliver one reviewable change or decision packet with the tested revision,
issue, commands, expected versus observed results, relevant P/PFL IDs,
dashboard evidence, skipped checks, remaining risks and next eligible issue.
Stop on unexplained behavior differences. Do not change the default, provision
cloud resources, publish private evidence or merge without separate authority.
```
