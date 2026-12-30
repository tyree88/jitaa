// The supervisor's side of the Rust host, with the same surface as the Python bridge. No Python takes part.
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { createInterface } from 'node:readline'
import { DatabaseSync } from 'node:sqlite'
import { setTimeout as delay } from 'node:timers/promises'
import { fileURLToPath } from 'node:url'
import { judged } from './bridge.mjs'
import { startWorker } from './supervisor.mjs'

const built = fileURLToPath(new URL('../../../rust/service/target/debug/ephemeral-service', import.meta.url))
export const binary = () => process.env.EA_RUST_SERVICE || built
// An error that says what a person must change. The run passes `setup` on to the page.
const setup = (message, reason) => Object.assign(new Error(message), { setup: reason })

// The same synthetic inventory as host.py. The rules are the host's own check of a worker's finding.
const inventories = {
  storage: { standard: { alpha: 'east', beta: 'west' } },
  release: { standard: { build: 'passed', backup: 32 }, fresh: { build: 'passed', backup: 24 },
    late: { build: 'passed', backup: 25 }, failed: { build: 'failed', backup: 24 } },
  order: { standard: { stock: 2, pickup: 1 }, two: { stock: 2, pickup: 1 }, closed: { stock: 2, pickup: 0 } },
}
const rules = {
  alpha: region => region === 'east',
  beta: region => region === 'east',
  build: status => status === 'passed',
  backup: hours => hours <= 24,
  stock: (units, quantity) => units >= quantity,
  pickup: slots => slots > 0,
}

