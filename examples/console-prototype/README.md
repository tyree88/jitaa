# Ephemeral Agents console prototype

Open [index.html](index.html) directly in a browser. The map, assignment inspector and decision log share an in-memory simulation. Reload to reset it. No server or installation is required.

1. Choose **Run both reads**. Agent A is denied before storage. Agent B gets one provider read and a release.
2. Select **Agent B**, then **Test read** and **Revoke during read**. Open the **Withheld** decision to see the difference between invocation and release.
3. Choose **New assignment**, approve a one-minute duration, then go to **Assignments** and advance one minute. The original assignment remains revoked.

The demo illustrates [P03–P07](../../docs/architecture-principles.md#p03) using synthetic events. It models owner cancellation as “Revoked” in the interface. Time advances on actions. The mock does not authenticate users, enforce permissions, call a provider or read the Playground’s journal. It shows the latest assignment per worker on the map. Earlier assignments remain inspectable in the other views.

Run `node --test simulation.test.cjs` from this directory to check the simulation.
