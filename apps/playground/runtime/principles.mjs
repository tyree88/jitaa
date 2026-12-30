import { execFile, execFileSync } from 'node:child_process'
import { readdirSync, readFileSync } from 'node:fs'
import { dirname } from 'node:path'
import { fileURLToPath } from 'node:url'

const app = fileURLToPath(new URL('..', import.meta.url))
const root = fileURLToPath(new URL('../../..', import.meta.url))

const py = (...ids) => ({ label: ids.join(' '), cwd: root, env: { PYTHONPATH: 'src:tests' }, argv: ['python3', '-B', '-m', 'unittest', '-v', ...ids] })
const relay = (...ids) => ({ label: ids.join(' '), cwd: app, env: { PYTHONPATH: '../../src:../..:runtime' }, argv: ['python3', '-B', 'test/relay.py', '-v', ...ids] })
// Run the file directly. Under `node --test` a filter that matches nothing still reports the file as one passing test.
export const js = (file, pattern) => ({ label: file + ' · ' + pattern, cwd: app, argv: [process.execPath, '--test-name-pattern=' + pattern, 'test/' + file] })

// Tests declare what they prove: a comment `# principle P04.2` (Python) or `// principle P04.2` (JS) on the line
// directly above the test names the register clause it observes. A bare `P04` is general evidence: it runs in
// the check but covers no clause. A passing check shows that evidence still holds. The source is read on every
// call, as the register is.
export function evidence() {
  const stray = strays()
  if (stray.length) throw new Error(stray.join(', ') + ': the scanner does not read principle tags here')
  const table = classes(), found = []
  for (const f of readdirSync(root + 'tests').filter(f => f.endsWith('.py')).sort()) {
    if (/^test_\w+\.py$/.test(f)) for (const t of tagged(root + 'tests/' + f, table)) found.push({ kind: 'tests', ...t })
    else if (/^\s*# principle\b/m.test(readFileSync(root + 'tests/' + f, 'utf8'))) throw new Error('tests/' + f + ': tag the test where a test_*.py file runs it')
  }
  for (const t of tagged(app + 'test/relay.py', classes(app + 'test'), c => c.file === 'relay.py' ? '' : undefined)) found.push({ kind: 'relay', ...t })
  for (const f of readdirSync(app + 'test').filter(f => f.endsWith('.test.mjs')).sort())
    for (const t of tagged(app + 'test/' + f)) found.push({ kind: 'js', ...t })
  return found
}

// Tags are read only from these files. A tag anywhere else would drop out of the register without an error.
const SCANNED = /^(tests\/[^/]+\.py|apps\/playground\/test\/(relay\.py|[^/]+\.test\.mjs))$/
export function strays(dir = root) {
  try {
    // Markdown is prose: a fenced example of a tag is not a tag.
    return execFileSync('git', ['grep', '-lE', '--untracked', '^[[:space:]]*(#|//)[[:space:]]*principle[[:space:]]+P[0-9]', '--', '.', ':!*.md'],
      { cwd: dir, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] }).split('\n').filter(f => f && !SCANNED.test(f))
  } catch (error) {
    if (error.status === 1) return [] // git grep exits 1 when nothing matches.
    // shortcut: outside a git checkout (or without git) there is no file list, so strays go unreported rather than
    // break the page; the repository's own runs always have one. Any other git failure stops the scan.
    if (error.code === 'ENOENT' || /not a git repository/.test(error.stderr)) return []
    throw new Error('git grep failed in ' + dir + ': ' + (error.stderr || error.message).trim())
  }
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
      const head = /^class (\w+)(?:\((.*)\))?:/.exec(line), def = /^    (?:async )?def (\w+)\(/.exec(line)
      if (line.startsWith('class ') && !head) throw new Error(file + ': keep a class header on one line')
      if (head) {
        all.push(cls = { file, name: head[1], bases: (head[2] ?? '').split(/,\s*/), tests: {} })
        test = undefined
      } else if (cls && def) {
        test = def[1].startsWith('test_') ? def[1] : undefined
        // Python keeps only the last definition, so a tag above an earlier one would credit the wrong body.
        if (test && Object.hasOwn(cls.tests, test)) throw new Error(file + ': ' + cls.name + ' defines ' + test + ' twice')
        if (test) cls.tests[test] = false
      } else if (test && new RegExp('^\\s*super\\([^)]*\\)\\.' + test + '\\(').test(line)) {
        // shortcut: only a line that starts with the call counts, so a call in an inline comment or after a docstring's
        // opening quotes does not; one behind `if False:` or on a docstring's inner line still does. Parse with ast if
        // a test ever does that.
        cls.tests[test] = true
      }
    }
  }
  return all
}

const AXES = [['signed', /^Signed/], ['sqlite', /SQLite/], ['rust', /^Rust/], ['docker', /^Docker/]]
export const ORDER = ['memory', 'sqlite', 'signed', 'rust', 'docker']
const sorted = list => [...new Set(list)].sort((a, b) => ORDER.indexOf(a) - ORDER.indexOf(b))

// Every *Tests class that runs the body of `test` as class `name` in `file` defines it.
export function runners(table, file, name, test) {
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
  return table.filter(c => c.name.endsWith('Tests') && runs(c))
}

// The store, engine or launcher of a suite. Any other runner uses the default in-memory host.
const axis = c => AXES.find(([, re]) => re.test(c.name))?.[0] ?? 'memory'
export const axes = (table, file, name, test) => sorted(runners(table, file, name, test).map(axis))
const module = c => /^test_\w+\.py$/.test(c.file) ? c.file.slice(0, -3) + '.' : undefined

