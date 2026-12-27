# What each provider adapter enforces

[Issue #267](https://github.com/tyree88/ephemeral-agents/issues/267) · [Contract and printer](../tests/adapter_matrix.py) · [Kubernetes adapter](../examples/example-app/README.md#prove-a-task-scoped-status-read) · [Notion adapter](../examples/notion/store.py)

Two adapters are held to one contract of 13 lines. This page says what a real run of each one showed. It is a statement about these two adapters at the exact versions below. It is no certification, and it says nothing about another provider, version or commit.

**Nobody has made the Notion run yet, so its column is unverified and the printer exits 1.**

| Word | Meaning |
| --- | --- |
| **enforced** | In a run against the real provider, every row that this line needs was present and passed, with the counts that the contract asks for. |
| **partially enforced** | The same, and the run leaves out a part that the note names. |
| **observed only** | The run saw it, but the count is ours and not the provider's. |
| **unsupported** | The adapter has nothing that this line could be about. The note says why. |
| **unverified** | There is no evidence: no run, a row that is absent or failed, or a result from another engine or adapter. |

## The matrix

This is the printed result for `25c391fcb0b8626943446535f1051b38b107bad1`. The commit that put it here changes only this page.

| The contract | Kubernetes read | Notion write |
| --- | --- | --- |
| 1. Only the verified worker that a grant names can use it | enforced | unverified |
| 2. The grant fixes the action, resource and route | enforced | unverified |
| 3. The decision comes before the provider call | enforced | unverified |
| 4. Only the approved output leaves | enforced | unverified |
| 5. A second check comes before the release | enforced | unverified |
| 6. An expired grant stops, and an unrelated task goes on | enforced | unverified |
| 7. An ended task stops, and an unrelated task goes on | enforced | unverified |
| 8. A bypass attempt fails, and the count would notice one | enforced | unverified |
| 9. Loss of the engine stops every call | partially enforced | unverified |
| 10. Loss of the adapter or the provider delivers nothing | partially enforced | unverified |
| 11. The provider itself counts one call for each admitted one | enforced | unverified |
| 12. The provider itself counts the committed effects | unsupported | unverified |
| 13. An unknown outcome is not repeated blindly | unsupported | unverified |

Kubernetes read:

- Engine `25c391fcb0b8626943446535f1051b38b107bad1`. Kubernetes v1.37.4+k3s1, `rancher/k3s@sha256:df13d70f3ae9f8b4fc60516ef6c78d6f7da7367e41016611ed9a7f2e9b804f9a`. Python 3.12.3. 2026-12-25T12:23:09+00:00.
- `PYTHONPATH=.:examples/example-app/runtime python3 -B examples/example-app/test/task_status_live.py --record FILE`: 38 rows, 0 failed.
- SHA-256: `task_status.py` `b548356f1d7324d77ec80d7dfcdfff979fe5cb49d3a24dd45b2f6ec8630ed346`, `cluster.py` `1070bb0873c6674467b2a0b9635b6769ca4eea35262f49958c90eeced3b8129e`, `task_status_live.py` `4700a57660fc38443664925bfa0225794a3575fb4b24f56a2436699a055bb677`
- Line 9, partially enforced: The run ends the host. It does not kill the process, which holds the engine and the adapter together.
- Line 10, partially enforced: The run stops the API server and pins another certificate. The adapter alone cannot be lost, because it runs in the process of the engine.
- Line 12, unsupported: The adapter only reads, so it commits nothing.
- Line 13, unsupported: A read commits nothing, so no effect can stay unknown.

Notion write:

- There is no result of a real run. The run: `PYTHONPATH=tests python3 -B -m examples.notion.prove --page "TARGET_LINK" --other "OTHER_LINK" --record FILE`

## What the words do not say

- **Mediated access, not revoked credentials.** After a task ended, the adapter's own token still reads the object, and the run measures that. The engine, the adapter and the worker's missing network stand between a task and that token.
- The Kubernetes server is a throwaway k3s API server with made-up objects and no pods, on one arm64 Mac.
- The counts of requests come from the API server's own audit log. The counts of admitted reads come from the engine's records.
- The printer trusts the file that a run wrote. It compares the hashes of the adapter's files and of its run. It knows the engine only by its commit stamp, so a local change of the engine's code after the export would not show. It does not know who made the run.

## Make it again

A result counts only for its own commit, so build one commit in a new directory. This needs Git, Python 3.12 and [rustup](https://rustup.rs), which gets the pinned Rust version, and a network connection for the build. Put the full commit in place of `COMMIT`:

```sh
git clone https://github.com/tyree88/ephemeral-agents.git
mkdir adapter-run && git -C ephemeral-agents archive COMMIT | tar -x -C adapter-run && cd adapter-run
python3.12 -m venv .venv && .venv/bin/python -m pip install --no-deps ./rust/python
```

Stay in that directory. The Kubernetes run needs Docker and takes about half a minute:

```sh
PYTHONPATH=.:examples/example-app/runtime .venv/bin/python -B examples/example-app/test/task_status_live.py --record kubernetes.json
PYTHONPATH=.:tests .venv/bin/python -B tests/adapter_matrix.py kubernetes.json
```

The maintainer fills the Notion column with one run in their own terminal, in the same directory. The top of [`prove.py`](../examples/notion/prove.py) says how to prepare the test workspace, and what to delete afterwards. Keep the quotes around the two links:

```sh
PYTHONPATH=tests .venv/bin/python -B -m examples.notion.prove --page "TARGET_LINK" --other "OTHER_LINK" --record notion.json
PYTHONPATH=.:tests .venv/bin/python -B tests/adapter_matrix.py kubernetes.json notion.json
```

It asks for the token at a hidden prompt. If it stops early, it says which status to set back by hand. `--record` empties the file that it names, and only a finished run fills it. The file holds the names of the rows, their counts and whether they passed, with the versions and the date. It holds no token, workspace, page or answer of Notion. A run without `--record`, or on another commit, does not fill the column.

At best that run gives six lines "enforced", five "partially enforced" and two "observed only", because our own relay counts the requests to Notion and the updates that landed.

CI runs the [logic of the contract](../tests/rust_adapter_cases.py) in the binding suite, with made-up rows, and checks that the printer certifies nothing without a real run. It contacts no provider.
