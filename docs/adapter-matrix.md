# What each provider adapter enforces

[Issue #267](https://github.com/tyree88/ephemeral-agents/issues/267) · [Contract and printer](../tests/adapter_matrix.py) · [Kubernetes adapter](../examples/example-app/README.md#prove-a-task-scoped-status-read) · [PostgreSQL adapter](../examples/postgres/README.md#check-the-matrix)

Two adapters are held to one contract of 13 lines. This page says what a real run of each one showed. It is a statement about these two adapters at the exact versions below. It is no certification, and it says nothing about another provider, version or commit.

| Word | Meaning |
| --- | --- |
| **enforced** | In a run against the real provider, every row that this line needs was present and passed, with the counts that the contract asks for. |
| **partially enforced** | The same, and the run leaves out a part that the note names. |
| **observed only** | The run saw it, but the count is ours and not the provider's. |
| **unsupported** | The adapter has nothing that this line could be about. The note says why. |
| **unverified** | There is no evidence: no run, a row that is absent or failed, or a result from another engine or adapter. |

## The matrix

This is the printed result for `c55a23d8d42c546203143d62bf41861bb9a27eed`. The commit that put it here changes only documents, so the code of both runs is the code of that commit.

| The contract | Kubernetes read | PostgreSQL write |
| --- | --- | --- |
| 1. Only the verified worker that a grant names can use it | enforced | enforced |
| 2. The grant fixes the action, resource and route | enforced | partially enforced |
| 3. The decision comes before the provider call | enforced | enforced |
| 4. Only the approved output leaves | enforced | enforced |
| 5. A second check comes before the release | enforced | enforced |
| 6. An expired grant stops, and an unrelated task goes on | enforced | enforced |
| 7. An ended task stops, and an unrelated task goes on | enforced | enforced |
| 8. A bypass attempt fails, and the count would notice one | enforced | enforced |
| 9. Loss of the engine stops every call | partially enforced | partially enforced |
| 10. Loss of the adapter or the provider delivers nothing | partially enforced | partially enforced |
| 11. The provider itself counts one call for each admitted one | enforced | enforced |
| 12. The provider itself counts the committed effects | unsupported | enforced |
| 13. An unknown outcome is not repeated blindly | unsupported | partially enforced |

Kubernetes read:

- Engine `c55a23d8d42c546203143d62bf41861bb9a27eed`. Kubernetes v1.37.4+k3s1, `rancher/k3s@sha256:df13d70f3ae9f8b4fc60516ef6c78d6f7da7367e41016611ed9a7f2e9b804f9a`. Python 3.12.3. 2026-12-27T14:35:42+00:00.
- `PYTHONPATH=.:examples/example-app/runtime python3 -B examples/example-app/test/task_status_live.py --record FILE`: 38 rows, 0 failed.
- SHA-256: `task_status.py` `b548356f1d7324d77ec80d7dfcdfff979fe5cb49d3a24dd45b2f6ec8630ed346`, `cluster.py` `1070bb0873c6674467b2a0b9635b6769ca4eea35262f49958c90eeced3b8129e`, `task_status_live.py` `4700a57660fc38443664925bfa0225794a3575fb4b24f56a2436699a055bb677`
- Line 9, partially enforced: The run ends the host. It does not kill the process, which holds the engine and the adapter together.
- Line 10, partially enforced: The run stops the API server and pins another certificate. The adapter alone cannot be lost, because it runs in the process of the engine.
- Line 12, unsupported: The adapter only reads, so it commits nothing.
- Line 13, unsupported: A read commits nothing, so no effect can stay unknown.

PostgreSQL write:

- Engine `c55a23d8d42c546203143d62bf41861bb9a27eed`. PostgreSQL 17.10, `postgres:17-alpine@sha256:742f40ea20b9ff2ff31db5458d127452988a2164df9e17441e191f3b72252193`. Python 3.12.3. 2026-12-27T14:36:10+00:00.
- `PYTHONPATH=.:tests python3 -B -m examples.postgres.prove --record FILE`: 27 rows, 0 failed.
- SHA-256: `store.py` `3184844fbcaa9e26141da461deec8fed7c2bb9111375fc62f661004ca2cdfd46`, `fixture.py` `585068bb724e0869585acf5ad7367a8c1209eb78082c893ffb7e0b9b44bab253`, `prove.py` `e8a493e3bb573679951162ae43a0a156eee4240bf5cf0aad633eb8e5aa463dc2`
- Line 2, partially enforced: The engine refuses a changed route label. The store does not read that label, so a store that points at another server is not noticed.
- Line 9, partially enforced: The run ends the host. It does not kill the process, which holds the engine and the adapter together.
- Line 10, partially enforced: The run pauses the database, and once makes the client's call fail before it is sent. The adapter alone cannot be lost, because it runs in the process of the engine.
- Line 13, partially enforced: Only for the same grant, only with the review policy that the run sets, and only while the host runs, because it keeps the failure in memory. A new grant can write again.

## What the words do not say

- **Mediated access, not revoked credentials.** After a task ended, each adapter's own credential still works, and each run measures that: Kubernetes with the adapter's token, PostgreSQL with the writer's password in the row "the same write of A without the engine". The engine, the adapter and the worker's missing network stand between a task and that credential.
- The PostgreSQL route is a label that the host writes. The engine compares it with the grant, but `store.py` does not read it. The Kubernetes adapter does read the targets that its route names.
- The Kubernetes server is a throwaway k3s API server with made-up objects and no pods. The PostgreSQL server is a throwaway container with two made-up rows. Both ran on one arm64 Mac with Docker 29.10.1.
- The counts of Kubernetes requests come from the API server's own audit log. For PostgreSQL, the requests come from the server's own log, which records a `commit_write` call when it starts. So a call that is held or rolled back still counts, and `pg_stat_statements`, which skips a call that fails, would not show it. The commits come from the ledger table `writes` and the rows of `records`, which the administrator reads over a connection of their own. The counts of admitted calls come from the engine's records.
- The ledger is a table of this adapter's schema. PostgreSQL commits it in the same transaction as the effect, but a bug in that schema would show in the ledger and in the row alike.
- Two PostgreSQL rows lose the reply of a commit that did run. The run replaces the client's call for that one statement, after PostgreSQL ran it, with a timeout. PostgreSQL itself is real in both. For "the connection fails before the request", the run makes the client's call fail without sending it, so no network connection is cut. One row pauses the database container, and one holds a row lock from another session.
- The run sets `authorization.COMMIT_WAIT` to 5 seconds for the row that holds a write, as `test_cancel.py` does, because starting `psql` can take longer than the default of 2.
- The printer trusts the file that a run wrote. It compares the hashes of the adapter's files and of its run. It knows the engine only by its commit stamp, so a local change of the engine's code after the export would not show. It does not know who made the run.

## Make it again

A result counts only for its own commit, so build one commit in a new directory. This needs Git, Python 3.12, Docker and [rustup](https://rustup.rs), which gets the pinned Rust version, and a network connection for the build. Put the full commit in place of `COMMIT`:

```sh
git clone https://github.com/tyree88/ephemeral-agents.git
mkdir adapter-run && git -C ephemeral-agents archive COMMIT | tar -x -C adapter-run && cd adapter-run
python3.12 -m venv .venv && .venv/bin/python -m pip install --no-deps ./rust/python
```

Stay in that directory. Each run takes about a minute:

```sh
PYTHONPATH=.:examples/example-app/runtime .venv/bin/python -B examples/example-app/test/task_status_live.py --record kubernetes.json
PYTHONPATH=.:tests .venv/bin/python -B -m examples.postgres.prove --record postgres.json
PYTHONPATH=.:tests .venv/bin/python -B tests/adapter_matrix.py kubernetes.json postgres.json
```

`--record` empties the file that it names, and only a finished run fills it. The file holds the names of the rows, their counts and whether they passed, with the versions and the date. It holds no token, password, address or value. A run without `--record`, or on another commit, does not fill a column. The printer exits 1 when a line is unverified, when a row failed or when the installed engine is not the commit of the tree.

CI runs the [logic of the contract](../tests/rust_adapter_cases.py) in the binding suite, with made-up rows, and checks that the printer certifies nothing without a real run. It contacts no provider.
