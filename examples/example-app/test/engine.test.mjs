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

test('an unknown engine stops the host before any approval', async t => {
  process.env.EPHEMERAL_ENGINE = 'unknown'
  t.after(() => {
    if (engine === 'python') delete process.env.EPHEMERAL_ENGINE
    else process.env.EPHEMERAL_ENGINE = engine
  })
  await assert.rejects(openHost())
  const run = new Investigation()
  await run.begin()
  await run.act('approve', 1)
  assert.equal(run.phase, 'failed')
  assert.equal(run.events.some(e => ['granted', 'lookup'].includes(e.kind)), false)
})
