import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { once } from 'node:events'
import { playground } from '../runtime/api.mjs'
import { CheckRequired, check, js, register } from '../runtime/principles.mjs'

test('the register lists every principle once with its documented status', () => {
  const list = register()
  assert.deepEqual(list.map(p => p.id), Array.from({ length: 47 }, (_, i) => 'P' + String(i + 1).padStart(2, '0')))
  for (const p of list) {
    assert.match(p.status, /^(Implemented|Partial|Proposed)$/)
    assert.ok(p.title && p.group && (p.claim || p.unproven), p.id)
    // Every proposal must show the test that would prove it.
    if (p.status === 'Proposed') assert.match(p.proposed, /^Test /, p.id)
    // An implemented or partial principle without a runnable check would overstate the register.
    if (p.status !== 'Proposed') assert.ok(p.runnable, p.id + ' has no check')
  }
  assert.ok(list.find(p => p.id === 'P19').proposed.startsWith('Test revocation during a partition'))
})

test('every mapped check runs at least one real test and passes', { timeout: 300_000 }, async () => {
  for (const p of register().filter(p => p.runnable)) {
    const result = await check(p.id)
    assert.ok(result.ran > 0, p.id + ' matched no test')
    assert.ok(result.ok, p.id + ' failed\n' + result.commands.map(c => c.tail).join('\n'))
  }
})

test('a labelled limit and a mid-paragraph test are both read from the register', () => {
  const list = register()
  const find = id => list.find(p => p.id === id)
  assert.match(find('P37').unproven, /^Define the commission before execution/)
  assert.match(find('P09').proposed, /^Test an authorized summary/)
  // P32 opens with its evidence. A later paragraph must not stand in as its statement.
  assert.equal(find('P32').claim, '')
})

test('a filter that matches no test fails the check', async () => {
  const result = await check('X', { X: [js('binding.test.mjs', 'no test has this name')] })
  assert.deepEqual([result.ok, result.ran], [false, 0])
})

test('a principle without an implementation reports that a check is required', async t => {
  await assert.rejects(check('P19'), CheckRequired)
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
  const send = (cookie, body) => fetch(origin + '/play/' + (cookie ? 'principles' : 'session'), {
    method: 'POST', headers: { cookie, origin, 'content-type': 'application/json' }, body: JSON.stringify(body),
  })
  const cookie = (await send('', {})).headers.get('set-cookie').split(';')[0]
  assert.equal((await (await send(cookie, { action: 'list' })).json()).principles.length, 47)
  assert.deepEqual(await (await send(cookie, { action: 'run', id: 'P19' })).json(), { required: true })
  assert.equal((await send(cookie, { action: 'run', id: 'P99' })).status, 400)
  assert.equal((await send(cookie, { action: 'run', id: '../x' })).status, 400)
  const passed = await (await send(cookie, { action: 'run', id: 'P04' })).json()
  assert.equal(passed.ok, true)
  assert.ok(passed.ran >= 5)
})
