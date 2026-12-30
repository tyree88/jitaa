import { test } from 'node:test'
import assert from 'node:assert/strict'
import { Investigation } from '../runtime/run.mjs'

test('a revoke passes an in-flight turn, and stale or duplicate commands cannot create a second decision', async t => {
  const run = new Investigation()
  await run.begin({example:'release'})
  t.after(() => run.expire())
  const delivery = Promise.withResolvers()
  run.listeners.add(e => {
    if (e.kind === 'released') delivery.resolve(e)
  })
  assert.equal(run.act('approveRun', 1), true)
  assert.equal(run.act('approveRun', 1), false)
  const event = await Promise.race([delivery.promise, run.pending.then(() => null)])
  assert.equal(event?.alias, 'a')
  assert.equal(run.act('revokeA', 1), false)
  assert.equal(run.act('revokeA', event.seq + 1), false)
  // An observed automatic event stays eligible while this same grant is live.
  assert.equal(run.act('revokeB', event.seq), true)
  assert.equal(run.act('revokeA', event.seq), true)
  assert.equal(run.act('revokeA', event.seq), false)
  await run.pending
  const kinds = alias => run.events.filter(e => e.alias === alias).map(e => e.kind)
  assert.ok(kinds('a').includes('withheld'))
  assert.ok(kinds('a').indexOf('revoked') > kinds('a').indexOf('released'))
  assert.equal(run.workers.a.reads, 1)
  assert.equal(run.workers.a.releases, 1)
  assert.equal(run.workers.b.reads, 0)
  assert.ok(kinds('b').includes('denied'))
  assert.equal(run.events.filter(e => e.kind === 'revoked').length, 2)
  assert.equal(run.events.some(e => ['published','failure','cleanupFailed'].includes(e.kind)), false)
  assert.equal(run.phase, 'finished')
  assert.equal(run.act('revokeB', event.seq), false)
})

test('withdrawal during startup prevents issuance and the run still retires both workers', async t => {
  const run = new Investigation()
  await run.begin()
  t.after(() => run.expire())
  run.act('approveRun', 1)
  assert.equal(run.act('revokeA', 2), true)
  assert.equal(run.act('revokeB', 2), true)
  await run.pending
  assert.equal(run.events.filter(e => e.kind === 'skippedGrant').length, 2)
  assert.ok(!run.events.some(e => ['granted','delivery','released','published'].includes(e.kind)))
  for (const w of Object.values(run.workers)) assert.equal(w.identity, 'Retired')
})

test('shutdown after delivery cancels both assignments and joins the turn once', async () => {
  const run = new Investigation()
  await run.begin()
  const delivery = Promise.withResolvers()
  run.listeners.add(e => { if (e.kind === 'released') delivery.resolve(true) })
  run.act('approveRun', 1)
  assert.equal(await Promise.race([delivery.promise,run.pending]), true)
  await Promise.all([run.expire(),run.expire()])
  assert.equal(run.events.filter(e => e.kind === 'exited').length, 2)
  assert.equal(run.events.filter(e => e.kind === 'checkpoint').length, 1)
  assert.ok(!run.events.some(e => ['published','failure','cleanupFailed'].includes(e.kind)))
})
