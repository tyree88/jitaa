# Security and code-quality gates

The product is a private local reference implementation. These checks complement
the Rust/Python authorization tests and independent exact-head review; none
proves correct authorization on its own. Keep the existing eight release checks.
All work goes to dev; only the maintainer approves and merges main.

## CI additions (staged)

The `Security and quality` workflow runs on PRs targeting dev and main and on
main pushes. It has only contents-read permission, no write access, no account
tokens, no SARIF upload requirement and no paid scanner subscription. GitHub
runner minutes still count toward the private repository's plan.

| Check | Purpose | Execution |
| --- | --- | --- |
| security-opengrep | First-party security patterns | OpenGrep 2.2.0, verified release asset and pinned Ubuntu image; public security-audit rules downloaded, digest logged, tracked candidate read-only, no networking or credentials, metadata-only findings |
| security-secrets | Credentials and tokens | Gitleaks 8.30.1; exact SHA-256 asset, redacted candidate tree and introduced commit history |
| security-dependencies | Known dependency vulnerabilities | OSV-Scanner 2.8.1, verified asset; all tracked supported lockfiles, offline matching with current public advisory databases |
| security-workflows | CI and supply-chain unsafe patterns | zizmor 1.33.1, verified asset, offline GitHub workflow audit |
| SonarQube Cloud quality gate | Maintainability, reliability, duplication, security hotspots | Free plan supports 50K private source LOC and PRs targeting main. Use automatic analysis through the narrowly scoped Sonar GitHub App first; no CI token. `.sonarcloud.properties` establishes source/test classification. |

Do not enable SonarQube Cloud until the owner authorizes access to this exact
private repo, verifies the free-tier quota and selects only this repository.
Confirm an actual PR decoration, exact revision, analysis scope, baseline
and quality gate before requiring it. Automatic analysis does not import
test coverage. Do not invent a coverage report; a later CI scanner route
needs real Python, Rust and JavaScript coverage and a safe credential design.
Never enable both analysis modes on one project. A tool-free hosted quota
may change; no paid upgrade without approval.

Do not stack Snyk or Aikido immediately. Their SCA/SAST/secrets overlap the
checks above, free private quotas/feature scopes are limited, and SaaS access
would create another private-code boundary. Revisit only to close a concrete gap.
GitHub Advanced Security code-scanning features for private repositories may
require paid licensing; these standalone jobs do not depend on it.

## Scanner selection at 4c6fffff973891d26ab9493087166f258566c79b

On December 25, both scanners ran three times against the same archived dev
commit, public rule-pack SHA-256
`ad8026f1e25f3150466cd2c1c0097dac8e0c099c5118d7dcd0eed28cbc0e4bcf`,
and isolated ARM64 Linux containers with four CPU and 4 GiB limits.

| Metric | OpenGrep 2.2.0 | Semgrep CE 1.183.0 |
| --- | --- | --- |
| Median wall time | 1.91 s | 5.64 s |
| Files reported scanned | 228 | 227 |
| Findings and errors | 1, 0 | 1, 0 |
| Cross-file Rust/Python positive controls | 2/2 | 0/2 |
| Safe controls flagged | 0 | 0 |

