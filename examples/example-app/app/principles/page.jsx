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
  const count = status => list.filter(p => p.status === status).length
  const runnable = list.filter(p => p.runnable)
  const done = runnable.filter(p => results[p.id]?.commands)
  const passed = done.filter(p => results[p.id].ok)
  const shown = list.filter(p => filter === 'All' || p.status === filter)
  const groups = [...new Set(shown.map(p => p.group))]
  return <main className="principles">
    <a href="/">← Playground</a>
    <div className="label">Ephemeral Agents · Principles</div>
    <h1>Run every principle.</h1>
    <p className="intro">Each row runs the real tests behind one principle on this machine. A passing check shows the local evidence still holds. It does not change the principle’s status. A proposed principle has no implementation. It says so.</p>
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
        return <div className="principle" key={p.id} data-status={p.status}>
          <details>
            <summary>
              <span className="id">{p.id}</span><span className="name">{p.title}</span>
              <span className="tag">{p.status}</span>
              <span className="result" data-ok={result ? Boolean(result.ok) : undefined}>{outcome(p, result, running === p.id)}</span>
            </summary>
            {p.claim && <p>{p.claim}</p>}
            {p.unproven && <><div className="label">Still to prove</div><p>{p.unproven}</p></>}
            {!p.runnable && <>
              <p className="required">Check required. This principle has no implementation yet. Build it, then list its tests under {p.id} in <code>runtime/principles.mjs</code>.</p>
              {p.proposed && <><div className="label">Test to build</div><p>{p.proposed}</p></>}
            </>}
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