// `worker` is the program that each worker runs. Only a test names another one.
export async function openRustHost({ recoveryFile, conflict, example = 'storage', preset = 'standard', quantity = 3,
  postgres, live, north, worker } = {}) {
  const unserved = Object.entries({ live, postgres, north, recoveryFile, conflict }).find(([, chosen]) => chosen)
  if (unserved) throw setup('Not served by the Rust host', 'rust_unserved_' + unserved[0])
  const records = inventories[example]?.[preset]
  if (!records) throw new Error('Invalid scenario')
  const field = example === 'storage' ? 'region' : 'status'
  // The order's own size. `quantity` is what the worker was told.
  const ordered = preset === 'standard' ? 3 : 2
  const aliases = example === 'storage' ? ['a', 'b', 'c'] : ['a', 'b']
  const resources = Object.keys(records)
  const permissions = example === 'storage'
    ? aliases.flatMap(alias => resources.map(resource => ['owner', alias, resource]))
    : aliases.map((alias, i) => ['owner', alias, resources[i]])

  // Only this process can reach the database.
  const db = new DatabaseSync(':memory:')
  db.exec('CREATE TABLE records (resource TEXT PRIMARY KEY, value)')
  for (const row of Object.entries(records)) db.prepare('INSERT INTO records VALUES (?, ?)').run(...row)
  const find = db.prepare('SELECT value FROM records WHERE resource = ?')

  // Descriptor 3 leads to the provider below. Each of the others becomes one worker's only channel.
  const fds = [3, ...aliases.map((_, i) => 4 + i)]
  const stdio = ['pipe', 'pipe', 'inherit', ...fds.map(() => 'pipe')]
  const host = spawn(binary(), fds.map(String), { env: {}, stdio })
  const exited = once(host, 'exit')
  const channels = fds.slice(1).map(fd => [fd, host.stdio[fd]])
  const workers = new Map()
  const handles = new Map()
  const waiting = new Map()
  let serial = 0
  let failed
  // Any failure ends this host. Its commands are refused from here on and the service is stopped, so nothing is
  // released or published after it.
  function fail(error) {
    failed ??= error
    for (const item of waiting.values()) item.reject(failed)
    waiting.clear()
    host.kill('SIGKILL')
  }
  // A channel that broke is a host that left. Linux resets a read whose peer died with bytes unread. Darwin ends it.
  const gone = () => fail(new Error('Tool host disconnected'))
  exited.then(gone, fail)
  for (const stream of host.stdio) stream?.on('error', gone)
  // The interface passes on an error of its stream, and a line that is not JSON throws here. Either one, with no
  // listener, would end the process that serves every run.
  const listen = (stream, take) => createInterface({ input: stream }).on('error', gone).on('line', async line => {
    try {
      await take(JSON.parse(line))
    } catch (error) {
      fail(error)
    }
  })
  listen(host.stdout, ({ serial, ...reply }) => {
    waiting.get(serial)?.resolve(reply)
    waiting.delete(serial)
  })
  async function send(op, fields) {
    if (failed) throw failed
    const id = ++serial
    const reply = new Promise((resolve, reject) => waiting.set(id, { resolve, reject }))
    host.stdin.write(JSON.stringify({ serial: id, op, ...fields }) + '\n')
    // The service answers a command at once. One that stays silent this long is a host to end.
    const timer = setTimeout(() => fail(new Error('Tool host silent')), 15000)
    try {
      const { result, error } = await reply
      return error ? { rejected: true } : result
    } finally {
      clearTimeout(timer)
    }
  }

  // The provider. The host asks it only after an approved invoke, and decides again before it releases.
  // A worker keeps its handle and its channel between turns, and the host would release under a live approval at
  // any time. So the provider has a row only for the first request of the worker whose turn is open: one turn is
  // one read. With no row, the host has nothing to release.
  let turn
  listen(host.stdio[3], async ({ serial, resource, request }) => {
    const open = turn
    // The host logged who asks before it asked here.
    if (open) await decisions()
    const first = open?.events.find(event => event.phase === 'invoke' && event.principal === open.alias)
    let row
    // A turn that ended meanwhile is told nothing more. Its first request has its outcome by then.
    if (open && open === turn && first?.request_id === request) {
      open.reads++
      open.progress('allowed', request)
      row = find.get(resource)
      await open.progress('lookup', request)
      // This local scenario commits cancellation after I/O and before release.
      if (open.checkpoint === 'afterSQL') await command('cancel', { key: open.key }).catch(() => {})
    }
    host.stdio[3].write(JSON.stringify({ serial, result: row ? { [field]: row.value } : null,
      finding: row ? rules[resource](row.value, ordered) : null }) + '\n')
  })

  // What the host decided since the last look goes to the open turn. `seen` is one cursor, and both `read` and the
  // provider look, so one look ends before the next begins.
  let seen = 0
  let looking = Promise.resolve()
  function decisions() {
    const look = looking.then(async () => {
      for (;;) {
        const page = (await send('log', { after: seen })).events
        if (!page.length) return
        seen += page.length
        turn?.events.push(...page)
      }
    })
    looking = look.catch(() => {})
    return look
  }

  async function command(op, { alias, key, resource, claim, request, owner = 'owner' } = {}) {
    const handle = handles.get(key) ?? ''
    if (op === 'approve') {
      const receipt = await send('approve', { owner, worker: alias, action: 'metadata.read', resource,
        recipient: alias, duration: 300, request_key: key })
      if (receipt.rejected) return receipt
      handles.set(key, receipt.handle)
      return { approved: true, deadline: Math.floor(Date.now() + receipt.remaining * 1000) }
    }
    if (op === 'cancel') return send('cancel', { owner, handle })
    if (op === 'publish') return send('publish', { owner, worker: alias, handle, request, claim })
    if (op === 'retire') return send('retire', { alias })
    throw new Error('Not served by the Rust host')
  }

  async function read(alias, key, resource, checkpoint, progress = () => {}) {
    // What the host decided before this turn is no part of it. No turn was open, so the provider had no row.
    await decisions()
    const { events } = turn = { alias, key, checkpoint, progress, reads: 0, events: [] }
    try {
      // Unlike the Python host, this one leaves the handle with the worker. It is worth nothing on another channel.
      const answer = await workers.get(alias).turn({ resource, quantity, handle: handles.get(key) ?? '' })
        .catch(() => {})
      // The host's log says what this turn did. A worker that left early did not wait for the last decision.
      await decisions()
      const asked = () => events.filter(event => event.phase === 'invoke' && event.principal === alias)
      const outcome = invoke => invoke.decision === 'deny' ? invoke
        : events.find(event => event.request_id === invoke.request_id && event.phase !== 'invoke')
      // Only the first request found a row, so the wait is for its outcome. A worker that keeps asking cannot
      // hold the turn open. The wait ends: each look at the log has the deadline of `send`, and the host gives its
      // provider 10 s.
      while (asked().length && !outcome(asked()[0])) {
        await delay(10)
        await decisions()
      }
      // Every request of the turn counts, not only the last. A later denial does not undo a release.
      const outcomes = asked().map(outcome).filter(Boolean)
      const released = outcomes.filter(event => event.phase === 'release' && event.decision === 'allow')
      const last = released[0] ?? outcomes.at(-1)
      // The page is told of every release that the log holds for this turn.
      for (const event of released) progress('released', event.request_id)
      // One turn is one request. A worker that asks again has left the turn that its answer could be judged by.
      if (asked().length > 1) throw new Error('Worker asked more than once')
      if (!last || outcomes.some(event => event.phase === 'failed')) throw new Error('Host refused turn')
      const effects = { reads: turn.reads, released: released.length > 0, reason: last.reason,
        request: last.request_id }
      if (!answer) return { ...effects, disconnected: true }
      return judged(effects, answer, example)
    } finally {
      // Over on every path. From here the provider has no row for this worker.
      turn = undefined
    }
  }

  let queue = Promise.resolve()
  async function close() {
    host.stdin.end()
    await Promise.all([...workers.values()].map(worker => worker.stop()))
    const [code] = await exited
    db.close()
    if (code !== 0) throw new Error('Host cleanup unconfirmed')
  }
  const opened = await send('open', { versions: [1], permissions, stewards: [], reviewed: [], field, provider: 3 })
    .catch(() => ({}))
  if (opened?.version !== 1) {
    await close().catch(() => {})
    throw setup('Host startup failed', 'rust_service_required')
  }
  return {
    engine: 'rust', pid: host.pid, command, close,
    // Every decision of this host from its first one, for a check of what the host did and not what a worker said.
    async log() {
      const events = []
      for (;;) {
        const page = (await send('log', { after: events.length })).events
        if (!page.length) return events
        events.push(...page)
      }
    },
    interrupt(alias, key) { return command('cancel', { key }) },
    async start(alias, onStart) {
      if (workers.has(alias)) throw new Error('Alias already used')
      const [fd, channel] = channels.shift() ?? []
      if (!channel) throw new Error('No channel left')
      // Bound before the worker runs, so its first byte already comes from a known alias.
      if (!(await send('bind', { alias, channel: fd })).bound) throw new Error('Unverified worker')
      const started = await startWorker('', '', channel, worker)
      workers.set(alias, started)
      onStart?.()
      return started.pid
    },
    read(alias, key, ...rest) {
      // One provider serves one turn at a time. Owner commands do not wait for it.
      const result = queue.then(() => read(alias, key, ...rest).catch(async error => {
        // A turn that failed leaves no live approval behind. Its worker stays, and has no open turn to ask in.
        // The error carries the state that the host reports for the approval, so the page can show it.
        const ended = await command('cancel', { key }).catch(() => {})
        throw Object.assign(error, { state: ended?.state })
      }))
      queue = result.catch(() => {})
      return result
    },
    async stop(alias) {
      const [code] = await workers.get(alias).stop()
      await command('retire', { alias })
      return code
    },
  }
}
