# Ephemeral Agents operations prototype

Run `python3 -B build.py` here, then open `Operations.html` directly. An optional file path writes the self-contained export elsewhere. The builder uses the Python standard library and this checkout. The browser needs no server. The output is a read-only recording with a synthetic clock and synthetic data.

Start in Overview. Hover a worker or outcome to follow its paths, click to filter, or choose a request. Select the latest withheld inventory read. Open **Compare revocation timing** and change the timing. In the comparison, the residency worker requests the same resource after the owner revokes the inventory assignment.

## What the evidence covers

The builder runs four local worker processes through [Host](../../../workers.py), [Authority and MetadataTool](../../../authorization.py) and the [test provider](../../../tests/scenario.py). The 96 overview requests cover 24 assignments, two resources, denied scope changes, expiration and cancellation. The comparison uses three separate runs with fresh approvals. The same display keys in different runs are labels. Each record carries the actual assignment reference and request ID.

The interface labels an owner's cancellation as revocation. It shows only approved aliases, decision metadata and provider call counts. Worker names are illustrative. The chart connects one request to one outcome. Curvature encodes no timing information. UTC labels are simulated. The builder advances the clock during the provider callback, so these traces demonstrate ordering rather than latency or concurrent scheduling. The runtime's separate [threaded regression](../../../tests/test_authorization.py) exercises a paused lookup.

The UI cannot grant access, revoke a live assignment or verify a downloaded file. This example changes no runtime behavior. It illustrates [P03–P07](../../../docs/architecture-principles.md#p03) and preserves the distinctions in [PFL-009, PFL-011, PFL-039 and PFL-045](../../../PITFALLS.md) between target and scope, independent assignments, graph fit, and provider reads versus releases.

Run `node check.cjs` after building with the Playground's Playwright dependencies installed. Use `CHANNEL=chrome` for local Chrome or pass an alternative HTML path as the first argument.

## Design references

- [Agentrail on Product Hunt](https://www.producthunt.com/products/agentrail-2) led to [its request visualization](https://www.agentrail.co/). The useful mechanic is following the same event between levels of detail. Here, each path, inspector and JSON record resolve to one request ID.
- [Linear on Mobbin](https://mobbin.com/screens/186d053a-bfff-4742-8333-06cd35a58e5b) keeps properties beside activity. The inspector groups stable assignment fields separately from the chronological decisions and preserves the underlying list.
- [booleanSequence on Awwwards](https://www.awwwards.com/sites/booleansequence) changes a whole field with one input. Selecting a single outcome or changing revocation timing updates the corresponding evidence throughout the view.
- [TraceRocket on 21st.dev](https://21st.dev/@wrapcoders/components/tracerocket-reports-dashboard) pairs a report with its time scope. Here, time filtering applies to the chart, rows and full filtered export together.
