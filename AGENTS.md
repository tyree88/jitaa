## Branches and releases

`dev` is the default branch. All work enters `dev` by pull request. `main` holds releases and accepts only `dev`. If we need staging later, validate the release candidate in an environment without adding a permanent branch. A merge to `main` alone does not prove deployment.

1. Check [ownership and file overlap](docs/agents/issue-tracker.md#select-one-eligible-issue) before branching. Branch from the latest `dev`. Set the target explicitly with `gh pr create --base dev`. Stack on another open pull request only if you need its code, and point yours at `dev` once that one merges.
2. Before merging into `dev`, get a review from a second agent that wrote none of the change. The reviewer reads the current head commit, posts its findings as a pull request comment and names itself there. When nothing blocks the merge, the reviewer, never the author, marks that commit:

   ```sh
   gh api repos/tyree88/jitaa/statuses/<full-head-sha> -f state=success -f context=agent-review -f description="Reviewed by <agent>, not the author"
   ```

3. Merge into `dev` only when `agent-review` and every other check pass on the head commit. A new commit needs a new review and mark. Do not change another session's branch or pull request without its agreement.
4. A release is a pull request from `dev` to `main`. It also checks the source branch and runs the Docker and SPIRE suites (`release-source`, `release-docker`, `release-spire`). Only the maintainer, `tyree88`, approves and merges it. Agents never merge into `main`, even when every check passes. Use a merge commit, so `dev` and `main` keep one history.
5. Use `Refs #N` in pull requests and commits. Closing keywords and linked pull requests can close issues on merge to `dev`. Keep release-dependent issues open through the maintainer's release and follow the [evidence and closure rules](docs/agents/issue-tracker.md#maintain-metadata-and-evidence).

**GitHub rules.** Both branches require pull requests, merge commits and the five [offline checks](.github/workflows/offline.yml). Both block direct pushes, force pushes and deletion. `dev` also requires an up-to-date branch and the `agent-review` status. `main` adds the three [release checks](.github/workflows/release.yml) and restricts updates to repository admins. It does not require an up-to-date branch or `agent-review`.

**Reviewer and maintainer responsibilities.** Neither branch requires a native approving review, except for a Copilot pull request that is not attributed to a person. Agents and the maintainer share one account.

- The admin restriction cannot distinguish an agent using the maintainer's account from the maintainer. Only the maintainer may approve and merge a release.
- The `agent-review` status has no required publisher. It cannot prove reviewer independence. Never set the review mark on your own work.
- A pull request can edit the workflows that check it. The reviewer reads every change under `.github/workflows` and confirms that no check became weaker.
- A push to `dev` triggers its own checks. It does not automatically rerun checks on open pull requests targeting `dev`. Record the current base, reviewed head and tested merge SHA. Before merging, confirm the base and head are still current and are the tested merge’s parents in that order. If the base moved, refresh your branch and rerun checks. Stop on a checkout mismatch or missing evidence. Runner admission alone cannot guarantee freshness at merge time. If the checks on `dev` fail after a merge, fix that before merging anything else.
- Agents never push a `v*` tag, which publishes the Python packages, and never approve a `pypi-*` environment.
- Never change or bypass the branch rules.

## Build and test

[CONTRIBUTING.md](CONTRIBUTING.md#local-checks-before-opening-a-pull-request) lists the setup and the checks for each part of the repository. Run the ones for the code you change.

## Build for production

Do not simulate, mock or fake functionality, or build it only in theory. Always build the real thing, ready for production.

- Work is done when it ran against the real thing: the real engine, tool, model or platform. A test with a scripted model or a stand-in service does not count as that proof.
- If a real run needs a key, money or access that you do not have, ask the maintainer for it. Until it ran, keep the work open and name what was not real in the pull request.

## Agent skills

### Issue tracker

Track specs and implementation tasks in GitHub Issues. Start from the [issue tracker](docs/agents/issue-tracker.md) and its next-work query; check native blockers and readiness before selecting a scoped, authorized issue. A tracker, optional experiment, or evidence-review item is not an implementation task.

### Triage labels

Use the five default triage roles and separate readiness labels. See [triage labels](docs/agents/triage-labels.md).

### Domain docs

Use one domain context for the repository. See [domain docs](docs/agents/domain.md).

### Product requirements

Use [PRD.md](dev-docs/PRD.md) as the product contract and long-term direction. Before implementing or reviewing an issue, read the relevant PRD outcome and linked GitHub issue, not unrelated requirements. Reference the product outcome and issue in the change review. When the stated outcome is demonstrably verified, update its PRD status and link the exact evidence; distinguish dev-only, released, skipped and unsupported behavior. Retain completed requirements. GitHub Issues and the build plan own the implementation scope and dependencies; do not start future PRD direction without a scoped, authorized issue.

### Foundational architectural principles

Search the [foundational architectural principles](docs/architecture-principles.md) before design, implementation or review. The file is long, so read the sections for the affected area, not the whole file. Identify the relevant P numbers and check the linked behavior against the current code. Preserve implemented guarantees, describe partial coverage precisely and keep proposals outside the current scope unless explicitly adopted. Surface conflicts with the [architecture requirements](dev-docs/ARD.md) before changing behavior. Update the shared principles and regression links when a guarantee or limitation changes.

### Engineering pitfalls

1. Before implementation, search [PITFALLS.md](dev-docs/PITFALLS.md) for the affected files, features and runtimes. The file is long, so read the matching rows, not the whole file. Check whether the proposed change could reintroduce a known failure.
2. During implementation, record new failure modes and update existing rows when a cause, fix or limitation changes. Keep stable IDs and link the issue, PR and regression evidence. Mark missing or manual coverage explicitly.
3. In every PR review, report the relevant PFL IDs, checks run, results and remaining risks. If none apply, say so briefly. Follow the [maintenance guide](dev-docs/PITFALLS.md#checks-and-maintenance).
