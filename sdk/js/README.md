# JITAA JavaScript worker client

*Single-file client: [`client.mjs`](client.mjs) (`Copyright 2026 Tyree Pearson`, SPDX: `Apache-2.0`).*

Connects one JavaScript worker process to the standalone [Rust host (`ephemeral-service`)](../../rust/README.md#the-rust-host-as-a-process) over an inherited socket or Duplex stream. It is the JavaScript twin of [`ephemeral_agents.host`](../python/README.md#read-through-the-rust-host). It uses zero external dependencies and holds no policy, key, or provider credential.

- **Runtime:** Node.js with `JSON.parse` reviver `source` support (Node 22+; CI and local checks target Node 26).
- **Exports:** `Worker`, `AccessDenied`, `HostUnavailable`.
- **Protocol:** `VERSION = 1`, newline-delimited JSON, `64 KiB` maximum reply size, strict UTF-8 decoding, duplicate-key rejection, and integer checks on `version` and `serial`.

```js
import { Worker, AccessDenied, HostUnavailable } from './client.mjs'

const worker = await Worker.open(channel, { timeout: 15_000 })
try {
  const assignment = worker.assignment(handle)
  const direct = await assignment.invoke('metadata.read', 'alpha')
  const bound = await assignment.storage('alpha').read()
} catch (err) {
  if (err instanceof AccessDenied) {
    // Host denied the request before calling the provider or before releasing the result.
  } else if (err instanceof HostUnavailable) {
    // Channel closed on timeout, EOF, version mismatch, or malformed frame.
  }
  throw err
} finally {
  worker.close()
}
```

## Limits

- **No `task` option yet:** `worker.assignment(handle)` accepts only `handle`, unlike Python's `worker.assignment(handle, task=...)`.
- **IEEE-754 numbers:** integers larger than `2^53` round to the nearest JavaScript number on decode.
- **No caching or retries:** requests run serially on the channel; any unclear answer or timeout closes the channel permanently and throws `HostUnavailable`.
