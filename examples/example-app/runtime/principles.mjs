import { execFile } from 'node:child_process'
import { readdirSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const app = fileURLToPath(new URL('..', import.meta.url))
const root = fileURLToPath(new URL('../../..', import.meta.url))

const py = (...ids) => ({ label: ids.join(' '), cwd: root, env: { PYTHONPATH: 'tests' }, argv: ['python3', '-B', '-m', 'unittest', '-v', ...ids] })
const relay = (...ids) => ({ label: ids.join(' '), cwd: app, env: { PYTHONPATH: '../..:runtime' }, argv: ['python3', '-B', 'test/relay.py', '-v', ...ids] })
// Run the file directly. Under `node --test` a filter that matches nothing still reports the file as one passing test.
export const js = (file, pattern) => ({ label: file + ' · ' + pattern, cwd: app, argv: [process.execPath, '--test-name-pattern=' + pattern, 'test/' + file] })

// Tests declare what they prove: a comment `# principle P04.2` (Python) or `// principle P04.2` (JS) on the line
// directly above the test names the register clause it observes. A bare `P04` is general evidence: it runs in
// the check but covers no clause. A passing check shows that evidence still holds. The source is read on every
// call, as the register is.
export function evidence() {
  const table = classes(), found = []
  for (const f of readdirSync(root + 'tests').filter(f => f.endsWith('.py')).sort()) {
    if (/^test_\w+\.py$/.test(f)) for (const t of tagged(root + 'tests/' + f, f.slice(0, -3) + '.', table)) found.push({ kind: 'tests', ...t })
    else if (/^\s*# principle\b/m.test(readFileSync(root + 'tests/' + f, 'utf8'))) throw new Error('tests/' + f + ': tag the test where a test_*.py file runs it')
  }
  for (const t of tagged(app + 'test/relay.py')) found.push({ kind: 'relay', ...t })
  for (const f of readdirSync(app + 'test').filter(f => f.endsWith('.test.mjs')).sort())
    for (const t of tagged(app + 'test/' + f)) found.push({ kind: 'js', ...t })
  return found
}

const label = test => typeof test === 'string' ? test : test.file + ' · ' + test.name
const principle = id => id.slice(0, 3)

export function checks(found = evidence()) {
  const by = {}
  for (const { kind, test, ids } of found) for (const id of new Set(ids.map(principle)))
    (by[id] ??= { tests: new Map(), relay: new Map(), js: new Map() })[kind].set(label(test), test)
  return Object.fromEntries(Object.entries(by).map(([id, f]) => [id, [
    ...f.tests.size ? [py(...f.tests.values())] : [], ...f.relay.size ? [relay(...f.relay.values())] : [],
    // Anchored and escaped, so each filter selects exactly the tagged test.
    ...[...f.js.values()].map(({ file, name }) => js(file, '^' + name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '$')),
  ]]))
}

// Every Python class under tests/ with its bases and the tests it defines. An override counts as the same test
// only if it calls super().
export function classes(dir = root + 'tests') {
  const all = []
  for (const file of readdirSync(dir).filter(f => f.endsWith('.py')).sort()) {
    let cls, test
    for (const line of readFileSync(dir + '/' + file, 'utf8').split('\n')) {
      const head = /^class (\w+)(?:\((.*)\))?:/.exec(line), def = /^    def (\w+)\(/.exec(line)
      if (line.startsWith('class ') && !head) throw new Error(file + ': keep a class header on one line')
      if (head) {
        all.push(cls = { file, name: head[1], bases: (head[2] ?? '').split(/,\s*/), tests: {} })
        test = undefined
      } else if (cls && def) {
        test = def[1].startsWith('test_') ? def[1] : undefined
        if (test) cls.tests[test] = false
      } else if (test && new RegExp('super\\([^)]*\\)\\.' + test + '\\(').test(line)) cls.tests[test] = true
    }
  }
  return all
}

const AXES = [['signed', /^Signed/], ['sqlite', /SQLite/], ['rust', /^Rust/], ['docker', /^Docker/]]
export const ORDER = ['memory', 'sqlite', 'signed', 'rust', 'docker']
const sorted = list => [...new Set(list)].sort((a, b) => ORDER.indexOf(a) - ORDER.indexOf(b))

// The store, engine or launcher of each suite that runs `test` as class `name` in `file` defines it.
// Any other runner under tests/ uses the default in-memory host.
export function axes(table, file, name, test) {
  const find = (base, from) => table.find(c => c.name === base && c.file === from) ?? table.find(c => c.name === base)
  const order = c => c ? [c, ...c.bases.flatMap(b => order(find(b, c.file)))] : []
  const owner = find(name, file)
  const runs = runner => {
    const mro = order(runner)
    // A depth-first walk matches Python's method order only without diamonds.
    if (new Set(mro).size < mro.length) throw new Error(runner.file + ': ' + runner.name + ' inherits a class twice')
    for (const c of mro) if (Object.hasOwn(c.tests, test)) { if (c === owner) return true; if (!c.tests[test]) return false }
    return false
  }
  return sorted(table.filter(c => c.name.endsWith('Tests') && runs(c)).map(c => AXES.find(([, re]) => re.test(c.name))?.[0] ?? 'memory'))
}

// A tag that cannot be attached to a test throws, so no principle silently loses its evidence.
// In Python, a tag in a shared case (a class not named *Tests) runs in the check through the *Tests class in the
// same file that inherits it. Its axes still count every suite that runs it.
export function tagged(path, module = '', table) {
  const python = path.endsWith('.py'), tags = [], bases = {}
  let cls, pending, where
  readFileSync(path, 'utf8').split('\n').forEach((line, n) => {
    where = path.replace(root, '') + ':' + (n + 1)
    if (python && line.startsWith('class ')) {
      const head = /^class (\w+)(?:\((.*)\))?:/.exec(line)
      if (!head) throw new Error(where + ': keep a class header on one line')
      ;[cls, bases[head[1]]] = [head[1], (head[2] ?? '').split(/,\s*/)]
    }
    const tag = /^\s*(?:#|\/\/)\s*principle\b(.*)/.exec(line)
    if (tag) {
      if (pending) throw new Error(where + ': put every id on one principle tag')
      pending = tag[1].trim().split(/[\s,]+/).filter(Boolean)
      if (!pending.length) throw new Error(where + ': a principle tag names no principle')
      if (!pending.every(id => /^P\d\d(\.\d+)?$/.test(id))) throw new Error(where + ': a principle tag names P04 or P04.2')
    } else if (pending && !(python && /^\s+@/.test(line))) {
      const test = python ? /^\s+def (test_\w+)\(/.exec(line) : /^test\('([^']+)'/.exec(line)
      if (!test) throw new Error(where + ': a principle tag must sit directly above a test')
      tags.push({ cls, name: test[1], ids: pending })
      pending = null
    }
  })
  if (pending) throw new Error(where + ': a principle tag must sit directly above a test')
  if (!python) return tags.map(({ name, ids }) => ({ test: { file: path.split('/').pop(), name }, ids, axes: [] }))
  return tags.flatMap(({ cls, name, ids }) => {
    const runs = cls.endsWith('Tests') ? [cls] : Object.keys(bases).filter(c => c.endsWith('Tests') && bases[c].includes(cls))
    const reach = table ? axes(table, path.split('/').pop(), cls, name) : []
    // With no runner in the file the id names the shared case itself, so the check fails rather than vanish.
    return (runs.length ? runs : [cls]).map(c => ({ test: module + c + '.' + name, ids, axes: reach }))
  })
}

const plain = text => text.trim().replace(/\n/g, ' ').replace(/\[([^\]]+)\]\([^)]*\)/g, '$1').replace(/\*\*|^> /g, '').trim()

export const status = clauses => !clauses.some(c => c.tests.length) ? 'Proposed'
  : clauses.every(c => c.tests.length) ? 'Implemented' : 'Partial'

// The register document is the only source for id, title, status and clauses. Each clause is one list item:
// - <a id="p39-2"></a>**P39.2** text
export function register(found = evidence(), text = readFileSync(root + 'docs/architecture-principles.md', 'utf8')) {
  const list = []
  let group, current
  for (const line of text.split('\n')) {
    const head = /^### (P\d\d) · (.+) — (Implemented|Partial|Proposed)$/.exec(line)
    const clause = /^- <a id="p(\d\d)-(\d+)"><\/a>\*\*P(\d\d)\.(\d+)\*\* (.+)$/.exec(line)
    if (head) list.push(current = { id: head[1], title: head[2], status: head[3], group, lines: [], clauses: [] })
    else if (line.startsWith('## ')) [group, current] = [line.slice(3)]
    else if (clause || /<a id="p\d\d-|\*\*P\d\d\.\d/.test(line)) {
      // Numbers only increase, so a retired clause leaves a gap and its tags fail instead of moving.
      const last = current?.clauses.at(-1)?.n ?? 0
      if (!clause || clause[1] !== clause[3] || clause[2] !== clause[4] || 'P' + clause[3] !== current?.id || +clause[4] <= last)
        throw new Error('register clause out of place after ' + (current?.id ?? 'no heading') + '.' + last + ': ' + line.slice(0, 60))
      current.clauses.push({ id: current.id + '.' + +clause[4], n: +clause[4], text: plain(clause[5]) })
    } else if (current && !/^(<a id|#)/.test(line)) current.lines.push(line)
  }
  const known = new Set(list.flatMap(p => [p.id, ...p.clauses.map(c => c.id)]))
  for (const t of found) for (const id of t.ids) if (!known.has(id)) throw new Error(label(t.test) + ': ' + id + ' is not in the register')
  return list.map(({ lines, clauses, ...p }) => {
    const paragraphs = lines.join('\n').split(/\n\s*\n/).map(plain).filter(Boolean)
    const labelled = name => paragraphs.find(text => text.startsWith(name))?.slice(name.length).trim() ?? ''
    const mine = found.filter(t => t.ids.some(id => principle(id) === p.id))
    const covered = clauses.map(c => {
      const tests = found.filter(t => t.ids.includes(c.id))
      return { id: c.id, text: c.text, tests: [...new Set(tests.map(t => label(t.test)))], axes: sorted(tests.flatMap(t => t.axes)) }
    })
    return {
      ...p, runnable: mine.length > 0, computed: status(covered), clauses: covered, axes: sorted(covered.flatMap(c => c.axes)),
      // Some entries open with their evidence and have no separate statement.
      claim: /^(Local evidence|Still to prove|Test)\./.test(paragraphs[0]) ? '' : paragraphs[0],
      unproven: labelled('Still to prove.'),
      setup: labelled('Test.'),
    }
  })
}

export class CheckRequired extends Error {}

function run({ label, cwd, env, argv }) {
  // A nested test runner must report as a parent, not as a child of the calling suite.
  const { NODE_TEST_CONTEXT, ...inherited } = process.env
  return new Promise(resolve => {
    execFile(argv[0], argv.slice(1), { cwd, env: { ...inherited, ...env }, timeout: 120_000 }, (error, stdout, stderr) => {
      // An inherited FORCE_COLOR wraps the counts in colour codes, which would read as zero tests.
      const output = (stdout + stderr).replace(/\x1b\[[\d;]*m/g, '')
      const ran = Number(/^(?:Ran|ℹ tests) (\d+)/m.exec(output)?.[1] ?? 0)
      // A filter that matches nothing and a skipped test both exit cleanly. Neither is a pass.
      const skipped = /skipped=\d|^ℹ skipped [1-9]/m.test(output)
      resolve({ label, ok: !error && ran > 0 && !skipped, ran, tail: output.slice(-1500) })
    })
  })
}

export async function check(id, table = checks()) {
  // PRINCIPLE CHECK REQUIRED: implement the principle, then tag its tests with its id.
  if (!Object.hasOwn(table, id)) throw new CheckRequired(id)
  const started = Date.now()
  const commands = []
  for (const command of table[id]) commands.push(await run(command))
  return {
    ok: commands.every(c => c.ok), ran: commands.reduce((sum, c) => sum + c.ran, 0),
    seconds: (Date.now() - started) / 1000, commands,
  }
}
