Part of #201 · [Operations M2 · Govern discovery and approval](https://github.com/tyree88/ephemeral-agents/milestone/19) · OPS04

Blocked by: #203, #204

## Scope

Apply the platform’s capability discovery policy to the intersection of the verified worker’s commission and fresh owner-connected feeds. Keep the owner’s machine scan, the connection’s metadata sync and worker discovery distinct. Reuse the existing task planner and SDK listing operations.

## Acceptance

- [ ] Scanning saved settings starts no MCP process and runs no Kubernetes auth plugin. An approved connection can sync metadata without granting an agent a protected read.
- [ ] Workers with different permissions receive different lists from the same inventory, including connection metadata, tool names, counts and hints. Hidden and unknown entries disclose the same worker-facing information.
- [ ] Ask about an unhealthy deployment without preselecting one. A permitted worker can propose a matching UID. The worker cannot see unrelated metadata or obtain status, logs, tool output or a handle through discovery.

## Verification

Compare client-visible listings for two workers against a controlled multi-source inventory. Record deltas for metadata and protected reads independently. Repeat with a stale feed and a worker with no discovery permission.

Record the tested revision, repeatable steps, expected and observed outcomes and remaining limits. Use synthetic names and redact private values from all public evidence.

## Platform references

Stories 8–12, 22 in #201 · RQ2, RQ5 · T20 · P12, P14, P38 · PFL-166, PFL-172, PFL-173