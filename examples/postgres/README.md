# Revoke a PostgreSQL read while the agent stays online

Run from the repository root with Python 3.12, a POSIX shell and Docker running Linux containers. The first run downloads pinned PostgreSQL and Python images. No paid inference, cloud credentials, cluster, SPIRE or persistent database is required.

## Check the database first

```sh
python3 examples/postgres/fixture.py
examples/postgres/run.sh
```

The first command checks readiness, seeds two rows and verifies privileges. `EPHEMERAL_ENGINE=rust` runs the second on the [compiled engine](../../rust/README.md#run-the-integration-suites-on-rust). It has nine direct tests and one [dynamic delegation check](../delegation/README.md) using disposable fixtures. See [which safeguards the tests caught when deliberately broken](MUTATIONS.md). Expect zero reads on a denial before admission and one read with no result if the owner cancels after the lookup. [Hosted direct checks](https://github.com/tyree88/ephemeral-agents/actions/runs/49782622134) run independently of model inference.

## Cancel a write that is already committing

`run.sh` then runs [the cancellation tests](test_cancel.py). PostgreSQL's own locks hold an approved write mid-commit while the owner cancels, and a separate connection reads the row before and after the lock is released.

| When the owner cancels | Owner is told | Row |
| --- | --- | --- |
| The write is waiting for its row | `cancelled` | Never changes |
| The write is stuck inside COMMIT | `cancelled`, once PostgreSQL ends it after one second | Never changes |
| The write finished first | `cancelled` | Already changed, and holds still |
| PostgreSQL cannot answer | `Unconfirmed`. The worker is stopped. Cancel again to settle it. | Unknown |

[The store](store.py) commits and revokes a write by inserting the same request ID into one ledger table, in the same transaction as the effect, so the primary key lets only one win. The tool's credential can commit, revoke and take over through functions, and nothing else. A host that dies mid-commit leaves its write running. So each host takes over in PostgreSQL when it opens the store, and writes from every earlier host are refused from then on. Open the store before the new host accepts a cancellation or restriction. Only one host can write at a time. A host killed while opening the store can still replace the live one a moment later. The live host's writes are then refused until a host opens the store again.

When a commit fails, the host asks PostgreSQL what happened. If the write was refused, nothing landed and there is nothing to review. If PostgreSQL does not answer within two seconds, the host keeps a failure and refuses the assignment's next writes. Each refused attempt asks again.

This needs PostgreSQL 17 and an effect that shares a transaction with the ledger. An email or payment API cannot give this guarantee. Nothing prunes the ledger: deleting a `revoked` row would let a very late commit with that ID land.

## Check the matrix

[`prove.py`](prove.py) is the PostgreSQL counterpart of the Kubernetes run in [#267](https://github.com/tyree88/ephemeral-agents/issues/267). It runs the write path of [`store.py`](store.py) on the compiled Rust engine, with Tasks, real Docker workers and a real PostgreSQL 17 container. It prints one row for each case and records them for [the matrix](../../docs/adapter-matrix.md). A result counts only for the commit that built the engine, so build one commit as that page says, then run from its root:

```sh
PYTHONPATH=src:.:tests .venv/bin/python -B -m examples.postgres.prove --record postgres.json
```

Each row has four counts. The engine's records give the writes that it admitted. PostgreSQL's own server log gives the requests that reached it: the run sets `log_statement = 'all'` for the writer role, and the log shows a request when it starts, so a held or rolled-back one counts. The ledger `writes` and the rows of `records`, read as the administrator, give the commits. Workers give the replies. The run needs Docker and takes about a minute. It never prints the writer's password, and the record holds no password, address or value.

## Run the agent

Install [llama.cpp](https://github.com/ggml-org/llama.cpp) with `llama-server` on your PATH. On macOS with Homebrew, use `brew install llama.cpp`. Check `llama-server --version` before running. The commands below use curl and shasum to fetch and verify a [Qwen3 0.6B Q4_K_M model](https://huggingface.co/unsloth/Qwen3-0.6B-GGUF) of about 397 MB.

```sh
mkdir -p .scratch
curl -fL --retry 2 https://huggingface.co/unsloth/Qwen3-0.6B-GGUF/resolve/50968a4468ef4233ed78cd7c3de230dd1d61a56b/Qwen3-0.6B-Q4_K_M.gguf -o .scratch/qwen.gguf &&
echo 'ac2d97712095a558e31573f62f466a3f9d93990898b0ec79d7c974c1780d524a  .scratch/qwen.gguf' | shasum -a 256 -c - &&
examples/postgres/demo.sh
```

Press Enter at each owner checkpoint. Use `examples/postgres/demo.sh --auto` to advance automatically. To reuse the same verified file elsewhere, set `MODEL_PATH` to its absolute path. Approvals last 300 seconds. Restart if you pause past expiry.

The demo starts a loopback model server on an available port and two long-lived networkless workers. Each worker runs the [agent loop](agent.py), asks the model for a tool call and sends the result back for a final answer. The host relays inference to a fixed endpoint. Every turn starts with fresh messages. A skipped call is inconclusive and gets one retry. An unexpected target or an incorrect decision, result or query count fails the run. No scripted fallback supplies model arguments.

## Observed live run

Clean checkout on macOS arm64 with 32 GB RAM, Docker Engine 29.10.1, PostgreSQL 17.10, Python 3.12.3 on the host and 3.12.16 in the worker, llama-server build 12359 (`b1b770d90`). With images and weights cached, fixture setup and teardown took 1.36 seconds. Direct checks took 12.12 seconds. The entire walkthrough with automatic Enter inputs took 4.37 seconds. These timings exclude installation and download. Other hardware and model versions remain unverified.

All six turns selected `read_region` on the first attempt. No turns were skipped. The last column records the tool result released to the worker, independent of the model’s wording.

| Worker | Resource and event | Decision | Reason | New lookups | Region released |
| --- | --- | --- | --- | ---: | --- |
| A | alpha before approval | deny | unknown_assignment | 0 | — |
| A | alpha approved | allow | approved | 1 | east |
| A | beta outside scope | deny | outside_assignment | 0 | — |
| A | alpha changed to north, then revoked | deny | cancelled | 0 | — |
| B | alpha under independent approval | allow | approved | 1 | north |
| A | alpha under fresh approval | allow | approved | 1 | north |

The operator changes the row before revocation. A remembered answer cannot prove a new read. [PostgreSQL statistics](fixture.py) count completed lookups for the reader and the fixed lookup alias. The host samples before and after each serial turn. The counter excludes setup and measurement queries and cannot attribute concurrent reads. The provider records the host request ID separately.

## Connect an existing agent

Reuse the [gateway](gateway.py) at the trusted host. The agent can supply one resource name. Keep the channel, handle, approval and action under host control. For a minimal direct probe, run this from the repository root.

```sh
PYTHONPATH=src:.:examples/postgres python3 - <<'PY'
from fixture import fixture
from gateway import Gateway

with fixture() as lab:
    gateway = Gateway(lab.reader)
    try:
        worker = gateway.host.start("a")
        handle = gateway.approve("a", "first")
        arguments = worker.exchange({"resource": "alpha"})
        print(gateway.invoke(worker.channel, handle, arguments))
        gateway.authority.close("owner", handle, "cancelled")
    finally:
        gateway.host.close()
PY
```

Expect `{'region': 'east'}`. In your integration, take arguments from the tool call on that worker’s authenticated channel. Replace the [worker program](agent.py) to run your own loop and preserve the [host checks](../../src/workers.py). Keep operator commands separate. A denied call raises `PermissionError`. Missing data and database failures raise a generic `Unavailable`.

## Trust and cleanup

- The trusted operator owns Docker, seeds and measures the fixture and changes the synthetic row. The runtime tool uses a separate reader with SELECT on a two-column view. It can still read both rows after an assignment ends. The tool enforces per-worker access. The database enforces reader privileges.
- Workers have no network, database password, Docker socket or host mount. The host passes JSON over private streams. The direct test attempts a connection to the actual database IP and verifies a successful lookup through the tool. This assumes a trusted host and daemon. A compromised host is outside the demonstration.
- Per-call Docker inspection and a new psql process keep database drivers out of the core and add latency. Use this fixture for synthetic data. Credentials in container environments are visible to Docker administrators.
- Normal exit and handled errors remove the run’s containers, anonymous volumes and network. Ctrl-C stops the walkthrough. A hard kill can interrupt cleanup. Check the run-specific resources before removing any leftovers. Cached Docker images and the ignored model file remain for reuse.
