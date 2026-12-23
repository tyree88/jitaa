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
  process.env.EA_HOST = engine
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

test('a host that stops during the lookup releases and publishes nothing', options, async () => {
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
