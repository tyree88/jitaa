import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { once } from 'node:events'
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { playground } from '../runtime/api.mjs'
import { CheckRequired, check, checks, js, register, tagged } from '../runtime/principles.mjs'

test('the register lists every principle once with its documented status', () => {
  const list = register()
  assert.deepEqual(list.map(p => p.id), Array.from({ length: 47 }, (_, i) => 'P' + String(i + 1).padStart(2, '0')))
  for (const p of list) {
    assert.match(p.status, /^(Implemented|Partial|Proposed)$/)
    assert.ok(p.title && p.group && (p.claim || p.unproven), p.id)
    // Every proposal must show the test that would prove it.
    if (p.status === 'Proposed') assert.match(p.proposed, /^Test /, p.id)
    // An implemented or partial principle without a runnable check would overstate the register.
    if (p.status !== 'Proposed') assert.ok(p.runnable, p.id + ' has no tagged test')
  }
  assert.ok(list.find(p => p.id === 'P19').proposed.startsWith('Test revocation during a partition'))
})

test('every tag names a principle in the register', () => {
  const ids = new Set(register().map(p => p.id))
  for (const id of Object.keys(checks())) assert.ok(ids.has(id), id + ' is tagged on a test but is not in the register')
})

test('tags in shared cases, relay tests and JS tests each reach a command', () => {
  const argv = id => checks()[id].flatMap(c => c.argv)
  // A shared case runs in the test class of its own file. SQLite counts only where SQLite tags it.
  assert.ok(argv('P17').includes('test_authorization.AuthorizationTests.test_shared_read_contract'))
  assert.ok(argv('P17').includes('test_sqlite_authorization.SQLiteAuthorizationTests.test_shared_read_contract'))
  assert.ok(!argv('P04').some(a => a.includes('SQLite')))
  assert.ok(argv('P06').includes('test_broken_sdk.PythonBrokenSDKTests.test_control_trusting_cached_allow_discloses_canary'))
  assert.ok(argv('P02').includes('RelayTests.test_bad_assessment_never_publishes'))
  assert.ok(argv('P02').includes('--test-name-pattern=^status checks respond to changed data on either side of each threshold$'))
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

test('a tag that cannot be attached to a test fails instead of vanishing', t => {
  const dir = mkdtempSync(join(tmpdir(), 'tags-'))
  t.after(() => rmSync(dir, { recursive: true }))
  const fails = (file, text, reason) => {
    writeFileSync(join(dir, file), text)
    assert.throws(() => tagged(join(dir, file)), reason)
  }
  fails('helper.py', 'class ATests:\n    # principle P04\n    def helper(self):\n        pass\n', /directly above a test/)
  fails('empty.py', 'class ATests:\n    # principle\n    def test_x(self):\n        pass\n', /names no principle/)
  fails('header.py', 'class ATests(\n        Base):\n    # principle P04\n    def test_x(self):\n        pass\n', /class header/)
  fails('loop.test.mjs', 'for (const name of names) {\n  // principle P04\n  test(name, () => {})\n}\n', /directly above a test/)
})

test('a filter that matches no test fails the check', async () => {
  const result = await check('X', { X: [js('binding.test.mjs', 'no test has this name')] })
  assert.deepEqual([result.ok, result.ran], [false, 0])
})

test('coloured runner output still yields the test count', async t => {
  // A server started from a colour terminal passes FORCE_COLOR to every nested runner.
  const before = process.env.FORCE_COLOR
  process.env.FORCE_COLOR = '1'
  t.after(() => before === undefined ? delete process.env.FORCE_COLOR : process.env.FORCE_COLOR = before)
  const result = await check('X', { X: [js('principles.test.mjs', '^every tag names a principle in the register$')] })
  assert.deepEqual([result.ok, result.ran], [true, 1])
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
