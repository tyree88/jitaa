# Your first protected tool

This page takes you from a clean export of the repository to one protected tool with a real provider. The tool reads the status of a Deployment from a Kubernetes API server. A worker gets that status for one Task only. You need no cloud account, no key and no model.

The complete code is one file: [examples/task/first_tool.py](../examples/task/first_tool.py). The parts below come from it.

| Word | Meaning here |
| --- | --- |
| Host | Your trusted program. It holds the provider's token, approves Grants and runs the tool. |
| Worker | One running execution of an agent. It gets no token and no address. |
| Task | A group of Grants that ends as one. A Task alone gives no access. |
| Grant | The owner's approval for one worker, one action, one resource and a time limit. In code it is a handle, a text. |
| Provider | The system behind the tool. Here it is a Kubernetes API server. |
| Engine | The code that decides each call. Tasks need the Rust engine. The default Python engine has none. |

## 1. Check what you need

| Needed | Version | Tried with |
| --- | --- | --- |
| Python | 3.12 | 3.12.3 |
| [rustup](https://rustup.rs) | Any. It installs Rust 1.97.0, which [rust-toolchain.toml](../rust-toolchain.toml) names. | 1.29.0 |
| A C linker, which Rust calls as `cc` | Any. On macOS: `xcode-select --install`. On Debian or Ubuntu: the packages `gcc` and `libc6-dev`. | Apple clang 21.0.0 |
| Docker, running | Any current version | 29.10.1 |
| Git | Any | 2.54.0 |

The whole page was tried on macOS on arm64. On Linux the install was tried on Debian on arm64, and CI runs the example on Ubuntu, on arm64 for `dev` and on amd64 for `main`, without the virtual environment of step 2. The first run needs a network for PyPI, crates.io, static.rust-lang.org and Docker Hub. It needs about 1 GB of disk space, most of it for Rust and the image of the API server. That server uses about 300 MB of memory. You do not need Node, `kubectl` or a cluster.

Each of these commands must print a version:

```sh
python3.12 --version
rustup --version
cc --version
docker version --format '{{.Server.Version}}'
```

## 2. Install both packages from one commit

Nothing is published, so you build from your clone. Start in the root of the clone. The first two lines export the last commit to a new directory. Changes that you did not commit are not in it.

```sh
BUILD=$(mktemp -d)
git archive HEAD | tar -x -C "$BUILD"
cd "$BUILD"
python3.12 -m venv .venv
.venv/bin/python -m pip install . ./rust/python
```

It takes less than a minute and prints `Successfully installed ephemeral-agents-0.1.0 ephemeral-authorization-python-0.1.0`. The first package is the Python side, with the import name `authorization`. The second is the Rust engine. You need both, from one commit. This command proves it, because it prints that commit and fails for a mixed pair:

```sh
.venv/bin/python -I -c "import _rust_authority; print(_rust_authority.BUILD)"
```

If it prints `$Format:%H$`, you installed from the clone and not from the export. Such a build cannot tell an old engine from a new one.

The two packages do not hold everything. `workers.py`, which starts and checks the workers, the Kubernetes adapter and the throwaway API server are files of the export (not bundled inside the `ephemeral-agents` wheel). The example finds them by its own place, so leave it there.

## 3. Run it

```sh
.venv/bin/python examples/task/first_tool.py
```

The first run downloads about 90 MB for the API server. Each run then takes about 15 seconds. It must print this and exit with 0:

```text
Worker A reads alpha in Task A
  answer:     {'status': {'count': 0, 'desired': 2}}
  engine:     invoke alpha allow (approved); release alpha allow (approved)
  API server: get alpha 200
Worker A asks for beta with the same Grant
  answer:     Access denied
  engine:     invoke beta deny (outside_assignment)
  API server: no request
Task A has ended. Worker A asks for alpha again
  answer:     Access denied
  engine:     invoke alpha deny (cancelled)
  API server: no request
Worker B reads beta in Task B
  answer:     {'status': {'count': 0, 'desired': 3}}
  engine:     invoke beta allow (approved); release beta allow (approved)
  API server: get beta 200
The engine and the API server agree on every step.
```

`count` is 0 because the server runs no pods. The lines after `API server:` come from the audit log of that server, not from the tool. The program removes the server and both workers when it ends. The downloaded images stay in Docker.

## 4. How it works

### Start the provider

`Server` starts k3s, a small Kubernetes, in one container, with two Deployments and an account that may read only their status. Your own provider already runs somewhere, so you will not need `Server`. The host connects to it:

```python
def connect(server):
    """The provider. Only the host has the address, the certificate, the token and the names behind the aliases."""
    return TaskStatus(f"https://127.0.0.1:{server.port}", server.certificate, server.targets(), server.token)
```

`server.targets()` is a dictionary from an alias, `alpha` or `beta`, to the kind, namespace, name and UID of one Deployment. Workers and engine records see the alias only.

### Put the tool in front of it

```python
def protect(provider, verify):
    """One engine and one tool in front of the provider. Permissions say what the owner may approve, and grant nothing."""
    permissions = {("ann", "worker-a", "alpha"), ("ann", "worker-a", "beta"), ("ann", "worker-b", "beta")}
    authority = Authority(permissions, monotonic, engine="rust", capabilities=(DEFINITION,))
    tool = status_tool(authority, verify, provider)
    authority.adapters = {binding(tool.adapter, tool.configuration): {DEFINITION.digest}}
    return authority, tool
```

- A permission is `(owner, worker, resource)`. The owner `ann` may give worker A both objects, but the example gives it `alpha` only.
- `DEFINITION` is a `Capability`: a name, a version and the fields that a worker may get.
- `binding` makes one name from the adapter and its whole configuration. `authority.adapters` says which capability that adapter may serve. If the address or a target changes later, old Grants stop, with reason `adapter_unapproved`.

### Register a proved execution

```python
with closing(Host(lambda alias: DockerWorker(), bindings=Workers())) as host:
```

```python
a, b = host.start("worker-a"), host.start("worker-b")
```

`host.start` starts one container without a network and binds the alias to that container and its private channel. For each call `host.verify` asks which worker the channel proves. A name that a worker claims is never used. Use an alias once: a new execution needs a new alias and a new Grant.

No agent runs in the container. It runs `cat`, which sends each request of the host back, so it takes the place of an agent that asks for exactly that.

### Create the Tasks and approve one Grant in each

```python
task_a, task_b = authority.task("ann"), authority.task("ann")
grant_a = approve_status(authority, "ann", tool, "worker-a", "alpha", duration=60, request_key="a", task=task_a)
grant_b = approve_status(authority, "ann", tool, "worker-b", "beta", duration=60, request_key="b", task=task_b)
```

`duration` is 1 to 300 seconds. `request_key` names this approval: the same key with the same values returns the same Grant, and with other values it is refused. Use a new key for a new Grant.

**Always pass the Task.** `approve_status` raises a `TypeError` without `task`. The engine itself does not: `authority.approve(...)` without a Task, or with `task=None`, gives a Grant that works and that no Task ends.

### Read, and be denied

```python
answer = worker.invoke(tool, dict(handle=grant, action="metadata.read", resource=resource))
```

The engine decides twice: at `invoke`, before the provider is asked, and at `release`, before the worker gets the answer. A denied `invoke` never reaches the provider. For each refusal `worker.invoke` raises the same `PermissionError: Access denied` in the host, and sends the worker nothing. The reason is only in the host's record.

**A provider that fails is no refusal.** `worker.invoke` then raises the adapter's own error, for example a timeout, and the engine records `failed deny (retry_permitted)`. An answer without the approved field raises `ValueError: Malformed provider result`, with the same record. The worker gets nothing, and the provider may have served the request. The example stops there. A host that must go on catches `Exception` around `worker.invoke`, logs the error for itself and never sends its text to the worker. The Grant stays valid, so the host decides whether to call again, and each call can be one more request to the provider.

### End one Task

```python
authority.end_task("ann", task_a)
```

This stops every Grant of Task A for good. Task B goes on. If Task A ends while the provider is answering, the provider has served the request and the worker still gets nothing. [Another run](../examples/example-app/README.md#prove-a-task-scoped-status-read) proves that case and more.

### Compare the two records

The engine's records are in `authority.events`. The program prints the phase, alias, decision and reason of each new one, next to what the API server logged for the same step. It stops with an error if the reads that the engine admitted are not exactly the requests that the server got. Neither side prints a token, an address, a UID or a handle.

These two records share no ID, because this adapter sends none to Kubernetes. So they agree by step, object and count, while nothing else uses the server. Your adapter can do better: put the `request_id` that `read` gets into the URL or a header that your provider logs, and compare it with `event["request_id"]`.

The fields of a record that you need are `request_id`, `worker`, `requested_resource`, `phase`, `decision`, `reason`, and `task`, a label that is the same for all Grants of one Task. The reasons that you can meet here:

| Reason | Meaning |
| --- | --- |
| `approved` | Allowed. |
| `outside_assignment` | The Grant is for another resource or action. |
| `cancelled` | The Task or the Grant was ended. |
| `malformed_request` | The request has other keys than `handle`, `action` and `resource`, or a value that is no text. |
| `unknown_assignment` | No Grant has this handle. |
| `adapter_unapproved` | The adapter or its configuration is not the approved one. |
| `retry_permitted` | The provider failed, and the Grant can be used again. |

## 5. Make it your own tool

The export is a temporary directory outside Git, so keep your tool in a project of its own. It needs the two packages and one file of the export, `workers.py`. Set `APP` to the absolute path of your project and run this in the export:

```sh
python3.12 -m venv "$APP/.venv"
"$APP/.venv/bin/python" -m pip install . ./rust/python
cp workers.py "$APP"
```

Copy `workers.py` again whenever you install the packages from another commit. Nothing checks that it belongs to them. The same holds for the Kubernetes adapter, if you use it: `task_status.py`, `cluster.py` and `pod.py` from `examples/example-app/runtime`.

Start your program from a copy of `first_tool.py`, without the `ROOT` and `sys.path` lines. Keep `protect`, the Tasks, the Grants and the order of the calls. The parts to replace are in two files:

| Part | Where it is now | What yours must do |
| --- | --- | --- |
| `Server` and `connect` | `first_tool.py` | Go away. Your host connects to your provider with its own credential. |
| `TaskStatus` | [`task_status.py`](../examples/example-app/runtime/task_status.py) | Write your own class with `read(resource, request_id)`. It gets the alias, finds the real object in its own configuration, makes one call and returns a dictionary such as `{"status": value}`. It raises an error for anything unexpected and never tries again. |
| `configuration` of the provider | `task_status.py` | A plain dictionary of what decides where a call goes: address, objects, options. Put no secret in it. |
| `DEFINITION` | `task_status.py` | `Capability("your-name", 1, ("status",))`. The only fields are `status` and `region`. The value can be any JSON value. |
| `status_tool` and `approve_status` | `task_status.py` | Write your own two. The adapter name, the field and the definition are fixed inside these. Make the same two calls, `MetadataTool(...)` and `authority.approve(...)`, with yours, and keep `task` required. |
| `permissions` | `first_tool.py` | Your owners, workers and aliases. An alias has 1 to 64 lowercase letters, digits, `_` or `-`, and starts with a letter or a digit. |
| `DockerWorker()` | `first_tool.py` | `DockerWorker(image, command)` with your agent. The host writes one line of JSON to its standard input and reads one line back within 10 seconds, first a greeting, then for each call the request and the answer. The program must send the greeting and each answer back. To the request it replies with the request that it wants to make. After a refusal it gets no line, so send one yourself if your agent must know. |
| The `API server:` lines | `first_tool.py` | A log that your provider writes. A counter in the tool itself proves nothing about the provider. A log can be late, so "no request" proves nothing until you know that the log is current. Before each count, send the provider one marked request of your own and wait until the log shows it, as `Server.requests` does. |

This tool reads. A write needs more: see [reads and writes in the Rust host](../rust/README.md#reads-in-the-rust-host).

## 6. When something is missing

| You see | Cause | Do this |
| --- | --- | --- |
| `No module named '_ephemeral_authorization'` | The Rust engine is not in this environment. | Run the `pip install` line of step 2. |
| `The Rust extension is from another build than this package. Install both from one build.` | The two packages are from two commits. | Run the `pip install` line of step 2 in one export. |
| `Kubernetes API required: Docker could not get the k3s image.` | Docker does not run, or it cannot reach Docker Hub. The line above it is Docker's own message. | Start Docker, check the network and run again. |
| `Kubernetes API required: the k3s container did not start.` | Often too little memory for Docker. The container may use up to 1500 MB. | Give Docker more memory and run again. |
| `No such file or directory: 'docker'` | Docker is not installed, or not on the path. | Install it. |
| ``linker `cc` not found`` during the install | No C linker | See step 1. |
| `TypeError` that names `task` | `approve_status` was called without a Task. No Grant exists and nothing was asked. | Pass `task=`. |
| `PermissionError: Approval denied` | The permission is missing, the Task has ended or it belongs to another owner. | Check the three. |
| `PermissionError: Access denied` | A worker's call was refused. | Read `authority.events[-1]["reason"]` in the host. |

After a forced kill (`kill -9`) two stopped worker containers can stay. Find them with `docker ps -a` and remove them.

## 7. What the guard cannot do

- **It guards one path.** Whoever has the provider's token and a route can go around the tool. Keep both in the host.
- **It does not revoke the token.** After Task A ends, the token still works. Give its account only the rights that the tool needs, as the example does.
- **It cannot take back** an answer that a worker already got.
- **It keeps everything in memory.** When the host stops, all Tasks, Grants and records are gone, and old handles are denied.
- **It does not know your objects.** The engine compares aliases. Your adapter must check that the answer is about the right object.
- **It is one host on one machine.** This is no hosted service and no release.

[The test](../tests/test_first_tool.py) runs the code of this page and compares the output. It also checks that an engine of another build is refused and that nothing is asked without a Grant in a Task. Without the Rust engine, Docker or the k3s image it skips those parts and says why. CI runs it with the engine in the job `postgres`.
