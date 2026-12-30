'use client'

import { useEffect, useRef, useState } from 'react'
import Map, { Agent } from '../../map'
import { outcome, role, taskFor } from '../../../server/examples.mjs'
import { eventLabel, modelErrors, Setup, steps, useSetup } from '../../run-view'
import { useRun } from '../../use-run'

const explanations = {
  lead: ['Discovery', 'An inventory check proposes work. It runs inside the application and cannot approve its own request.'],
  tool: ['Protected tool', 'The tool checks the worker and assignment before reading. It checks again before releasing data.'],
  guide: ['How to explore', 'Start with the suggested action at each step. Select a node for details. In the timeline, expand an event to inspect its redacted data.'],
}

function Inspect({ id, event, close, example }) {
  const dialog = useRef()
  useEffect(() => { dialog.current.showModal() }, [])
  const w = event?.workers[id]
  const [title, description] = id === 'db'
    ? [example.source + ' · ' + example.target, 'Only the protected tool reads the sample data. The browser receives verified findings.']
    : explanations[id] || [role(example, id), example.task + ' This worker’s assignment covers only ' + example[id].resource + '.']
  return <dialog ref={dialog} onClose={close} aria-labelledby="title">
    <button className="close" onClick={() => dialog.current.close()} aria-label="Close details">Close</button>
    {example[id]?.resource && <Agent id={id}/>}
    <h2 id="title">{title}</h2><p>{description}</p>
    {w && <dl>{Object.entries({
      Execution: w.execution, Identity: w.identity, Permission: w.permission, Assignment: w.version,
      Scope: 'metadata.read / ' + example[id].resource, Deadline: w.deadline ? new Date(w.deadline).toLocaleTimeString() : 'Pending',
      'Reads · worker lifetime': w.reads, 'Releases · worker lifetime': w.releases, Finding: w.finding === undefined ? 'None delivered' : w.finding ? example[id].yes : example[id].no,
    }).map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>}
    {id === 'guide' && <dl><div><dt>Worker</dt><dd>The running agent process</dd></div><div><dt>Identity</dt><dd>Which worker called the tool</dd></div><div><dt>Assignment</dt><dd>What it may do and for how long</dd></div></dl>}
  </dialog>
}

function workerLabel(worker, task) {
  if (worker.finding !== undefined) return worker.finding ? task.yes : task.no
  if (worker.permission !== 'Active' || !worker.assessment) return worker.permission
  return worker.assessment === 'Verified' ? 'Answer verified' : worker.assessment
}

function Timeline({ events }) {
  return <section className="history">
    <h3>Event history</h3>
    <div className="log">
      {!events.length && <p>As you run the investigation, each decision and read will appear here.</p>}
      {events.toReversed().map(e => <details key={e.seq}>
        <summary><span className={'marker ' + e.kind}/><span>{e.alias && <b>{e.alias.toUpperCase()} · </b>}{eventLabel(e)}</span>
          <time>{new Date(e.at).toLocaleTimeString('en-GB')}</time></summary>
        <pre>{JSON.stringify(e, null, 2)}</pre>
      </details>)}
    </div>
  </section>
}

export default function Home() {
  const { events, latest, act, busy, pending, error } = useRun()
  const setup = useSetup(latest)
  const { provider, setProvider, choice, preset } = setup
  const [selected, choose] = useState('')
  const phase = latest?.phase || 'idle'
  const example = taskFor(latest?.example || choice, latest?.quantity ?? (preset === 'standard' ? 3 : 2))
  const [title, text, primary, secondary] = steps(example)[phase]
  const answer = outcome(latest)
  const upcoming = primary?.[0] === 'start'
  const live = upcoming ? provider.startsWith('Qwen') : latest?.mode === 'Qwen'
  const interruptedRead = phase === 'finished' && events.some(e =>
    e.kind === 'blockedRelease' && e.alias === 'a' && e.reason === 'cancelled')
  const issues = events.filter(e => e.kind === 'inconclusive' || e.kind === 'failure' && e.reason)
  const unresolved = phase === 'finished' && events.some(e => ['exitFailed', 'cleanupFailed'].includes(e.kind))
  const workers = Object.entries(latest?.workers || {})
  const log = events.filter(e => e.kind !== 'checkpoint')
  const counts = [
    ['Running', workers.filter(([, w]) => w.execution === 'Running').length],
    ['Reads', workers.reduce((sum, [, w]) => sum + w.reads, 0)],
    ['Findings', workers.filter(([, w]) => w.finding !== undefined).length],
  ]
  return <>
    <header><div className="bar">
      <span className="wordmark">JITAA</span> <span className="slash">/</span><span className="sub">Playground</span>
      <a className="opsLink" href="/playground/monitor">Operations</a>
      <a href="/principles">Principles →</a>
      <button className="help" onClick={() => choose('guide')}>How it works</button>
    </div></header>
    <main>
      <div className="heading">
        <h1>{example.title}</h1>
        {upcoming ? <div className="modes" role="group" aria-label="Next investigation">
          <button aria-pressed={!live} disabled={pending} onClick={() => setProvider('Synthetic')}>Guided</button>
          <button aria-pressed={live} disabled={pending} onClick={() => setProvider('Qwen')}>Live Qwen</button>
        </div> : <span className="badge">{live ? 'Live · Qwen' : 'Guided mode'}</span>}
      </div>
      <div className="workspace">
        <section className="graph">
          <div className="statbar"><h3>Agent map</h3>{counts.map(([k, v]) => <span key={k}>{k} <b>{v}</b></span>)}</div>
          <Map example={example} event={latest} choose={choose}/>
          <div className="foot">
            {latest ? <>{latest.mode} · {latest.provider} · Last observed state</> : 'Select a node to see what it does.'}
          </div>
        </section>
        <aside>
          <section className="guide">
            <div aria-live="polite"><h2>{unresolved ? 'Shutdown unconfirmed' : title}</h2><p>{unresolved ? 'The host could not confirm a clean shutdown. Review the event history.' : answer && phase === 'delivered' ? 'Stop the workers to retire their identities.' : text}</p>
              {interruptedRead && <p>Review incomplete. The lookup ran, but A received no data because you revoked access before release.</p>}
              {answer && <p className="outcome">{answer}</p>}</div>
            {issues.map(issue => <p role="status" key={issue.seq}>
              {issue.alias && <strong>{role(example, issue.alias)} · </strong>}{modelErrors[issue.reason]}
            </p>)}
            {workers.map(([id, w]) => <button className="worker" onClick={() => choose(id)} key={id}>
              <Agent id={id}/><strong>{role(example, id)}</strong>
              <span>{workerLabel(w, example[id])} · {w.reads} {w.reads === 1 ? 'read' : 'reads'}</span>
            </button>)}
            {error && <p role="alert">{error}</p>}
            {upcoming && <Setup setup={setup} pending={pending}/>}
            {phase === 'automatic' ? <a href="/playground/monitor">Manage live access →</a> :
            <div className="actions"><button className="primary" disabled={busy} onClick={() => act(primary[0], provider, choice, preset)}>
              {pending && !error ? 'Waiting for host…' : primary[1]} <span aria-hidden="true">→</span></button>
              {secondary && <button disabled={busy} onClick={() => act(secondary[0])}>{secondary[1]}</button>}
            </div>}
            {upcoming && !live && <p className="hint">Real workers follow a fixed script. No model or API key needed.</p>}
            {upcoming && <a className="race" style={{ display: 'inline-block' }} href="/recovery">Explore SQLite recovery →</a>}
            {upcoming && live && <p className="hint">Requires local Qwen and llama-server. {choice !== 'storage' ? 'Uses in-memory data. The host checks each answer against the evidence.' : 'Storage also requires PostgreSQL in Docker.'} You control approval.</p>}
            {phase === 'ready' && <button className="race" disabled={busy} onClick={() => act('race')}>Try revoking A during the lookup</button>}
          </section>
          <Timeline events={log}/>
        </aside>
      </div>
    </main>
    {selected && <Inspect example={example} event={latest} id={selected} close={() => choose('')}/>}
  </>
}
