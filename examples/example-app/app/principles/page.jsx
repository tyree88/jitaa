'use client'

import { useEffect, useState } from 'react'
import './principles.css'

async function post(path, body) {
  const response = await fetch('/play/' + path, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
  if (!response.ok) throw Object.assign(new Error(), { status: response.status })
  return response.json()
}

const AXES = { memory: 'memory', sqlite: 'SQLite', signed: 'signed SQLite', rust: 'Rust binding', docker: 'Docker' }
const suites = axes => axes.map(a => AXES[a]).join(' · ')
const elsewhere = row => row.elsewhere.length ? ' · not run here: ' + suites(row.elsewhere) : ''

function depth(p) {
  const covered = p.clauses.filter(c => c.tests.length).length
  return covered + ' of ' + p.clauses.length + ' clauses' + (p.axes.length ? ' · ' + suites(p.axes) : '') + elsewhere(p)
}

function outcome(p, result, running) {
  if (running) return 'Running…'
  if (!p.runnable) return 'Check required'
  if (!result) return 'Not run'
  if (result.busy) return 'Busy · another check is running'
  if (result.error) return 'Host unreachable'
  const tests = result.ran + (result.ran === 1 ? ' test' : ' tests')
  return result.ok ? tests + ' passed · ' + result.seconds.toFixed(1) + ' s' : 'Failed · ' + tests + ' ran'
}

export default function Principles() {
  const [list, setList] = useState([])
  const [results, setResults] = useState({})
  const [running, setRunning] = useState('')
  const [filter, setFilter] = useState('All')
  const [error, setError] = useState(false)
  useEffect(() => {
    let current = true
    post('session', {}).then(() => post('principles', { action: 'list' }))
      .then(data => { if (current) setList(data.principles) })
      .catch(() => { if (current) setError(true) })
    return () => { current = false }
  }, [])
  async function run(ids) {
    for (const id of ids) {
      setRunning(id)
      const send = () => post('principles', { action: 'run', id })
      // A session lasts one hour. Renew it once, then report what the host said.
      const result = await send()
        .catch(error => error.status === 403 ? post('session', {}).then(send) : Promise.reject(error))
        .catch(error => error.status === 409 ? { busy: true } : { error: true })
      setResults(all => ({ ...all, [id]: result }))
    }
    setRunning('')
  }
  const count = status => list.filter(p => p.computed === status).length
  const runnable = list.filter(p => p.runnable)
  const done = runnable.filter(p => results[p.id]?.commands)
  const passed = done.filter(p => results[p.id].ok)
  const shown = list.filter(p => filter === 'All' || p.computed === filter)
  const groups = [...new Set(shown.map(p => p.group))]
  return <main className="principles">
    <a href="/playground">← Playground</a>
    <div className="label">Ephemeral Agents · Principles</div>
    <h1>Run every principle.</h1>
    <p className="intro">Each principle’s test is split into clauses. Its status counts the clauses that have a tagged test: implemented when all do, partial when some do, proposed when none do. Each row runs those tests on this machine in the suites it names. Suites marked “not run here” also run the test, but need the Rust binding or Docker, so Run leaves them out. A passing check shows the local evidence still holds.</p>
    {error && <p role="alert">Could not reach the local host. Reload to reconnect.</p>}
    <div className="summary">
      <span>{count('Implemented')} implemented</span><span>{count('Partial')} partial</span><span>{count('Proposed')} proposed</span>
      <span role="status">{done.length ? passed.length + ' of ' + done.length + ' checks passed' : runnable.length + ' checks ready'}</span>
    </div>
    <div className="controls">
      <div className="actions"><button className="primary" disabled={Boolean(running) || !runnable.length} onClick={() => run(runnable.map(p => p.id))}>
        {running ? 'Running ' + running + '…' : 'Run all ' + runnable.length + ' checks'} <span aria-hidden="true">→</span></button></div>
      <div className="modes" role="group" aria-label="Filter by status">
        {['All', 'Implemented', 'Partial', 'Proposed'].map(name =>
          <button key={name} aria-pressed={filter === name} onClick={() => setFilter(name)}>{name}</button>)}
      </div>
    </div>
    {groups.map(group => <section key={group}>
      <h2>{group}</h2>
      {shown.filter(p => p.group === group).map(p => {
        const result = results[p.id]
        return <div className="principle" key={p.id} data-status={p.computed}>
          <details>
            <summary>
              <span className="id">{p.id}</span>
              <span className="name">{p.title}<span className="depth">{depth(p)}</span></span>
              <span className="tag">{p.computed}</span>
              <span className="result" data-ok={result ? Boolean(result.ok) : undefined}>{outcome(p, result, running === p.id)}</span>
            </summary>
            {p.claim && <p>{p.claim}</p>}
            {p.unproven && <><div className="label">Still to prove</div><p>{p.unproven}</p></>}
            {!p.runnable && <p className="required">Check required. This principle has no implementation yet. Build it, then tag each test that proves a clause, such as <code># principle {p.id}.1</code>.</p>}
            <div className="label">Test clauses</div>
            {p.setup && <p>{p.setup}</p>}
            <ol className="clauses">{p.clauses.map(c => <li key={c.id} data-covered={c.tests.length > 0}>
              <span className="id">{c.id}</span><span>{c.text}</span>
              <span className="axes">{c.tests.length ? c.tests.length + (c.tests.length === 1 ? ' test' : ' tests') + (c.axes.length ? ' · ' + suites(c.axes) : '') + elsewhere(c) : 'No tagged test'}</span>
            </li>)}</ol>
            {result?.commands?.map(c => <div key={c.label}>
              <div className="label">{c.ok ? 'Passed' : 'Failed'}</div><pre>{c.label + '\n\n' + c.tail.trim()}</pre>
            </div>)}
          </details>
          {p.runnable && <button className="run" disabled={Boolean(running)} aria-label={'Run ' + p.id} onClick={() => run([p.id])}>Run</button>}
        </div>
      })}
    </section>)}
  </main>
}
