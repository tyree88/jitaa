## Branches and releases

All work goes to `dev` by pull request. `main` holds releases and accepts only `dev`. There is no staging branch until Rust runs as its own service.

1. Check [ownership and file overlap](docs/agents/issue-tracker.md#select-one-eligible-issue) before branching. Branch from the latest `dev`. Open the pull request with `gh pr create --base dev`, because GitHub suggests `main`. Stack on another open pull request only if you need its code, and point yours at `dev` once that one merges.
2. Before merging into `dev`, get a review from a second agent that wrote none of the change. The reviewer reads the current head commit, posts its findings as a pull request comment and names itself there. When nothing blocks the merge, the reviewer, never the author, marks that commit:

   ```sh
   gh api repos/tyree88/ephemeral-agents/statuses/<full-head-sha> -f state=success -f context=agent-review -f description="Reviewed by <agent>, not the author"
   ```

3. Merge into `dev` only when `agent-review` and every other check pass on the head commit. A new commit needs a new review and mark. Do not change another session's branch or pull request without its agreement.
4. A release is a pull request from `dev` to `main`. It also checks the source branch and runs the Docker and SPIRE suites (`release-source`, `release-docker`, `release-spire`). Only the maintainer, `tyree88`, approves and merges it. Agents never merge into `main`, even when every check passes. Use a merge commit, so `dev` and `main` keep one history.
5. `Closes #N` closes an issue only when the change reaches `main`.

GitHub refuses direct pushes, force pushes and deletion on both branches, and merges without the required checks. These parts rest on you, because agents and the maintainer share one account:

- GitHub would let an agent merge a release once its checks pass. Rule 4 is the only thing that stops it.
- GitHub cannot tell a reviewer from an author. Never set the review mark on your own work.
- A pull request can edit the workflows that check it. The reviewer reads every change under `.github/workflows` and confirms that no check became weaker.
- Checks do not rerun when `dev` moves. Record the current base, reviewed head and tested merge SHA. Before merging, confirm the base and head are still current and are the tested merge’s parents in that order. If the base moved, refresh your branch and rerun checks. Stop on a checkout mismatch or missing evidence. Runner admission alone cannot guarantee freshness at merge time. If the checks on `dev` fail after a merge, fix that before merging anything else.
- Never change or bypass the branch rules.

## Agent skills

### Issue tracker

Track specs and implementation tasks in GitHub Issues. Start from the [issue tracker](docs/agents/issue-tracker.md) and its next-work query; check native blockers and readiness before selecting a scoped, authorized issue. A tracker, optional experiment, or evidence-review item is not an implementation task.

### Triage labels

Use the five default triage roles and separate readiness labels. See [triage labels](docs/agents/triage-labels.md).

### Domain docs

Use one domain context for the repository. See [domain docs](docs/agents/domain.md).

### Product requirements

Use [PRD.md](PRD.md) as the product contract and long-term direction. Before implementing or reviewing an issue, read the relevant PRD outcome and linked GitHub issue, not unrelated requirements. Reference the product outcome and issue in the change review. When the stated outcome is demonstrably verified, update its PRD status and link the exact evidence; distinguish dev-only, released, skipped and unsupported behavior. Retain completed requirements. GitHub Issues and the build plan own the implementation scope and dependencies; do not start future PRD direction without a scoped, authorized issue.

### Foundational architectural principles

Read the [foundational architectural principles](docs/architecture-principles.md) before design, implementation or review. Identify the relevant P numbers and check the linked behavior against the current code. Preserve implemented guarantees, describe partial coverage precisely and keep proposals outside the current scope unless explicitly adopted. Surface conflicts with the [architecture requirements](ARD.md) before changing behavior. Update the shared principles and regression links when a guarantee or limitation changes.

### Engineering pitfalls

1. Before implementation, review [PITFALLS.md](PITFALLS.md) for the affected code and runtimes. Check whether the proposed change could reintroduce a known failure.
2. During implementation, record new failure modes and update existing rows when a cause, fix or limitation changes. Keep stable IDs and link the issue, PR and regression evidence. Mark missing or manual coverage explicitly.
3. In every PR review, report the relevant PFL IDs, checks run, results and remaining risks. If none apply, say so briefly. Follow the [maintenance guide](PITFALLS.md#checks-and-maintenance).
