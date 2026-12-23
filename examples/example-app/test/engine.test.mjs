import { test } from 'node:test'
import assert from 'node:assert/strict'
import { openHost } from '../runtime/bridge.mjs'
import { Investigation } from '../runtime/run.mjs'

const engine = process.env.EPHEMERAL_ENGINE ?? 'python'

for (const example of ['storage', 'release', 'order']) {
  test(example + ' reads are decided by the selected engine', async t => {
    const run = new Investigation()
    t.after(() => run.expire())
    await run.begin({ example })
    for (const action of ['approve', 'read', 'revoke', 'retry', 'renew', 'readAgain']) {
      assert.ok(await run.act(action, run.events.length))
    }
    const count = kind => run.events.filter(e => e.kind === kind).length
    assert.deepEqual([count('lookup'), count('released'), count('published')], [4, 4, 2])
    // Each lookup, each delivered result and each published finding needs its own approval.
    assert.deepEqual(await run.host.command('engine'), { engine, allowed: 10, by_rust: engine === 'rust' ? 10 : 0 })
  })
}

// EA_HOST names the host process that the JavaScript client starts. This one is Python, on the engine above.
for (const [name, value] of [['EPHEMERAL_ENGINE', 'unknown'], ['EA_HOST', engine === 'rust' ? 'unknown' : 'rust']]) test(name + '=' + value + ' stops the host before any approval', async t => {
  const before = process.env[name]
  process.env[name] = value
  t.after(() => {
    if (before === undefined) delete process.env[name]
    else process.env[name] = before
  })
  // EA_HOST=rust makes the JavaScript client start the Rust host (#135). A Python host started all the same stops.
  await assert.rejects(openHost({ engine: 'python' }).then(host => host.close()))
  if (value === 'rust') return // That run is the Rust host's own: rust.test.mjs and rust-setup.test.mjs.
  const run = new Investigation()
  t.after(() => run.expire())
  await run.begin()
  await run.act('approve', 1)
  assert.equal(run.phase, 'failed')
  assert.equal(run.events.some(e => ['granted', 'lookup'].includes(e.kind)), false)
})
