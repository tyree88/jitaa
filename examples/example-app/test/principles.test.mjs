import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { once } from 'node:events'
import { execFileSync } from 'node:child_process'
import { appendFileSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { CheckRequired, axes, check, checks, classes, evidence, js, register, status, strays, tagged } from '../runtime/principles.mjs'

test('the register lists every principle once with its documented status', () => {
  const list = register()
  assert.deepEqual(list.map(p => p.id), Array.from({ length: 47 }, (_, i) => 'P' + String(i + 1).padStart(2, '0')))
  for (const p of list) {
    assert.match(p.status, /^(Implemented|Partial|Proposed)$/)
    assert.ok(p.title && p.group && (p.claim || p.unproven), p.id)
    // An implemented or partial principle without a runnable check would overstate the register.
    if (p.status !== 'Proposed') assert.ok(p.runnable, p.id + ' has no tagged test')
  }
})

test('every principle splits its test into numbered clauses', () => {
  for (const p of register()) {
    assert.ok(p.clauses.length, p.id + ' has no test clauses')
    for (const c of p.clauses) assert.ok(c.text.length > 20, c.id)
  }
  assert.match(register().find(p => p.id === 'P19').clauses[0].text, /^The audit preserves both/)
})

test('a clause line the scanner cannot read fails instead of turning into prose', () => {
  const doc = readFileSync(new URL('../../../docs/architecture-principles.md', import.meta.url), 'utf8')
  const line = '- <a id="p04-5"></a>**P04.5** '
  assert.ok(doc.includes(line))
  for (const broken of ['- **P04.5** ', '* <a id="p04-5"></a>**P04.5** ', '  - <a id="p04-5"></a>**P04.5** ', '- <a id="p04-4"></a>**P04.4** ', '- <a id="p05-5"></a>**P05.5** '])
    assert.throws(() => register([], doc.replace(line, broken)), /register clause out of place/, broken)
  // A retired clause leaves a gap: the numbers that remain keep their meaning.
  assert.deepEqual(register([], doc.replace(/- <a id="p04-4"><\/a>[^\n]*\n/, '')).find(p => p.id === 'P04').clauses.map(c => c.id),
    ['P04.1', 'P04.2', 'P04.3', 'P04.5'])
  assert.throws(() => register([{ test: 'x', ids: ['P04.99'], axes: [] }], doc), /P04\.99 is not in the register/)
  // A clause that wraps would lose its second line.
  const clause = doc.split('\n').find(l => l.startsWith(line))
  for (const wrapped of ['\n  and a second line', '\nand a lazy second line', '\n\n  and an indented paragraph',
    '\n#185 is not a heading, so the line continues the clause', '\n<a id="x"></a> starts no anchor line, so the line continues'])
    assert.throws(() => register([], doc.replace(clause, clause + wrapped)), /register clause wraps/, JSON.stringify(wrapped))
  // A new list item, or a paragraph indented less than a list item's text, does not continue the clause.
  for (const after of ['\n- Note: a plain bullet after the clause.', '\n\n A paragraph indented by one space.'])
    assert.doesNotThrow(() => register([], doc.replace(clause, clause + after)), JSON.stringify(after))
})

test('every tag names a principle or clause in the register', () => {
  const known = new Set(register().flatMap(p => [p.id, ...p.clauses.map(c => c.id)]))
  for (const { test, ids } of evidence()) for (const id of ids) assert.ok(known.has(id), id + ' is tagged on ' + JSON.stringify(test) + ' but is not in the register')
})

test('status follows clause coverage', () => {
  const clauses = (...tests) => tests.map(n => ({ tests: Array(n).fill('t') }))
  assert.equal(status(clauses(1, 2)), 'Implemented')
  assert.equal(status(clauses(1, 0)), 'Partial')
  assert.equal(status(clauses(0, 0)), 'Proposed')
  assert.equal(status([]), 'Proposed')
})

test('the register states the status its tagged clauses compute', () => {
  const list = register()
  const drift = list.filter(p => p.status !== p.computed).map(p => p.id + ' says ' + p.status + ', its clauses give ' + p.computed)
  // Work still to prove belongs in a clause, or an implemented heading would overstate it.
  for (const p of list) if (p.computed === 'Implemented' && p.unproven) drift.push(p.id + ' is implemented but names work still to prove')
  const count = s => list.filter(p => p.computed === s).length
  const stated = /Of the 47 principles, \*\*(\d+) (?:is|are) implemented\*\*, \*\*(\d+) (?:is|are) partial\*\* and \*\*(\d+) (?:is|are) proposed\*\*/
    .exec(readFileSync(new URL('../../../docs/architecture-principles.md', import.meta.url), 'utf8'))
  assert.ok(stated, 'the register no longer states its counts')
  if (stated.slice(1).map(Number).join() !== [count('Implemented'), count('Partial'), count('Proposed')].join()) drift.push('summary counts')
  assert.deepEqual(drift, [])
})

test('axes name every suite that runs a tagged test', t => {
  const dir = mkdtempSync(join(tmpdir(), 'suites-'))
  t.after(() => rmSync(dir, { recursive: true }))
  writeFileSync(join(dir, 'cases.py'), 'class Cases:\n    def test_x(self):\n        pass\n\n    def test_y(self):\n        pass\n')
  writeFileSync(join(dir, 'test_stores.py'), 'class MemoryTests(Cases, unittest.TestCase):\n    pass\n\n' +
    'class SQLiteTests(Cases, unittest.TestCase):\n    def test_x(self):\n        super().test_x()\n\n    def test_y(self):\n        self.skipTest("other body")\n\n' +
    'class SignedSQLiteTests(SQLiteTests):\n    pass\n')
  const table = classes(dir)
  // An override that does not call super() runs a different test.
  assert.deepEqual(axes(table, 'cases.py', 'Cases', 'test_x'), ['memory', 'sqlite', 'signed'])
  assert.deepEqual(axes(table, 'cases.py', 'Cases', 'test_y'), ['memory'])
  writeFileSync(join(dir, 'test_diamond.py'), 'class Left(Cases):\n    pass\n\nclass Right(Cases):\n    pass\n\nclass DiamondTests(Left, Right):\n    pass\n')
  assert.throws(() => axes(classes(dir), 'cases.py', 'Cases', 'test_x'), /inherits a class twice/)
  // Axes are the suites the check runs. The Rust binding and Docker suites inherit the case but run elsewhere.
  const of = name => evidence().find(e => typeof e.test === 'string' ? e.test.endsWith('.' + name) : e.test.name === name)
  const shared = of('SignedSQLiteAuthorizationTests.test_only_one_request_gets_the_last_read')
  assert.deepEqual([shared.axes, shared.elsewhere], [['memory', 'sqlite', 'signed'], ['rust', 'docker']])
  assert.deepEqual(of('SQLiteAuthorizationTests.test_read_budget_survives_restart').axes, ['sqlite', 'signed'])
  assert.deepEqual(of('SignedSQLiteAuthorizationTests.test_every_record_is_signed_in_one_chain').axes, ['signed'])
  assert.deepEqual(of('denial starts no worker').axes, [])
})

test('a tagged case runs only in test classes that run its own body', t => {
  const dir = mkdtempSync(join(tmpdir(), 'runners-'))
  t.after(() => rmSync(dir, { recursive: true }))
  writeFileSync(join(dir, 'cases.py'), 'class Cases:\n    # principle P04.1\n    def test_x(self):\n        assert False\n')
  // An override without super() runs another body, so it is not evidence for the tag.
  writeFileSync(join(dir, 'test_a.py'), 'class ATests(Cases, unittest.TestCase):\n    def test_x(self):\n        pass\n')
  assert.throws(() => tagged(join(dir, 'cases.py')), /no test class runs Cases\.test_x/)
  writeFileSync(join(dir, 'test_b.py'), 'class BTests(Cases, unittest.TestCase):\n    pass\n')
  assert.deepEqual(tagged(join(dir, 'cases.py')).map(e => e.test), ['test_b.BTests.test_x'])
  // Python keeps only the last of two definitions, so a tag above the first would credit the wrong body.
  // A commented-out super() call runs nothing.
  writeFileSync(join(dir, 'test_d.py'), 'class DTests(Cases, unittest.TestCase):\n    def test_x(self):\n        # super().test_x()\n        pass\n')
  // Nor does a call in an inline comment or a docstring. A statement that starts with the call does.
  writeFileSync(join(dir, 'test_e.py'), 'class ETests(Cases, unittest.TestCase):\n    def test_x(self):\n        pass  # super().test_x()\n')
  writeFileSync(join(dir, 'test_f.py'), 'class FTests(Cases, unittest.TestCase):\n    def test_x(self):\n        """Unlike super().test_x(), skip the body."""\n')
  writeFileSync(join(dir, 'test_g.py'), 'class GTests(Cases, unittest.TestCase):\n    def test_x(self):\n        super().test_x()  # the shared body\n')
  assert.deepEqual(tagged(join(dir, 'cases.py')).map(e => e.test), ['test_b.BTests.test_x', 'test_g.GTests.test_x'])
  writeFileSync(join(dir, 'test_c.py'), 'class CTests(unittest.TestCase):\n    def test_y(self):\n        pass\n\n    def test_y(self):\n        pass\n')
  assert.throws(() => classes(dir), /CTests defines test_y twice/)
})

test('a principle tag in a file the scanner does not read is found', t => {
  const dir = mkdtempSync(join(tmpdir(), 'strays-'))
  t.after(() => rmSync(dir, { recursive: true }))
  execFileSync('git', ['init', '-q'], { cwd: dir })
  for (const [file, text] of [['tests/test_a.py', '    # principle P04\n'], ['lab/probe.py', '    # principle P04.1\n'],
    ['rust/tests/parity.rs', '// principle P10\n'], ['examples/example-app/test/relay.py', '    # principle P02\n'], ['docs/notes.md', '```\n# principle P04\n```\n']]) {
    mkdirSync(join(dir, file, '..'), { recursive: true })
    writeFileSync(join(dir, file), text)
  }
  assert.deepEqual(strays(dir), ['lab/probe.py', 'rust/tests/parity.rs'])
  assert.deepEqual(strays(), [])
  // Outside a git checkout, or without git, the scan cannot look, so it reports nothing rather than break the page.
  assert.deepEqual(strays(tmpdir()), [])
  const path = process.env.PATH
  t.after(() => { process.env.PATH = path })
  process.env.PATH = ''
  assert.deepEqual(strays(dir), [])
  // Any other git failure stops the scan: an empty list would hide every stray.
  // A broken repository config fails on every runner; an ownership check does not where git trusts every directory.
  process.env.PATH = path
  appendFileSync(join(dir, '.git', 'config'), '[core\n')
  assert.throws(() => strays(dir), /bad config/)
})

test('tags in shared cases, relay tests and JS tests each reach a command', () => {
  const argv = id => checks()[id].flatMap(c => c.argv)
  // A shared case runs in every test class that runs its body, in any test file.
  assert.ok(argv('P17').includes('test_authorization.AuthorizationTests.test_shared_read_contract'))
  assert.ok(argv('P17').includes('test_sqlite_authorization.SQLiteAuthorizationTests.test_shared_read_contract'))
  assert.ok(argv('P17').includes('test_sqlite_authorization.SignedSQLiteAuthorizationTests.test_shared_read_contract'))
  assert.ok(argv('P06').includes('test_broken_sdk.PythonBrokenSDKTests.test_control_trusting_cached_allow_discloses_canary'))
  assert.ok(argv('P02').includes('RelayTests.test_bad_assessment_never_publishes'))
  assert.ok(argv('P02').includes('--test-name-pattern=^status checks respond to changed data on either side of each threshold$'))
})

test('every mapped check runs at least one real test and passes', { timeout: 300_000 }, async t => {
  // Only this sweep shares a scan. A Playground request still discovers its own evidence.
  const found = evidence(), table = checks(found)
  for (const p of register(found).filter(p => p.runnable)) {
    const result = await check(p.id, table, (index, label) => {
      t.diagnostic(`${p.id} starting ${index + 1}/${table[p.id].length} ${label.slice(0, 100)}`)
    })
    t.diagnostic(`${p.id} ran ${result.ran} tests in ${result.seconds}s`)
    assert.ok(result.ran > 0, p.id + ' matched no test')
    // The SQLite recovery check has no Rust engine. Its own skip is the only result other than a pass allowed here.
    const skipped = c => process.env.EPHEMERAL_ENGINE === 'rust' && c.tail.includes("skipped 'The SQLite store decides in Python only'") && /^OK/m.test(c.tail)
    assert.ok(result.commands.every(c => c.ok || skipped(c)), p.id + ' failed\n' + result.commands.map(c => c.tail).join('\n'))
  }
})

test('a labelled limit is read from the register and clauses stay out of the prose', () => {
  const list = register()
  const find = id => list.find(p => p.id === id)
  assert.match(find('P37').unproven, /^Define the commission before execution/)
  assert.match(find('P09').clauses[0].text, /^An authorized summary/)
  assert.doesNotMatch(find('P09').claim + find('P09').unproven, /P09\.1/)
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
  fails('clause.py', 'class ATests:\n    # principle P04.x\n    def test_x(self):\n        pass\n', /names P04 or P04\.2/)
  fails('stacked.py', 'class ATests:\n    # principle P04.1\n    # principle P05.1\n    def test_x(self):\n        pass\n', /one principle tag/)
})

test('a filter that matches no test fails the check', async () => {
  const result = await check('X', { X: [js('binding.test.mjs', 'no test has this name')] })
  assert.deepEqual([result.ok, result.ran], [false, 0])
})

test('an expected failure or a failing todo test is not a pass', async t => {
  const dir = mkdtempSync(join(tmpdir(), 'xfail-'))
  t.after(() => rmSync(dir, { recursive: true }))
  writeFileSync(join(dir, 'test_xf.py'), 'import unittest\n\nclass XTests(unittest.TestCase):\n    @unittest.expectedFailure\n    def test_x(self):\n        assert False\n')
  writeFileSync(join(dir, 'todo.test.mjs'), "import { test } from 'node:test'\ntest('t', { todo: true }, () => { throw new Error('x') })\n")
  const result = await check('X', { X: [
    { label: 'xfail', cwd: dir, argv: ['python3', '-B', '-m', 'unittest', '-v', 'test_xf'] },
    { label: 'todo', cwd: dir, argv: [process.execPath, join(dir, 'todo.test.mjs')] },
  ] })
  assert.deepEqual(result.commands.map(c => [c.label, c.ok, c.ran]), [['xfail', false, 1], ['todo', false, 1]])
})

test('coloured runner output still yields the test count', async t => {
  // A server started from a colour terminal passes FORCE_COLOR to every nested runner.
  const before = process.env.FORCE_COLOR
  process.env.FORCE_COLOR = '1'
  t.after(() => before === undefined ? delete process.env.FORCE_COLOR : process.env.FORCE_COLOR = before)
  const result = await check('X', { X: [js('principles.test.mjs', '^every tag names a principle or clause in the register$')] })
  assert.deepEqual([result.ok, result.ran], [true, 1])
})

test('a principle without an implementation reports that a check is required', async t => {
  await assert.rejects(check('P19'), CheckRequired)
  const { playground } = await import('../runtime/api.mjs')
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