// A tag that cannot be attached to a test throws, so no principle silently loses its evidence.
// In Python, the check runs a tagged test in every *Tests class that runs its body and that `id` can name. Its axes
// are those suites; `elsewhere` names the suites that also run it but that the check leaves out.
export function tagged(path, table, id = module) {
  const python = path.endsWith('.py'), tags = []
  let cls, pending, where
  readFileSync(path, 'utf8').split('\n').forEach((line, n) => {
    where = path.replace(root, '') + ':' + (n + 1)
    if (python && line.startsWith('class ')) {
      const head = /^class (\w+)(?:\((.*)\))?:/.exec(line)
      if (!head) throw new Error(where + ': keep a class header on one line')
      cls = head[1]
    }
    const tag = /^\s*(?:#|\/\/)\s*principle\b(.*)/.exec(line)
    if (tag) {
      if (pending) throw new Error(where + ': put every id on one principle tag')
      pending = tag[1].trim().split(/[\s,]+/).filter(Boolean)
      if (!pending.length) throw new Error(where + ': a principle tag names no principle')
      if (!pending.every(id => /^P\d\d(\.\d+)?$/.test(id))) throw new Error(where + ': a principle tag names P04 or P04.2')
    } else if (pending && !(python && /^\s+@/.test(line))) {
      const test = python ? /^\s+(?:async )?def (test_\w+)\(/.exec(line) : /^test\('([^']+)'/.exec(line)
      if (!test) throw new Error(where + ': a principle tag must sit directly above a test')
      tags.push({ cls, name: test[1], ids: pending, where })
      pending = null
    }
  })
  if (pending) throw new Error(where + ': a principle tag must sit directly above a test')
  const file = path.split('/').pop()
  if (!python) return tags.map(({ name, ids }) => ({ test: { file, name }, ids, axes: [], elsewhere: [] }))
  table ??= classes(dirname(path))
  return tags.flatMap(({ cls, name, ids, where }) => {
    const all = runners(table, file, cls, name), here = all.filter(c => id(c) !== undefined)
    if (!here.length) throw new Error(where + ': no test class runs ' + cls + '.' + name)
    const reach = { axes: sorted(here.map(axis)), elsewhere: sorted(all.filter(c => !here.includes(c)).map(axis)) }
    return here.map(c => ({ test: id(c) + c.name + '.' + name, ids, ...reach }))
  })
}

const plain = text => text.trim().replace(/\n/g, ' ').replace(/\[([^\]]+)\]\([^)]*\)/g, '$1').replace(/\*\*|^> /g, '').trim()

export const status = clauses => !clauses.some(c => c.tests.length) ? 'Proposed'
  : clauses.every(c => c.tests.length) ? 'Implemented' : 'Partial'

// The register document is the only source for id, title, status and clauses. Each clause is one list item:
// - <a id="p39-2"></a>**P39.2** text
export function register(found = evidence(), text = readFileSync(root + 'docs/architecture-principles.md', 'utf8')) {
  const list = []
  let group, current, last = false, item = false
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
    } else if (current && !/^(#{1,6}(\s|$)|<a id="[^"]*"><\/a>\s*$)/.test(line)) {
      // Directly after a clause any text but a new list item continues it (lazily). After blank lines, text indented
      // to the item's own text, two spaces or a tab, still does.
      if (line.trim() && ((last && !/^([-*+]|\d{1,9}[.)])(\s|$)/.test(line)) || (item && /^( {2}| ?\t)/.test(line))))
        throw new Error('register clause wraps after ' + current.clauses.at(-1).id + ': keep it on one line')
      current.lines.push(line)
    }
    last = Boolean(clause)
    item = last || (item && !line.trim())
  }
  const known = new Set(list.flatMap(p => [p.id, ...p.clauses.map(c => c.id)]))
  for (const t of found) for (const id of t.ids) if (!known.has(id)) throw new Error(label(t.test) + ': ' + id + ' is not in the register')
  return list.map(({ lines, clauses, ...p }) => {
    const paragraphs = lines.join('\n').split(/\n\s*\n/).map(plain).filter(Boolean)
    const labelled = name => paragraphs.find(text => text.startsWith(name))?.slice(name.length).trim() ?? ''
    const mine = found.filter(t => t.ids.some(id => principle(id) === p.id))
    const covered = clauses.map(c => {
      const tests = found.filter(t => t.ids.includes(c.id))
      return { id: c.id, text: c.text, tests: [...new Set(tests.map(t => label(t.test)))], axes: sorted(tests.flatMap(t => t.axes)),
        elsewhere: sorted(tests.flatMap(t => t.elsewhere ?? [])) }
    })
    return {
      ...p, runnable: mine.length > 0, computed: status(covered), clauses: covered, axes: sorted(covered.flatMap(c => c.axes)),
      elsewhere: sorted(covered.flatMap(c => c.elsewhere)),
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
      // A filter that matches nothing, a skipped test, an expected failure and a todo test all exit cleanly. None is a pass.
      const excused = /skipped=\d|expected failures=\d|^ℹ (?:skipped|todo) [1-9]/m.test(output)
      resolve({ label, ok: !error && ran > 0 && !excused, ran, tail: output.slice(-1500) })
    })
  })
}

export async function check(id, table = checks(), onStart) {
  // PRINCIPLE CHECK REQUIRED: implement the principle, then tag its tests with its id.
  if (!Object.hasOwn(table, id)) throw new CheckRequired(id)
  const started = Date.now()
  const commands = []
  for (const command of table[id]) {
    onStart?.(commands.length, command.label)
    commands.push(await run(command))
  }
  return {
    ok: commands.every(c => c.ok), ran: commands.reduce((sum, c) => sum + c.ran, 0),
    seconds: (Date.now() - started) / 1000, commands,
  }
}

