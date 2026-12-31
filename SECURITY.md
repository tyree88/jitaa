# Security Policy

JITAA (Just-in-Time Agent Access, formerly Ephemeral Agents) is a single-host reference implementation for task-scoped, revocable tool authorization. One host decides. Agents can connect to its dashboard from other machines over HTTPS ([deployment](docs/deploy.md)).

## Supported Versions

| Version | Supported |
| --- | --- |
| `0.1.x` | Security fixes and documentation updates for the local reference boundary |

## Reporting a Vulnerability

**Do not open a public GitHub issue for suspected security bypasses or vulnerabilities.**

Report vulnerabilities privately through GitHub Private Vulnerability Reporting:

- [Report a vulnerability](../../security/advisories/new) (or open the repository's **Security → Advisories → Report a vulnerability** page).

Please include:

1. Exact commit SHA (and `_rust_authority.BUILD` if using the Rust engine).
2. Engine and host mode (`engine="python"`, `engine="rust"`, standalone `ephemeral-service`, or SQLite fixture).
3. Minimal reproduction script using synthetic data only (no real credentials or customer payloads).
4. Expected vs. observed provider call counts, release outcomes, and redacted audit events.
5. Impact summary.

## Security Scope and Trust Boundaries

Reports **within** the claimed `0.1.x` boundary include:

- An unapproved, expired, cancelled, suspended, wrong-resource, or wrong-worker call reaching a mediated provider.
- A result released to a worker after cancellation, expiry, or recipient mismatch occurred before the release check.
- A bearer handle, provider credential, or unapproved raw payload leaking into redacted audit traces or generic worker denials.
- A deployed dashboard (`EA_PUBLIC_URL`) that shows or changes anything of an owner without a sign-in, accepts an ended app key, or returns the access token of a tool.
- A mixed Python/Rust build loading silently when built from `git archive` (`PFL-198`).
- A regression that allows a write commit after an acknowledged revocation when the store implements `revoke`.

Explicit architectural assumptions and documented non-goals (see [ARD.md](dev-docs/ARD.md), [docs/architecture-principles.md](docs/architecture-principles.md), and [PITFALLS.md](dev-docs/PITFALLS.md)):

- **App keys are bearer secrets.** Whoever holds the key of an app can connect as it and ask for reads. The key alone reads nothing. Access tokens of tools are stored in plain text in a file that only the account of the dashboard can read.
- **Trusted host assumption.** JITAA is not a multi-tenant hosted service and does not sandbox hostile code sharing host privileges.
- **No bypass protection for unmediated credentials.** If a worker holds direct provider credentials or network access around the protected tool, the tool cannot enforce revocation.
- **Mediated provider tokens stay live.** Mediated adapters hold host-managed credentials as an outer bound and do not revoke provider-issued tokens.
- **No recall of delivered data.** Revocation stops future calls and withholds unreleased results; it cannot retract data already delivered or effects already committed.
- **Late writes.** A write already past its commit check can land after access ends. Expiry does not wait for it. Other endings wait at most `COMMIT_WAIT` (2 s); that bounds the host's wait, not the effect. On stores without `revoke` the ending is then acknowledged and the write, kept as a failure, may still land later. A store with `revoke` is asked to refuse it; access still ends, but the ending call, except a worker's surrender, raises `Unconfirmed` until the outcome is known ([P07](docs/architecture-principles.md#p07)).
- **Single-host scope.** Multi-host distributed revocation, a hosted multi-tenant service, single sign-on, and production cloud federation are outside the `0.1.x` local reference.