Both found the same TLS warning; the extra OpenGrep target was a PNG, not
additional source coverage. Actual scan returned no cross-file languages with
this public rule pack. Separate local positive/negative fixtures verified
cross-file analysis with explicitly enabled Python and Rust taint rules; the
fixtures demonstrate scanner behavior, not production authorization proof.
Prefer one primary scanner. Add reviewed project-specific rules for authority
boundaries only when their real negative controls prove useful. OpenGrep's
LGPL engine and local operation do not remove the obligation to review rule
licenses or keep source isolated. Do not enable autofix. The 2.2.0 asset fixes
[GHSA-6m8v-5hp8-q8qm](https://github.com/opengrep/opengrep/security/advisories/GHSA-6m8v-5hp8-q8qm).

The final Linux x86 workflow command (run under Docker on the Mac) scanned
231 candidate files with one TLS finding, zero scan errors and exit 1. Offline
zizmor also returned zero findings on the three workflows. The failing
security result is intentional until triage, not a passed release gate. GitHub
runner execution and independent exact-head review are still required.

## Earlier baseline at 7440a29dc9df0b08e5a88d152063eb58bb372b26

Real, read-only runs on an isolated checkout (December 25, 2026):
- Semgrep CE security-audit: 227 tracked files scanned, 1 warning, 0 scan
  errors; official image with network disabled also scanned 230 files after
  the CI additions, 1 warning, 0 errors. The specific warning is low-confidence
  `httpsconnection-detected` in `examples/example-app/runtime/task_status.py:43`.
  TLS context is created at 35–36 using TLS_CLIENT and configured CA; verify
  hostname/certificate rejection in the real Kubernetes test before a narrow
  exception. No global suppression.
- Gitleaks: 2 generic-api-key matches in both candidate and introduced history
  in `tests/legacy.sql:2` and `tests/legacy-signed.sql:2`. Test
  `test_legacy_resumption_at_restart` loads exported synthetic event rows.
  Confirm these values are non-usable fixtures before an exact documented
  exception. Never print matches or suppress all test files.
- OSV: four Cargo.lock files and example-app/package-lock.json scanned;
  no known vulnerabilities returned by the downloaded advisory databases.
  Python build/runtime dependencies without a supported lockfile and
  container OS packages are **not** covered by that result.
- zizmor: no findings in the existing two workflows or the staged workflows
  via offline mode. Online-only checks remain unverified.
- Estimated 26.3K source nonblank/noncomment LOC; approximately 54.2K including
  tests. Sonar's own count and organization-wide quota remain unverified.

## Rollout and acceptance

1. Independent review of this separate feature PR; merged release PR #317
   remains unchanged. Check pinned scanner assets and container digest, safe
   source handling, and truthful result reporting.
2. Run the four standalone jobs on the feature PR. Finding or scanner error
   must fail its job, not be converted to success. Resolve or explicitly review
   the known findings with the smallest possible exception bound to file,
   rule and exact reviewed content; retain owner/rationale/evidence/retest.
3. Connect the authorized project to SonarQube Cloud, verify the free account,
   configure PR target main, perform an actual quality gate analysis.
4. Authorize requiring the four named GitHub jobs and actual Sonar check on
   main only after a real pass and negative-control proof. Preserve all
   existing requirements; do not merge main or change rules without approval.
   Re-pin exact SHA after dev moves. Require fresh independent semantic review
   in addition to these static and dependency checks.
5. Rollback by reverting only these workflow/config changes, disconnecting
   the authorized Sonar project (if created), or with maintainer approval
   removing only the new required context. Never weaken inherited checks.

## Product and factory security roadmap

| Priority | Control | Proof required |
| --- | --- | --- |
| P0 | Exact-commit protected releases and trusted independent alignment review | Candidate changes cannot self-approve; CI checks, PRD/North Star/principles/pitfalls and actual evidence agree; maintainer final merge |
| P0 | Factory workload identity, unique roles and scoped tokens | Short-lived OIDC, repo/commit/event binding, no PAT sharing, review cannot write, builder can only write isolated branch; publisher cannot be forged by candidate workflow |
| P0 | Prompt-injection and secret boundaries | Treat issue/PR/doc contents as data, enforce tools/egress outside model, adversarial issue cannot trigger privileged action, no raw secrets in logs or memory |
| P0 | Release and agent kill switch, budget/reservation, deduplication | Replay/rerun/duplicate events cannot spawn duplicate spend/work; cancel and revoke verified, no stale green status |
| P1 | Security regression tests and real negative controls | Removal of an authorization guard fails tests; reject no bypass, start/end/expiry races, delegation fan-out, unknown effects, cross-browser wrong-item revocation |
| P1 | Dependency and supply-chain hardening | Versatile SBOM for actual shipped package, lockfiles and hashes, pinned actions/images, reproducible package, verify artifact provenance/attestation. Scan final container images if built |
| P1 | Signed/trusted evidence and observability | Exact issue/PR/head/version/session/run/decision correlation; distinguish admission, actual provider effect, release; redaction, bounded retention, independent security evidence |
| P1 | Agent factory evals and curated memory | Independent adjudication, false-ready regression set, no synthetic success, read-only reference memory with reviewed lesson provenance; no authority derived from memory |
| P2 | Threat model and adversarial integration/tenant testing | Real protected SDK/provider calls, independent tenant/task isolation, uncertain outcomes, recovery/fail closed; external live integration only with separate authorization |
| P2 | Vulnerability intake and triage | Owner, severity, reproducer, remediation deadline, evidence; narrow expiring exceptions, no broad ignores; credentials rotated if actual exposure |
| P2 | Coverage trends and quality metrics | Real line/branch coverage and security-critical mutation tests across Rust/Python/JS; no invented metrics; speed, reliability, defect/rework trends |

Primary references:
- [OpenGrep v2.2.0](https://github.com/opengrep/opengrep/releases/tag/v2.2.0)
- [OpenGrep rule and interfile guidance](https://github.com/opengrep/opengrep/blob/main/docs/interfile/05-cli-and-tools.md)
- [Semgrep CE CI comparison](https://docs.semgrep.dev/deployment/oss-deployment)
- [Gitleaks](https://github.com/gitleaks/gitleaks)
- [OSV offline scan](https://google.github.io/osv-scanner/usage/offline-mode/)
- [zizmor](https://docs.zizmor.sh/usage/)
- [SonarQube Cloud Free](https://docs.sonarsource.com/sonarqube-cloud/administering-sonarcloud/managing-subscription/subscription-plans)
- [Sonar analysis scope](https://docs.sonarsource.com/sonarqube-cloud/managing-your-projects/project-analysis/setting-analysis-scope)
