import { execFile } from 'node:child_process'
import { readdirSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const app = fileURLToPath(new URL('..', import.meta.url))
const root = fileURLToPath(new URL('../../..', import.meta.url))

const py = (...ids) => ({ label: ids.join(' '), cwd: root, env: { PYTHONPATH: 'tests' }, argv: ['python3', '-B', '-m', 'unittest', '-v', ...ids] })
const relay = (...ids) => ({ label: ids.join(' '), cwd: app, env: { PYTHONPATH: '../..:runtime' }, argv: ['python3', '-B', 'test/relay.py', '-v', ...ids] })
// Run the file directly. Under `node --test` a filter that matches nothing still reports the file as one passing test.
export const js = (file, pattern) => ({ label: file + ' · ' + pattern, cwd: app, argv: [process.execPath, '--test-name-pattern=' + pattern, 'test/' + file] })

// Tests declare what they prove: a comment `# principle P04` (Python) or `// principle P04` (JS) on the line
// directly above the test. A passing check shows that evidence still holds. It does not promote the
// principle's status. The source is read on every call, as the register is.
export function checks() {
  const found = {}
  const add = (kind, path, module) => {
    for (const { test, ids } of tagged(path, module)) for (const id of ids) (found[id] ??= { tests: [], relay: [], js: [] })[kind].push(test)
  }
  for (const f of readdirSync(root + 'tests').filter(f => /^test_\w+\.py$/.test(f)).sort()) add('tests', root + 'tests/' + f, f.slice(0, -3) + '.')
  add('relay', app + 'test/relay.py', '')
  for (const f of readdirSync(app + 'test').filter(f => f.endsWith('.test.mjs')).sort()) add('js', app + 'test/' + f)
  return Object.fromEntries(Object.entries(found).map(([id, f]) => [id, [
    ...f.tests.length ? [py(...f.tests)] : [], ...f.relay.length ? [relay(...f.relay)] : [],
    // Anchored and escaped, so each filter selects exactly the tagged test.
    ...f.js.map(({ file, name }) => js(file, '^' + name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '$')),
  ]]))
}

// A tag that cannot be attached to a test throws, so no principle silently loses its evidence.
// In Python, a tag in a shared case (a class not named *Tests) counts for the *Tests class in the same file that
// inherits it. A subclass in another file runs the case too, but counts only where it tags its own override.
export function tagged(path, module = '') {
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
      pending = tag[1].trim().split(/[\s,]+/).filter(Boolean)
      if (!pending.length) throw new Error(where + ': a principle tag names no principle')
    } else if (pending && !(python && /^\s+@/.test(line))) {
      const test = python ? /^\s+def (test_\w+)\(/.exec(line) : /^test\('([^']+)'/.exec(line)
      if (!test) throw new Error(where + ': a principle tag must sit directly above a test')
      tags.push({ cls, name: test[1], ids: pending })
      pending = null
    }
  })
  if (pending) throw new Error(where + ': a principle tag must sit directly above a test')
  if (!python) return tags.map(({ name, ids }) => ({ test: { file: path.split('/').pop(), name }, ids }))
  return tags.flatMap(({ cls, name, ids }) => {
    const runs = cls.endsWith('Tests') ? [cls] : Object.keys(bases).filter(c => c.endsWith('Tests') && bases[c].includes(cls))
    // With no runner in the file the id names the shared case itself, so the check fails rather than vanish.
    return (runs.length ? runs : [cls]).map(c => ({ test: module + c + '.' + name, ids }))
  })
}

const plain = text => text.trim().replace(/\n/g, ' ').replace(/\[([^\]]+)\]\([^)]*\)/g, '$1').replace(/\*\*|^> /g, '').trim()

// The register document is the only source for id, title, status and the proposed test.
export function register() {
  const list = []
  let group, current
  for (const line of readFileSync(root + 'docs/architecture-principles.md', 'utf8').split('\n')) {
    const head = /^### (P\d\d) · (.+) — (Implemented|Partial|Proposed)$/.exec(line)
    if (head) list.push(current = { id: head[1], title: head[2], status: head[3], group, lines: [] })
    else if (line.startsWith('## ')) [group, current] = [line.slice(3)]
    else if (current && !/^(<a id|#)/.test(line)) current.lines.push(line)
  }
  const table = checks()
  return list.map(({ lines, ...p }) => {
    const paragraphs = lines.join('\n').split(/\n\s*\n/).map(plain).filter(Boolean)
    const labelled = name => paragraphs.find(text => text.startsWith(name))?.slice(name.length).trim() ?? ''
    return {
      ...p, runnable: Object.hasOwn(table, p.id),
      // Some entries open with their evidence and have no separate statement.
      claim: /^(Local evidence|Still to prove)\./.test(paragraphs[0]) ? '' : paragraphs[0],
      unproven: labelled('Still to prove.'),
      // The proposed test can start mid-paragraph.
      proposed: paragraphs.map(text => /(?:^|(?<=[.?!] ))Test .*/.exec(text)?.[0]).filter(Boolean).join(' '),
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
