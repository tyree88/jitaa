# Protect an existing read in Python

## Which guard should I use?

**Start with `reading()` if your function has the assignment handle and can verify the caller.** This works in both synchronous and async code. You can use `await` inside an ordinary `with` block.

| How does the tool get the assignment? | Use |
|---|---|
| Your code can pass the handle directly to the function that fetches the data. | [Direct read](#direct-read) with `reading()` |
| A framework calls the tool indirectly and its signature cannot accept the handle. | [Framework binding](#framework-binding) with `bind_read()` and a `ContextVar` |

Both paths check permission before the fetch and again before returning the result. Supply a verifier that looks up the **current** session each time. With `bind_read()`, the host sets the guard for the task and the tool must enter that guard around the fetch.

## Installation

Install the local wheel in a Python 3.12+ environment. Run from the directory containing the wheel. No runtime dependencies or network access are required.

```sh
python -m pip install --no-index ./ephemeral_agents-*.whl
# Alternatively, use uv pip install --python /path/to/python --offline ./ephemeral_agents-*.whl
```

From a source checkout, build with `uv build --wheel` or install with `python -m pip install .`. The build uses setuptools 84.2.1. The distribution is `ephemeral-agents` (`0.1.0`). Its import is `authorization`. This preview packages the local Python authority. Its [Rust engine](../rust/README.md#build-and-rehearse-both-packages) needs a second wheel built from the same `git archive` export (installing straight from a `git clone` leaves `_rust_authority.BUILD` as `$Format:%H$`). This page uses the default Python engine, which has no Tasks. [Your first protected tool](first-protected-tool.md) installs both and protects a real provider for one Task.

## Complete example

One trusted host owns one read operation. Use a distinct authority for each contract. Policy tuples are (owner, worker, resource). Use stable opaque aliases of 1–64 lowercase letters, digits, underscores or hyphens, starting with a letter or digit. Never use secrets or personal data. The host chooses the identity from an authenticated channel, never from tool input.

```python
from time import monotonic
from authorization import Authority

ea = Authority({("owner", "agent", "item")}, monotonic)
handle = ea.approve_read("owner", worker="agent", resource="item",
                         duration=60, request_key="job-1")

def read(channel, target):
    with ea.reading(lambda: channels.get(channel), handle, target) as request_id:
        row = storage[target]
        return {"region": row["region"]}

channel = object()
channels = {channel: "agent"}
storage = {"item": {"region": "east", "private": "omit"}}
assert read(channel, "item") == {"region": "east"}
ea.close("owner", handle, "cancelled")
try:
    read(channel, "item")
except PermissionError:
    print("Access denied")
else:
    raise AssertionError("Expected cancellation")
assert ea.read_trace()[-1]["reason"] == "cancelled"
```

Duration is in seconds. Reuse the request key for a retry of the same approval. Use different keys for independent assignments. The helper fixes the operation to metadata.read and the recipient to the worker. The equivalent explicit call is `ea.approve("owner", worker="agent", recipient="agent", action="metadata.read", resource="item", duration=60, request_key="job-1")`. Never share this authority with another tool. Keep approval, cancellation, handles and traces private to the host.

## Direct read

Here is the async version of the example above. The host supplies `fetch` and keeps the result private until the block exits. Use a fresh approval after cancellation.

```python
async def read_async(assignment, channel, target, fetch):
    with ea.reading(lambda: channels.get(channel), assignment, target) as rid:
        row = await fetch(channel, target, rid)
        return {"region": row["region"]}
```

## Framework binding

Create one `ContextVar` per tool. The host binds the assignment inside each task. The tool reads the guard from that context. Here, `run` stands in for the framework call. Only the host receives the assignment handle.

```python
from contextvars import ContextVar
guard = ContextVar("guard")

async def tool(channel, target, fetch):
    with guard.get()(channel, target) as request_id:
        row = await fetch(channel, target, request_id)
        return {"region": row["region"]}

async def run(assignment, channel, target, fetch):
    with ea.bind_read(guard, assignment, channels.get):
        return await tool(channel, target, fetch)
```

The verifier takes the current channel and returns the worker alias or None. Recheck live identity and scope on both calls. The host must preserve existing application permissions, validate the returned resource and filter output. Pass the actual checked target to storage. For a fixed target, bind with `resource="item"` and call `guard.get()(channel)`. Optionally pass `request_slot=your_context_var` to expose the request ID to a nested provider. An unset guard raises LookupError. Deny the request. Never fall back to unguarded access. Complete all child tasks inside the binding. Never hold a binding across a `yield` in a generator or async generator. Two suspended generators share one context, so one could read under the other’s live approval, and cancelling its own approval would not stop it.

Return inside the block so release is checked before delivery. Do not stream, cache, log or publish the result inside it. Cancellation can withhold an admitted read. It cannot undo already delivered data. Map failures to generic replies at the worker boundary. Preserve task cancellation.

## Host diagnostics

Use `ea.read_trace(request_id=rid)` for one request or `ea.read_trace()` for all recorded invocation, release and failure events. Correlate assignment aliases across retries. Compare request IDs to provider instrumentation for actual call counts. An allowed invocation alone does not prove storage was reached. Check phase, decision and reason. The reason `verifier_unavailable` also covers a binding used after its scope ended or with a target other than its fixed one. A cancelled release withholds the result. A cancelled invocation blocks a new read. A failed event records an interrupted operation. The in-memory trace also includes other operations on a shared authority. It is for trusted operators only and does not survive restart.

For example, a cancelled release and retry appear as follows. The aliases are shortened for clarity.

| Assignment | Request | Phase | Decision | Reason |
|---|---|---|---|---|
| A | 1 | invoke | allow | approved |
| A | 1 | release | deny | cancelled |
| A | 2 | invoke | deny | cancelled |

## Public interface reference

Use these exact public imports and signatures from `authorization` (`ephemeral-agents` `0.1.0`). Request identifiers (`worker`, `recipient`, `resource`, `request_key`) and `adapter` names must match `^[a-z0-9][a-z0-9_-]{0,63}$`; `owner` is checked against `permissions`.

```text
from authorization import Authority, MetadataTool, Capability, Unconfirmed
```

| Symbol | Caller role | Key parameters and constraints | Return / behavior |
| --- | --- | --- | --- |
| `Authority(permissions, clock, *, engine="python", disclosed=(), stewards=(), organization_reads=None, owner_reads=None, preapproved=None, capabilities=(), adapters=None, projection=None)` | Trusted host | `permissions`: iterable of `(owner, worker, resource)`; `clock`: callable returning finite `int \| float` (on Rust and in `Conversations`/`Declassifier`, `abs(now) < 2**53` applies; `approve()` also rejects `now + duration <= now`); `engine`: `"python"` (default) or `"rust"` (requires matching Rust wheel). | Isolated in-memory authority instance. No silent fallback from `"rust"` to `"python"`. |
| `authority.approve_read(owner, *, worker, resource, duration, request_key, task=None)` | Trusted owner / host | `duration`: `int` in `1..300` seconds; `request_key`: idempotency key scoped to `owner`; `task`: **Rust engine only** (passing it raises `TypeError` on Python engine). | Opaque bearer handle (`str`). Identical retry returns the same handle without extending the deadline; changed inputs conflict. |
| `authority.approve(owner, *, requester=None, preapproved=False, task=None, effect=None, worker, recipient, action, resource, duration, request_key, reads=None, capability=None, adapter=None)` | Trusted owner / host | `action`: `"metadata.read"` or `"metadata.write"`; `reads`: optional `int` in `1..1000`; `duration`: `int` in `1..300` s; `task` and `effect`: **Rust engine only** (passing either raises `TypeError` on Python engine). | Opaque bearer handle (`str`). Validates policy, pins optional `capability` digest and configured `adapter`. |
| `authority.reading(verify, handle, resource)` | Trusted host guard | `verify`: zero-arg callable resolving current worker alias or `None`; `handle`: `str`; `resource`: canonical identifier. | Context manager yielding `request_id` (`str`). Checks `invoke` on entry and `release` on exit; keep provider I/O inside the block and return only filtered data. |
| `authority.bind_read(slot, handle, verify, *, resource=None, request_slot=None)` | Trusted host guard | `slot`: `ContextVar`; `verify`: callable `(context) -> worker_alias \| None`; optional fixed `resource` and `request_slot`. | Lexical context manager installing `guard(context, target=resource)`. Never hold across a `yield`. |
| `authority.close(owner, handle, outcome)` | Trusted owner / host | `outcome`: `"cancelled"` or `"completed"`. | Terminal state (`str`). Repeated close returns recorded terminal outcome; never reopens access. |
| `authority.read_trace(*, request_id=None)` | Trusted host diagnostics | Optional `request_id` filter. | List of detached dicts (`assignment`, `request_id`, `phase`, `decision`, `reason`). Never contains handles or raw payloads. |
| `authority.task(owner, parent=None)` | Trusted owner / host (**Rust only**) | `owner`: identifier; optional live `parent` task owned by the same `owner`. | Opaque local `Task` object. Creating a task grants no access. |
| `authority.end_task(owner, task)` | Trusted owner / host (**Rust only**) | `owner`: task owner; `task`: `Task` object. | Permanently ends `task`, every descendant task, and every attached grant. |
| `MetadataTool(authority, verify, provider, *, field=None, adapter=None, configuration=None, store=None)` | Trusted host | Wraps a provider (and optional write `store`) with message validation, field projection, and pinned adapter binding (`configuration` must be plain JSON with no secrets; `binding()` returns `None` for non-JSON values, causing pinned adapter checks to deny at runtime). | Tool boundary object; see [docs/first-protected-tool.md](first-protected-tool.md) for `status_tool` / `approve_status` pattern. |

## Failure diagnostics

Workers must only receive a generic denial. Keep detailed reasons, stack traces, and `read_trace()` output inside the trusted host.

| Exception / error | What happened | Provider call possible? | Recommended action |
| --- | --- | --- | --- |
| `PermissionError("Access denied")` | Call refused at `invoke` or `release` (cancelled, expired, wrong worker/resource/task, unknown handle, unavailable verifier, broken clock, or unapproved adapter). | **No** if `phase="invoke"` denied; **yes** (result withheld) if `phase="release"` denied. | Send generic denial to worker. Inspect `authority.read_trace(request_id=...)` in the host (single-threaded calls can also check `authority.events[-1]["reason"]`). |
| `PermissionError("Approval denied")` | Owner lacks policy tuple, resource is restricted, authority retired, or `Task` ended / owned by another owner. | No | Verify policy tuple, resource restrictions, and live `Task` state. |
| `PermissionError("Closure denied")` | Caller is not the assignment's owner or handle is unknown. | No | Verify authenticated owner and handle. |
| `ValueError` | Malformed identifier, invalid `duration` (outside `1..300`), invalid `reads` (outside `1..1000`), invalid clock reading, changed inputs under reused `request_key`, unknown `engine`, or conflicting `projection`. | No | Fix input validation or use a new `request_key` for changed scope. |
| `LookupError` | Tool called `guard.get()` with no active `bind_read()` in the current context. | No | Deny the request; never fall back to unguarded provider access. |
| `Unconfirmed` | Ending, restriction, suspension, or retirement could not confirm a write outcome or audit log write (access is already stopped). | Possibly (write outcome may be unknown) | Keep access closed; reconcile provider state and retry the ending/retirement command (`dev-docs/rust-m10-cutover.md`). |
| `ImportError` mentioning `_ephemeral_authorization` | `engine="rust"` was requested without installing the Rust wheel (`./rust/python`). | No | Install both wheels from one `git archive` export ([first-protected-tool.md](first-protected-tool.md)). |
| `ImportError` mentioning `another build` | `authorization.py`, `_rust_authority.py`, and `_ephemeral_authorization` carry mismatched `BUILD` stamps (`PFL-198`). | No | Reinstall both packages from the same `git archive HEAD` export into a clean environment (or with `--force-reinstall`). |
