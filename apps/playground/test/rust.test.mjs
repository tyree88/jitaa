import { execFile } from 'node:child_process'
import { existsSync } from 'node:fs'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { setTimeout as delay } from 'node:timers/promises'
import { fileURLToPath } from 'node:url'
import { promisify } from 'node:util'
import { judged, openHost } from '../runtime/bridge.mjs'
import { Investigation } from '../runtime/run.mjs'
import { binary as built } from '../runtime/rust-bridge.mjs'

const binary = built()

// These tests need the compiled service, and a missing one fails them. Only EA_SKIP_RUST=1 skips them, for a
// machine without Rust. CI ignores it.
const skip = process.env.EA_SKIP_RUST === '1' && !process.env.CI && 'EA_SKIP_RUST=1'
assert.ok(skip || existsSync(binary), 'Build rust/service first, or set EA_SKIP_RUST=1 on a machine without Rust')
const options = { skip }

// The commands that only the Python host has: a fake clock, injected faults and a model.
const unserved = 'expiry|outage|missing weights'

test('the shared Playground cases pass on the Rust host with no Python to be found', options, async () => {
  const { NODE_TEST_CONTEXT, ...env } = process.env
  const files = ['binding.test.mjs', 'run.test.mjs'].map(name => fileURLToPath(new URL(name, import.meta.url)))
  const { stdout } = await promisify(execFile)(process.execPath,
    ['--test', '--test-reporter=tap', '--test-timeout=20000', '--test-skip-pattern=' + unserved, ...files],
    { env: { ...env, EA_HOST: 'rust', EA_RUST_SERVICE: binary, PATH: '' } })
  assert.match(stdout, /^# fail 0$/m)
  assert.ok(Number(/^# pass (\d+)$/m.exec(stdout)[1]) >= 24, stdout)
  assert.match(stdout, /^# skipped 0$/m)
})

// Everything the browser is told, with request IDs replaced by their order of appearance.
async function events(engine, example, actions) {
  const selected = process.env.EPHEMERAL_ENGINE
  process.env.EA_HOST = engine
  // The comparison host decides in Python, also when this run selects the compiled engine for every other host.
  if (engine === 'python') delete process.env.EPHEMERAL_ENGINE
  try {
    const run = new Investigation()
    await run.begin({ example })
    for (const action of actions) {
      run.act(action, run.events.length)
      await run.pending
    }
    await run.expire()
    assert.equal(run.host.engine, engine)
    const requests = []
    return run.events.map(({ run, at, request, ...event }) => {
      if (request && !requests.includes(request)) requests.push(request)
      for (const worker of Object.values(event.workers)) delete worker.deadline
      return { ...event, request: requests.indexOf(request) }
    })
  } finally {
    delete process.env.EA_HOST
    if (selected !== undefined) process.env.EPHEMERAL_ENGINE = selected
  }
}

for (const example of ['storage', 'release', 'order']) for (const actions of [
  ['approve', 'read', 'revoke', 'retry', 'renew', 'readAgain', 'finish'],
  ['approve', 'race', 'finish'],
  ['approve', 'read', 'publish', 'finish'],
  ['approveRun'],
]) {
  test(example + ' ' + actions.join(', ') + ' looks the same on both hosts', options, async () => {
    const python = await events('python', example, actions)
    assert.deepEqual(await events('rust', example, actions), python)
    assert.equal(python.at(-1).phase, 'finished')
  })
}

test('a worker cannot turn a withheld read into a finding', () => {
  const effects = { reads: 1, released: false, reason: 'cancelled' }
  assert.deepEqual(judged(effects, { finding: true }, 'release'), { ...effects, denied: true })
})

// The limit is for the commands after the stop: each is refused at once, not when its own deadline passes.
test('a host that stops during the lookup releases and publishes nothing', { ...options, timeout: 10000 }, async () => {
  const host = await openHost({ engine: 'rust' })
  await host.start('a')
  await host.command('approve', { alias: 'a', key: 'first', resource: 'alpha' })
  const kinds = []
  await assert.rejects(host.read('a', 'first', 'alpha', undefined, kind => {
    kinds.push(kind)
    if (kind === 'lookup') process.kill(host.pid, 'SIGKILL')
  }), /disconnected/)
  assert.deepEqual(kinds, ['allowed', 'lookup'])
  await assert.rejects(host.read('a', 'first', 'alpha'), /disconnected/)
  await assert.rejects(host.command('publish', { alias: 'a', key: 'first', claim: true, request: '0'.repeat(24) }))
  await assert.rejects(host.close(), /Host cleanup unconfirmed/)
})

test('a host that dies with the provider answer unread is gone, and nothing is released', options, async () => {
  const host = await openHost({ engine: 'rust' })
  await host.start('a')
  await host.command('approve', { alias: 'a', key: 'first', resource: 'alpha' })
  const kinds = []
  await assert.rejects(host.read('a', 'first', 'alpha', undefined, kind => {
    kinds.push(kind)
    if (kind !== 'lookup') return
    // Stopped, the host cannot read the answer that is written next. Its death then leaves those bytes unread:
    // Linux resets this end of the provider channel, where Darwin ends it.
    process.kill(host.pid, 'SIGSTOP')
    setImmediate(() => process.kill(host.pid, 'SIGKILL'))
  }), /disconnected/)
  assert.deepEqual(kinds, ['allowed', 'lookup'])
  await assert.rejects(host.read('a', 'first', 'alpha'), /disconnected/)
  await assert.rejects(host.command('publish', { alias: 'a', key: 'first', claim: true, request: '0'.repeat(24) }),
    /disconnected/)
  await assert.rejects(host.close(), /Host cleanup unconfirmed/)
})

// While this thread waits here it reads nothing. The next write then meets a host that is already gone, before
// this process has read the end of any channel. Darwin and Linux both fail that write.
const block = () => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 200)

test('an answer written to a host that has gone ends that host and not this process', options, async () => {
  const host = await openHost({ engine: 'rust' })
  await host.start('a')
  await host.command('approve', { alias: 'a', key: 'first', resource: 'alpha' })
  // The provider writes its answer on the stream that a readline interface reads.
  await assert.rejects(host.read('a', 'first', 'alpha', undefined, kind => {
    if (kind !== 'lookup') return
    process.kill(host.pid, 'SIGKILL')
    block()
  }), /disconnected/)
  await assert.rejects(host.read('a', 'first', 'alpha'), /disconnected/)
  await assert.rejects(host.close(), /Host cleanup unconfirmed/)
})

test('a command written to a host that has gone ends that host and not this process', options, async () => {
  const host = await openHost({ engine: 'rust' })
  process.kill(host.pid, 'SIGKILL')
  block()
  await assert.rejects(host.command('retire', { alias: 'a' }), /disconnected/)
  await assert.rejects(host.command('retire', { alias: 'a' }), /disconnected/)
  await assert.rejects(host.close(), /Host cleanup unconfirmed/)
})

test('a worker that dies during the lookup gets nothing, and its read still counts', options, async t => {
  const host = await openHost({ engine: 'rust' })
  t.after(() => host.close())
  const pid = await host.start('a')
  await host.command('approve', { alias: 'a', key: 'first', resource: 'alpha' })
  const gone = async () => {
    for (;;) {
      try { process.kill(pid, 0) } catch { return }
      await delay(5)
    }
  }
  const { reads, released, disconnected } = await host.read('a', 'first', 'alpha', undefined, kind => {
    if (kind === 'lookup') return process.kill(pid, 'SIGKILL') && gone()
  })
  assert.deepEqual({ reads, released, disconnected }, { reads: 1, released: false, disconnected: true })
})

// A real worker process that does not keep to one request and one honest answer.
const rogue = new URL('./rust-worker.mjs', import.meta.url)

test('a release is what the host logged, whatever the worker answers', options, async t => {
  const host = await openHost({ engine: 'rust', worker: rogue, quantity: 1 })
  t.after(() => host.close())
  await host.start('a')
  await host.command('approve', { alias: 'a', key: 'first', resource: 'alpha' })
  // The host cancels after the lookup, so it releases nothing. The worker still claims a match.
  const { reads, released, reason, denied, matchesEast } = await host.read('a', 'first', 'alpha', 'afterSQL')
  assert.deepEqual({ reads, released, reason, denied, matchesEast },
    { reads: 1, released: false, reason: 'cancelled', denied: true, matchesEast: undefined })
})

test('a worker that asks again ends its turn, and the release is still reported', options, async t => {
  const host = await openHost({ engine: 'rust', worker: rogue })
  t.after(() => host.close())
  await host.start('a')
  await host.command('approve', { alias: 'a', key: 'first', resource: 'alpha' })
  const kinds = []
  // Its second request is denied. That denial must not hide the first one's release.
  await assert.rejects(host.read('a', 'first', 'alpha', undefined, kind => { kinds.push(kind) }),
    /Worker asked more than once/)
  assert.deepEqual(kinds, ['allowed', 'lookup', 'released'])
})

// A real worker process that keeps its handle and asks six more times after its turn.
const late = new URL('./rust-late-worker.mjs', import.meta.url)
const releases = events => events.filter(event => event.phase === 'release' && event.decision === 'allow').length

// What the host logged for the `nth` request of a worker, once its outcome is there.
async function outcome(host, alias, nth) {
  for (;;) {
    const events = await host.log()
    const invoke = events.filter(event => event.phase === 'invoke' && event.principal === alias)[nth]
    const done = invoke && (invoke.decision === 'deny' ? invoke
      : events.find(event => event.request_id === invoke.request_id && event.phase !== 'invoke'))
    if (done) return { events, invoke, done }
    await delay(20)
  }
}

test('requests after the turn get nothing, and the next turn is judged by itself', { ...options, timeout: 20000 },
  async t => {
    const host = await openHost({ engine: 'rust', worker: late })
    t.after(() => host.close())
    await host.start('a')
    await host.command('approve', { alias: 'a', key: 'first', resource: 'alpha' })
    const kinds = []
    const first = await host.read('a', 'first', 'alpha', undefined, kind => { kinds.push(kind) })
    assert.deepEqual([first.reads, first.released, first.matchesEast], [1, true, true])
    // The approval is still live and the worker kept its handle. These six requests come after the turn was judged.
    const { events } = await outcome(host, 'a', 6)
    assert.deepEqual(events.filter(event => !['approve', 'invoke'].includes(event.phase)).map(event => event.phase),
      ['release', 'failed', 'failed', 'failed', 'failed', 'failed', 'failed'])
    assert.deepEqual(kinds, ['allowed', 'lookup', 'released'])
    // Known, and fail closed: the service holds the evidence of a read only until that worker asks again under
    // the same handle. So the finding of this turn can no longer be published.
    assert.deepEqual(await host.command('publish', { alias: 'a', key: 'first', claim: first.matchesEast,
      request: first.request }), { rejected: true })
    await host.command('approve', { alias: 'a', key: 'second', resource: 'alpha' })
    const second = await host.read('a', 'second', 'alpha')
    assert.deepEqual([second.reads, second.released, second.matchesEast], [1, true, true])
  })

test('a request from another worker during a turn gets nothing and is no read of that turn',
  { ...options, timeout: 20000 }, async t => {
    const host = await openHost({ engine: 'rust', worker: late })
    t.after(() => host.close())
    await host.start('a')
    await host.start('b')
    await host.command('approve', { alias: 'b', key: 'early', resource: 'beta' })
    await host.command('approve', { alias: 'a', key: 'first', resource: 'alpha' })
    assert.equal((await host.read('b', 'early', 'beta')).released, true)
    // The turn of `a` stays open in its lookup until the host has decided the request that `b` makes meanwhile.
    // Only the first lookup waits: a provider that also serves `b` must show as a second read, not as a hang.
    let other
    const named = new Set()
    const turn = await host.read('a', 'first', 'alpha', undefined, (kind, request) => {
      named.add(request)
      if (kind === 'lookup' && !other) return (other = outcome(host, 'b', 1))
    })
    other = await other
    // One read, and every event of the turn names its own request.
    assert.deepEqual([turn.reads, [...named].length, ...named], [1, 1, turn.request])
    assert.deepEqual([turn.released, turn.matchesEast], [true, true])
    const own = other.events.findIndex(event => event.phase === 'invoke' && event.principal === 'a')
    assert.ok(own >= 0 && own < other.events.indexOf(other.invoke), 'the other worker asked during this turn')
    assert.deepEqual([other.done.phase, other.done.reason], ['failed', 'retry_permitted'])
    assert.equal(releases(await host.log()), 2)
  })

test('a turn with no request leaves no live approval for a later one', { ...options, timeout: 20000 }, async t => {
  const host = await openHost({ engine: 'rust', worker: late, quantity: 0 })
  t.after(() => host.close())
  await host.start('a')
  await host.command('approve', { alias: 'a', key: 'first', resource: 'alpha' })
  const kinds = []
  await assert.rejects(host.read('a', 'first', 'alpha', undefined, kind => { kinds.push(kind) }), /Host refused turn/)
  const { events, done } = await outcome(host, 'a', 0)
  assert.deepEqual([done.phase, done.decision], ['invoke', 'deny'])
  assert.equal(releases(events), 0)
  assert.deepEqual(kinds, [])
})

test('a lookup that outlasts the host fails the turn, and its late answer releases nothing',
  { ...options, timeout: 40000 }, async t => {
    const host = await openHost({ engine: 'rust' })
    t.after(() => host.close())
    await host.start('a')
    await host.command('approve', { alias: 'a', key: 'first', resource: 'alpha' })
    // The host gives its provider 10 s. This lookup takes longer, so the host has given up when the row comes.
    let late
    await assert.rejects(host.read('a', 'first', 'alpha', undefined, kind => {
      if (kind === 'lookup') return (late = delay(10500))
    }), /Host refused turn/)
    await late
    await delay(200)
    // No release, and the turn that failed left no live approval.
    assert.deepEqual((await host.log()).map(event => event.phase), ['approve', 'invoke', 'failed', 'cancelled'])
  })

// A real worker process that asks with no pause: `quantity` times in its turn, and without end after a turn for
// 'beta'.
const flood = new URL('./rust-flood-worker.mjs', import.meta.url)

test('a worker that floods its own turn gets one row, and the page is told of every release',
  { ...options, timeout: 30000 }, async t => {
    const host = await openHost({ engine: 'rust', worker: flood, quantity: 400 })
    t.after(() => host.close())
    await host.start('a')
    await host.command('approve', { alias: 'a', key: 'first', resource: 'alpha' })
    const kinds = []
    await assert.rejects(host.read('a', 'first', 'alpha', undefined, kind => { kinds.push(kind) }),
      /Worker asked more than once/)
    await host.stop('a')
    // The approval was live for all 400 requests. Only the first one found a row.
    const told = kind => kinds.filter(told => told === kind).length
    assert.deepEqual({ lookups: told('lookup'), told: told('released'), released: releases(await host.log()) },
      { lookups: 1, told: 1, released: 1 })
  })

test('workers that flood during the turn of another cannot fail that turn', { ...options, timeout: 30000 },
  async t => {
    const host = await openHost({ engine: 'rust', worker: flood, quantity: 1 })
    t.after(() => host.close())
    for (const alias of ['a', 'b', 'c']) await host.start(alias)
    await host.command('approve', { alias: 'a', key: 'first', resource: 'alpha' })
    for (const alias of ['b', 'c']) {
      await host.command('approve', { alias, key: alias, resource: 'beta' })
      assert.equal((await host.read(alias, alias, 'beta')).released, true)
    }
    // `b` and `c` now ask without end under their live approvals, and the bridge looks at the log for each of
    // their requests. Looks that ran beside each other would read one part of the log twice and skip the next.
    // One turn can be lucky, so `a` takes five.
    for (const alias of ['b', 'c']) await outcome(host, alias, 1)
    const turns = []
    for (let round = 0; round < 5; round++) {
      turns.push(await host.read('a', 'first', 'alpha', undefined, kind => kind === 'lookup' ? delay(100) : undefined))
      assert.deepEqual([turns[round].reads, turns[round].released, turns[round].matchesEast], [1, true, true])
    }
    // Nothing makes `b` or `c` ask between the last release and its stop, so wait until each has asked again.
    const invokes = (events, alias) => events.filter(event => event.phase === 'invoke' && event.principal === alias)
    const before = await host.log()
    for (const alias of ['b', 'c']) await outcome(host, alias, invokes(before, alias).length)
    for (const alias of ['b', 'c', 'a']) await host.stop(alias)
    const events = await host.log()
    const at = (turn, phase) => events.findIndex(event => event.request_id === turn.request && event.phase === phase)
    for (const alias of ['b', 'c']) {
      const asked = events.flatMap((event, index) =>
        event.phase === 'invoke' && event.principal === alias ? [index] : [])
      assert.ok(asked.filter(index => index < at(turns[0], 'invoke')).length > 1, alias + ' asked before these turns')
      assert.ok(asked.at(-1) > at(turns[4], 'release'), alias + ' still asked after these turns')
    }
    assert.equal(releases(events), 7)
  })

test('after a failed turn the page shows what the host holds: one read, one release, no live permission',
  { ...options, timeout: 30000 }, async t => {
    const run = new Investigation()
    t.after(() => run.expire())
    await run.begin()
    run.host = await openHost({ engine: 'rust', worker: flood, quantity: 400 })
    for (const action of ['approve', 'read']) {
      run.act(action, run.events.length)
      await run.pending
    }
    assert.equal(run.phase, 'failed')
    const events = await run.host.log()
    const { permission, reads, releases: released } = run.workers.a
    assert.deepEqual({ permission, reads, released }, { permission: 'Revoked', reads: 1, released: releases(events) })
    // The bridge cancelled the approval of the failed turn and no other.
    assert.equal(run.workers.b.permission, 'Active')
    assert.deepEqual(events.filter(event => event.phase === 'cancelled').map(event => event.worker), ['a'])
  })

test('two turns that are asked for at once wait for each other', options, async t => {
  const host = await openHost({ engine: 'rust' })
  t.after(() => host.close())
  await host.start('a')
  await host.start('b')
  await host.command('approve', { alias: 'a', key: 'first', resource: 'alpha' })
  await host.command('approve', { alias: 'b', key: 'early', resource: 'beta' })
  // One provider serves one turn. A second turn that opened beside the first would take its requests.
  const turns = await Promise.all([host.read('a', 'first', 'alpha'), host.read('b', 'early', 'beta')])
  assert.deepEqual(turns.map(turn => [turn.reads, turn.released]), [[1, true], [1, true]])
})

test('a name that the host does not bind starts no worker', options, async t => {
  const host = await openHost({ engine: 'rust' })
  t.after(() => host.close())
  await assert.rejects(host.start('Not An Alias'), /Unverified worker/)
})

test('a worker whose turn fails leaves by itself', options, async t => {
  const host = await openHost({ engine: 'rust' })
  t.after(() => host.close())
  await host.start('a')
  // The storage worker cannot ask for this resource, so its turn throws before any request.
  await assert.rejects(host.read('a', 'first', 'gamma'), /Host refused turn/)
  assert.equal(await host.stop('a'), 1)
})

test('a service that stops answering is ended', { ...options, timeout: 30000 }, async t => {
  const host = await openHost({ engine: 'rust' })
  // Whatever this test finds, a stopped service must not outlive it.
  t.after(() => { try { process.kill(host.pid, 'SIGKILL') } catch {} })
  process.kill(host.pid, 'SIGSTOP')
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const silent = assert.rejects(host.command('retire', { alias: 'a' }), /Tool host silent/)
  t.mock.timers.tick(15000)
  t.mock.timers.reset()
  await silent
  await assert.rejects(host.close(), /Host cleanup unconfirmed/)
})

test('what the Rust host does not serve is refused by name', options, async t => {
  for (const option of ['postgres', 'live', 'north', 'recoveryFile', 'conflict']) {
    await assert.rejects(openHost({ engine: 'rust', [option]: true }), /Not served by the Rust host/)
  }
  await assert.rejects(openHost({ engine: 'other' }), /Unknown host engine/)
  const host = await openHost({ engine: 'rust' })
  t.after(() => host.close())
  for (const op of ['freeze', 'fault', 'restart']) {
    await assert.rejects(host.command(op, {}), /Not served by the Rust host/)
  }
})

test('a missing service fails these tests, except in a local run that opts out', options, async () => {
  const file = fileURLToPath(import.meta.url)
  const run = extra => promisify(execFile)(process.execPath, ['--test', file],
    { env: { EA_RUST_SERVICE: file + '.absent', ...extra } }).then(() => 'ran', () => 'failed')
  assert.deepEqual(await Promise.all([run({}), run({ EA_SKIP_RUST: '1' }), run({ EA_SKIP_RUST: '1', CI: 'true' })]),
    ['failed', 'ran', 'failed'])
})
