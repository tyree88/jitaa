# Triage Labels

The skills speak in terms of five canonical triage roles. This file maps those roles to the actual label strings used in this repo's issue tracker.

| Label in mattpocock/skills | Label in our tracker | Meaning                                  |
| -------------------------- | -------------------- | ---------------------------------------- |
| `needs-triage`             | `needs-triage`       | Maintainer needs to evaluate this issue  |
| `needs-info`               | `needs-info`         | Waiting on reporter for more information |
| `ready-for-agent`          | `ready-for-agent`    | Specified for an agent; check readiness and blockers  |
| `ready-for-human`          | `ready-for-human`    | Requires a human decision or implementation            |
| `wontfix`                  | `wontfix`            | Will not be actioned                     |

When a skill mentions a role (e.g. "apply the AFK-ready triage label"), use the corresponding label string from this table.

## Readiness is separate from triage

| Label | Meaning |
| --- | --- |
| `readiness: next` | Next scoped candidate; verify dependencies and obtain authorization before implementation. |
| `readiness: blocked` | Prerequisite or earlier delivery stage must finish first. |
| `readiness: evidence-review` | Reconcile earlier PR evidence against acceptance; do not rebuild or close on assumption. |
| `readiness: optional` | Experimental or conditional route, not a required release gate. |
| `readiness: tracker` | Umbrella or index; no implementation by itself. |
| `readiness: human-gate` | Maintainer decision or separate approval required. |

Use one readiness label per open issue, preserve the applicable triage roles, and use native dependencies for actual blockers. Neither readiness nor triage grants authority to implement. `target: dev` records the intended merge target, not a pre-created feature branch. The status field reflects actual work, and only verified acceptance at the agreed boundary warrants completion.
