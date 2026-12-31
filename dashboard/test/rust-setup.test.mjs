// What a person is told when the Rust host cannot start. None of these needs the compiled service.
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import { openHost } from '../server/bridge.mjs'
import { Recovery } from '../server/recovery.mjs'
import { Investigation } from '../server/run.mjs'

const absent = fileURLToPath(import.meta.url) + '.absent'

// The reasons of the failures that the browser is sent, for one run under `EA_HOST`.
async function failures(host, service, options, ...actions) {
  Object.assign(process.env, { EA_HOST: host, EA_RUST_SERVICE: service })
  try {
    const run = new Investigation()
    await run.begin(options)
    for (const action of actions) {
      run.act(action, run.events.length)
      await run.pending
    }
    await run.expire()
    assert.equal(run.host, undefined)
    assert.deepEqual(run.workers, {})
    return run.events.filter(event => event.kind === 'failure').map(event => event.reason)
  } finally {
    delete process.env.EA_HOST
    delete process.env.EA_RUST_SERVICE
  }
}

test('a run without the Rust service says that the service is required', async () => {
  assert.deepEqual(await failures('rust', absent, {}, 'approve'), ['rust_service_required'])
  assert.deepEqual(await failures('rust', absent, {}, 'approveRun'), ['rust_service_required'])
})

test('a run that the Rust host does not serve names the option', async () => {
  assert.deepEqual(await failures('rust', absent, { live: true }), ['rust_unserved_live'])
  assert.deepEqual(await failures('rust', absent, { provider: 'PostgreSQL' }, 'approve'), ['rust_unserved_postgres'])
  process.env.EA_HOST = 'rust'
  const recovery = new Recovery()
  try {
    await recovery.advance('initial')
    assert.deepEqual(await recovery.snapshot(), { rows: [], failed: 'rust_unserved_recoveryFile' })
  } finally {
    delete process.env.EA_HOST
    await recovery.close()
  }
})

test('a host that EA_HOST does not name is refused by name', async () => {
  assert.deepEqual(await failures('other', absent, {}, 'approve'), ['host_unknown'])
})

test('a program that is not the service starts no host and does not end this process', async () => {
  // `echo` prints one line that is not JSON and leaves.
  process.env.EA_RUST_SERVICE = '/bin/echo'
  try {
    await assert.rejects(openHost({ engine: 'rust' }),
      { message: 'Host startup failed', setup: 'rust_service_required' })
  } finally {
    delete process.env.EA_RUST_SERVICE
  }
})

test('every reason has its words on the page', async () => {
  const page = await readFile(new URL('../app/run-view.jsx', import.meta.url), 'utf8')
  for (const reason of ['rust_service_required', 'host_unknown',
    ...['live', 'postgres', 'north', 'recoveryFile', 'conflict'].map(option => 'rust_unserved_' + option)]) {
    assert.match(page, new RegExp('\\b' + reason + ': \''), reason)
  }
  const shows = { '(demos)/playground/page.jsx': /e\.kind === 'failure' && e\.reason/,
    '(demos)/playground/monitor/page.jsx': /e\.kind === 'failure' && e\.reason/, '(demos)/recovery/page.jsx': /modelErrors\[failed\]/ }
  for (const [view, use] of Object.entries(shows)) {
    assert.match(await readFile(new URL('../app/' + view, import.meta.url), 'utf8'), use)
  }
})
