# Five Ephemeral Agents interface studies

Open [index.html](index.html) directly. Use the bottom switcher or keys 1–5. Each view starts a separate synthetic comparison of two workers reading region metadata from bucket alpha.

- **Orbit** lets you select a worker and scrub through the replay.
- **Timeline** lets you drag the red marker across the invocation and release checks. If two events coincide, the check happens first.
- **Passes** shows individual approvals. Flip a pass to see the scope and result.
- **Relay** runs a fresh comparison when a switch changes. Try revoking Agent A during a lookup.
- **Dossier** reconstructs each decision and exports its simulated record locally as JSON.

Each change starts a new hypothetical run with the same display IDs. A switch never restores a revoked assignment in the authorization runtime. These views use the [existing simulation](../simulation.js) for final outcomes. The twelve-second replay, graphic traces and event times are illustrative. They do not represent measured storage traffic, real permissions or a live authority.

The examples focus on [P03–P07](../../../docs/architecture-principles.md#p03). After the [Playground dependencies](../../example-app/README.md) and Playwright browser are installed, run `node check.cjs` here. Set `CHANNEL=chrome` to use installed Chrome. The optional first argument is a directory with standalone HTML exports.
