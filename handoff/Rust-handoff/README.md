# Ephemeral Agents · Rust migration handoff

[GitHub index #218](https://github.com/tyree88/ephemeral-agents/issues/218) · [Repository](https://github.com/tyree88/ephemeral-agents) · [Platform #1](https://github.com/tyree88/ephemeral-agents/issues/1)

## Which agent should start?

1. **Test engineer.** Send [the first prompt](START-HERE.txt) for [#217](https://github.com/tyree88/ephemeral-agents/issues/217). Reconcile the current reference and native test coverage. This is the only new implementation ticket and is limited to tests.
2. **Independent reviewer.** Send the M4 prompt to assess the published performance evidence. Incorporate #217 before finalizing the recommendation for [#125](https://github.com/tyree88/ephemeral-agents/issues/125). Only the maintainer records the decision.
3. **Runtime engineer.** After explicit approval covering M5, send [#126](https://github.com/tyree88/ephemeral-agents/issues/126) first. Use one issue per change. A milestone prompt can coordinate an entire stage. Keep prerequisite order and avoid assigning the same issue twice.
4. **Release owner.** Retain the Python default until [#143](https://github.com/tyree88/ephemeral-agents/issues/143) and explicit authorization. Include missing or untested integrations in the recommendation.

## How to use this package

Each folder contains a milestone spec, a coordinator prompt and a spec plus a standalone plain-text prompt per issue. Give an agent the relevant prompt and the matching spec. Use a clean checkout of the public repository. These files require no unpublished code, local changes or chat history. Verify live issue state, native dependencies and comments before acting. If GitHub is unavailable, report the missing decision evidence and hold dependent changes.

**Common controls** · Isolated providers, synthetic data, one live writer, fresh facts at invocation and release, no live double dispatch, no cached allow or engine fallback. Keep commands, tested revision, redacted actual results and remaining limits with each handoff. The [platform spec](https://github.com/tyree88/ephemeral-agents/blob/main/SPEC.md) and [build plan](https://github.com/tyree88/ephemeral-agents/blob/main/BUILD_PLAN.md) define the observable contract.

| Milestone | Scope | Tasks |
| --- | --- | --- |
| [Rust M1 · Portable authorization core](M01/spec.md) | Verification | [#116](M01/issue-116.md) · [#117](M01/issue-117.md) · [#118](M01/issue-118.md) |
| [Rust M2 · Native decisions in the Python host](M02/spec.md) | Verification | [#119](M02/issue-119.md) · [#120](M02/issue-120.md) |
| [Rust M3 · Enforcement with a broken SDK](M03/spec.md) | Verification | [#121](M03/issue-121.md) · [#122](M03/issue-122.md) |
| [Rust M4 · Performance and migration decision](M04/spec.md) | Decision evidence | [#123](M04/issue-123.md) · [#124](M04/issue-124.md) · [#217](M04/issue-217.md) · [#125](M04/issue-125.md) |
| [Rust M5 · Assignment lifecycle and audit ordering](M05/spec.md) | Conditional | [#126](M05/issue-126.md) · [#127](M05/issue-127.md) · [#128](M05/issue-128.md) |
| [Rust M6 · Worker binding and protected execution](M06/spec.md) | Conditional | [#129](M06/issue-129.md) · [#130](M06/issue-130.md) |
| [Rust M7 · Commissioning and finding publication](M07/spec.md) | Conditional | [#131](M07/issue-131.md) · [#132](M07/issue-132.md) |
| [Rust M8 · Python and JavaScript clients](M08/spec.md) | Conditional | [#133](M08/issue-133.md) · [#134](M08/issue-134.md) · [#135](M08/issue-135.md) |
| [Rust M9 · Integration and recovery parity](M09/spec.md) | Conditional | [#136](M09/issue-136.md) · [#137](M09/issue-137.md) · [#138](M09/issue-138.md) · [#139](M09/issue-139.md) · [#140](M09/issue-140.md) |
| [Rust M10 · Default runtime and rollback](M10/spec.md) | Conditional | [#141](M10/issue-141.md) · [#142](M10/issue-142.md) · [#143](M10/issue-143.md) |
