import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { once } from 'node:events'
import { playground } from '../runtime/api.mjs'
import { Recovery } from '../runtime/recovery.mjs'

test('reload waits for the pending recovery observation without repeating it', async () => {
  const lab = new Recovery()
  const turn = Promise.withResolvers()
  lab.observe = () => turn.promise
  const first = lab.advance('initial')
  const reload = lab.snapshot()
  assert.equal(await lab.advance('initial'), false)
  const row = { action: 'initial', reads: 1, published: false }
  turn.resolve(row)
  assert.equal(await first, true)
  assert.deepEqual(await reload, { rows: [row], failed: false })
})

// principle P05.2
test('local owner commands stay within one run and replay has no side effects', async t => {
  const server = createServer()
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  const origin = 'http://127.0.0.1:' + server.address().port
  const api = playground(origin)
  server.on('request', api.handle)
  t.after(async () => {
    server.closeAllConnections()
    server.close()
    await api.close()
  })
  const send = (path, cookie = '', body = {}, source = origin) => fetch(origin + '/play/' + path, {
    method: 'POST', headers: { cookie, origin: source, 'content-type': 'application/json' },
    body: JSON.stringify(body),
  })
  assert.equal((await send('start', '', { run: null })).status, 403)
  const login = async () => (await send('session')).headers.get('set-cookie').split(';')[0]
  const first = await login()
  const second = await login()
  const workload = {run:null, mode:'watch', focus:'both', uid:'unknown'}
  assert.equal((await send('workloads', '', workload)).status, 403)
  assert.equal((await send('workloads', first, workload)).status, 409)
  for (const invalid of [{mode:'other'}, {focus:'c'}, {uid:1}, {namespace:'other'}, {path:'other'}]) {
    assert.equal((await send('workloads', first, {...workload,...invalid})).status, 400)
  }
  assert.equal((await send('research', '', {run:null, question:'Discover'})).status, 403)
  for (const input of [{question:' '}, {question:123}, {question:'x'.repeat(501)}, {question:'Inspect', path:'README.md'},
    {question:'Inspect', pod:'other'}, {question:'Inspect', command:'other'}]) {
    assert.equal((await send('research', first, {run:null, ...input})).status, 400)
    assert.equal((await send('workloads', first, {run:null, ...input})).status, 400)
  }
  const pin = {run:null,question:'Diagnose',uid:'unlisted'}
  assert.equal((await send('workloads', first, pin)).status, 409)
  assert.equal((await send('research', first, pin)).status, 400)
  const recovery = (cookie, action) => send('recovery', cookie, { action })
  assert.equal((await recovery('', 'initial')).status, 403)
  assert.equal((await recovery(first, 'fresh')).status, 409)
  assert.equal((await send('recovery', first, { action: 'initial', path: 'other' })).status, 400)
  const starts = await Promise.all([recovery(first, 'initial'), recovery(first, 'initial')])
  assert.deepEqual(starts.map(r => r.status).sort(), [200, 409])
  const snapshot = await (await recovery(first, 'status')).json()
  // The SQLite store has no Rust engine, so a Rust host refuses to open it.
  assert.equal(snapshot.failed, process.env.EPHEMERAL_ENGINE === 'rust')
  assert.deepEqual(snapshot.rows.map(row => row.reads), snapshot.failed ? [] : [1])
  assert.deepEqual((await (await recovery(second, 'status')).json()).rows, [])
  assert.equal((await recovery(second, 'retry')).status, 409)
  const start = async cookie => (await (await send('start', cookie, { run: null })).json()).run
  assert.equal((await send('session', first)).headers.get('set-cookie'), null)
  for (const [example, provider] of [['order', 'QwenFresh'], ['release', 'PostgreSQL'], ['other', 'Synthetic'], ['storage', 'QwenFresh'], ['release', 'QwenChanged']]) {
    assert.equal((await send('start', first, { run: null, example, provider })).status, 400)
  }
  for (const [example, preset] of [['order', 'fresh'], ['release', 'closed'], ['storage', 'two'], ['order', ['two']]]) {
    assert.equal((await send('start', first, { run: null, example, preset })).status, 400)
  }
  const competing = await Promise.all([start(first), start(first)])
  assert.equal(competing.filter(Boolean).length, 1)
  const run = competing.find(Boolean)
  assert.notEqual(run, await start(second))
  const action = { run, seq: 1, action: 'deny', prompt: 'secret-sentinel' }
  assert.equal((await send('action', first, action, 'https://another.example')).status, 403)
  assert.equal((await send('action', second, action)).status, 409)
  assert.equal((await send('action', first, { ...action, preset: 'late' })).status, 400)
  const events = cookie => fetch(origin + '/play/events/' + run, { headers: { cookie } })
  assert.equal((await events(second)).status, 403)
  const interrupted = await events(first)
  await interrupted.body.cancel()
  assert.equal((await send('action', first, action)).status, 200)
  assert.equal((await send('action', first, action)).status, 409)
  const trace = await (await events(first)).text()
  assert.equal(trace, await (await events(first)).text())
  const frames = trace.trimEnd().split('\n\n')
  assert.equal(frames.pop(), 'data: [DONE]')
  assert.deepEqual(frames.map(line => JSON.parse(line.slice('data: '.length)).seq), frames.map((_, i) => i + 1))
  assert.doesNotMatch(trace, /secret-sentinel|prompt|handle|credential|started/)
  assert.equal(trace.match(/"kind":"declined"/g).length, 1)
})
