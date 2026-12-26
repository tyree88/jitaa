# GitHub Issues

Track specs and tasks in [tyree88/ephemeral-agents](https://github.com/tyree88/ephemeral-agents/issues). Confirm the remote with `git remote -v`. The [Roadmap](https://github.com/users/tyree88/projects/2/views/1) and [Next work](https://github.com/users/tyree88/projects/2/views/2) views display the same native issues; they do not override issue or PRD scope. If the project view is unavailable, use GitHub Issues directly.

## Select one eligible issue

- Find candidates with `gh issue list --state open --label 'readiness: next' --limit 100`. This label identifies the next scoped candidate, not authorization to implement. Read the issue and comments with `gh issue view NUMBER --comments`; check parent and incoming/outgoing native dependencies with the commands below. Also check written dependencies and the actual evidence that prerequisites are satisfied.

  ```sh
  gh api repos/tyree88/ephemeral-agents/issues/NUMBER/parent
  gh api repos/tyree88/ephemeral-agents/issues/NUMBER/dependencies/blocked_by
  gh api repos/tyree88/ephemeral-agents/issues/NUMBER/dependencies/blocking
  ```

  No parent is acceptable for a top-level issue; unavailable dependency data is not proof that no blockers exist.
- Check its milestone, type, readiness and target branch. Do not pick an umbrella tracker, evidence-review ticket, blocked/deferred or optional work as an implementation task. Human gates require the maintainer's decision. When no eligible, authorized issue remains, report the blocker or ask for the next scope rather than inventing work.
- Read the relevant PRD outcome, architecture principles (P IDs) and pitfalls (PFL IDs); then confirm exact implementation boundaries and acceptance evidence. Search existing tickets and plan IDs before creating new work. Retain the approved implementation scope.
- Before branching, check the assignee, latest handoff and open PRs including drafts. Run `gh pr list --state open --limit 100` and compare `gh pr diff NUMBER --name-only` with the files you expect to edit or test. A shared account can represent several builders. If the issue already has a builder, files overlap or ownership is unclear, stop and coordinate before starting.

## Prove the outcome

- For access changes, show an allowed call, a denied attempt and independent work that still succeeds. Count calls at the provider and check what actually reached the worker. A withheld response alone cannot prove that a write had no effect. Label fixtures, skipped checks and unknown effects explicitly. A synthetic pass cannot establish live compatibility.
- Follow the [review and release rules](../../AGENTS.md#branches-and-releases). Record the base, head and tested merge with the results. After merge, check the actual `dev` revision against the issue's acceptance criteria.

## Maintain metadata and evidence

- Publish only authorized specs/tasks with `gh issue create --title TITLE --body-file FILE`. Use an applicable native milestone and type; link the parent spec and real prerequisites natively, with a `Blocked by: #NUMBER` line as fallback. Keep plan IDs and acceptance checks. Track readiness separately from triage (see [triage labels](triage-labels.md)). Branch from `dev` when work begins; `target: dev` is not an existing branch or permission to create one. Trackers and standalone approval gates do not need artificial milestones.
- Use `gh issue edit NUMBER --add-label LABEL` or `--remove-label LABEL` to maintain approved metadata. Move an issue to Todo/next only when scope and dependencies justify it; mark in progress or in review only when work actually reaches that stage. After verification, record exact dev evidence and reassess outgoing dependencies from the issue; if authorized closure is still pending, preserve the blocker and ask for the maintainer decision. Check whether eligible siblings share implementation or test files. Sequence those serially unless explicitly coordinated. Do not automatically start the next issue.
- Record exact commit, commands, observed pass/fail/skip results, limitations, relevant pitfalls and independent review in the PR and issue. A merge to `dev` is **dev verification** only when the issue's checks pass. Do not imply a release to `main` or mark unproved provider paths supported. Keep release-dependent issues open pending maintainer release; manually close a dev-only issue only when its scope explicitly permits closure at that boundary, the acceptance evidence is complete and closure is authorized. Never close based solely on a PR merge or a readiness label.
- Update the applicable PRD verification row only when its stated outcome is proved; retain completed outcomes and link evidence. A verified child issue is not proof of its parent outcome. If a PRD update lies outside an issue's allowlist, request a scoped documentation follow-up; do not expand the code PR. GitHub Issues owns live delivery status. The build plan and issue define implementation scope/order. Use synthetic data and redact credentials from all public evidence.

**PRs as a request surface: no.**
