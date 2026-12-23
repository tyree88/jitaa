'use client'

import { useEffect, useRef, useState } from 'react'
import { outcome, role, taskFor } from '../../../runtime/examples.mjs'
import { useRun } from '../../use-run'
import { eventLabel, modelErrors, Setup, steps, useSetup } from '../../run-view'
import '../../operations/operations.css'
import '../../operations/dashboard.css'

const icons = {
  'Access map':'M5 12h6m0 0 5-7m-5 7 5 7M1 10h4v4H1zM16 3h5v5h-5zM16 16h5v5h-5z',
  Requests:'M3 6h18v13H3zM3 12h5l2 3h4l2-3h5',
  Resources:'m12 3 10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5',
  Search:'M18 10a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0zm-2 6 6 6',
  menu:'M3 6h18M3 12h18M3 18h18', Investigations:'M3 18V7l6-4 6 4 6-4v14l-6 4-6-4-6 4zm6-15v14m6-10v14',
  Research:'M4 3h12l4 4v14H4zM8 10h8M8 14h8M8 18h5',
  Examples:'M8 3h8M10 3v6L3 20h18L14 9V3M7 14h10', 'Access log':'M3 5h18M3 12h18M3 19h18',
  Overview: 'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  Decisions: 'M2 12h5l3-8 4 16 3-8h5',
  Assignments: 'M12 2 3 6v6q1 7 9 10 8-3 9-10V6zM8 12l3 3 5-6',
  Workers: 'm12 2 9 5v10l-9 5-9-5V7zm-9 5 9 5 9-5m-9 5v10',
  Replay: 'M4 10a9 9 0 1 1 1 7M4 4v6h6m2-3v6l4 2',
  export: 'M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5',
  next: 'M9 5l7 7-7 7', back: 'M15 5l-7 7 7 7', close:'M5 5l14 14M5 19 19 5',
  open: 'M6 18 18 6M6 6h12v12', play:'M6 4v16l14-8Z',
}
function Icon({ name, size = 17 }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={icons[name]}/></svg>
}

const views = ['Overview','Decisions','Assignments','Workers','Replay']
const aliases = ['a','b']
const clock = ms => new Date(ms).toISOString().slice(11,23)
const keyFor = (id, worker) => worker?.version ? id + '-' + worker.version : '—'
const total = (workers, key) => workers.reduce((sum, w) => sum + w[key], 0)

function download(events) {
  const link = document.createElement('a')
  link.href = URL.createObjectURL(new Blob([JSON.stringify(events, null, 2)], { type:'application/json' }))
  link.download = 'run-' + events[0].run + '.json'
  link.click()
  setTimeout(() => URL.revokeObjectURL(link.href), 2000)
}

function agentName(example, id) {
  return { build:'Build', backup:'Backup', stock:'Inventory', pickup:'Pickup', alpha:'Region' }[example[id].resource]
}

function taskLabel(example, id, quantity) {
  return {
    build:'Verify the build passed', backup:'Check backup age ≤ 24h', stock:`Check stock for ${quantity ?? 3} units`,
    pickup:'Find a pickup slot today', alpha:'Verify alpha is in the east',
  }[example[id].resource]
}

function LiveControls({session, example, compact}) {
  const {events, latest, interrupt} = session
  const phase = events.findLast(e => ['approved','scheduled','checking','lookup','released','review','retiring','failure'].includes(e.kind))
  const name = phase.alias && agentName(example,phase.alias)
  const closing = phase.kind === 'retiring' || phase.kind === 'failure'
  const [title, detail] = {
    approved:['Starting both agents', 'The host is verifying each worker’s identity.'],
    scheduled:['Checks starting automatically', 'The host checks each permission before reading.'],
    checking:[name+' check in progress', 'The worker is requesting its assigned resource.'],
    lookup:[name+' data awaiting release', 'The provider finished reading. Revoke now to stop delivery to this worker.'],
    released:[name+' data released', 'The worker received data. You can still stop publication.'],
    review:['Publishing verified findings shortly', 'Revoking now stops publication. Already released data stays with the worker.'],
    retiring:['Retiring workers', 'The host is closing any remaining access and checking both exits.'],
    failure:['Run interrupted','Check the decision history for the last confirmed state.'],
  }[phase.kind]
  return <section className="opLive" aria-label="Live access controls">
    <div className="opCommands">
      <div className="opBrief">
        <div role="status"><h2>{compact ? 'Live access' : title}</h2>{!compact && <p>{detail}</p>}</div>
      </div>
      {!closing && <div className="opCuts">{aliases.map(id => {
        const worker = latest.workers[id]
        const ended = worker && !['Active','None'].includes(worker.permission)
        const revoking = events.some(e => e.kind === 'revoking' && e.alias === id)
        const action = ended ? worker.permission : revoking ? 'Revoking…' : 'Revoke'
        return <button key={id} data-agent={id} disabled={ended || revoking}
          aria-label={action+' '+id.toUpperCase()+' · '+agentName(example,id)} onClick={() => interrupt(id)}>
          <span className="opLetter">{id.toUpperCase()}</span><span>{agentName(example,id)}<b>{action}</b></span>
        </button>
      })}</div>}
    </div>
  </section>
}

function summary(events, example) {
  const current = events.at(-1)
  if (events.some(e => ['exitFailed','cleanupFailed'].includes(e.kind))) return 'Shutdown unconfirmed'
  if (events.some(e => e.kind === 'failure')) return 'Investigation interrupted'
  if (events.some(e => e.kind === 'declined')) return 'Approval declined'
  if (events.some(e => e.kind === 'unavailable')) return 'Access could not be verified'
  if (events.some(e => e.kind === 'expired')) return 'Permission expired'
  const results = aliases.filter(id => current.workers[id]?.finding !== undefined)
  if (results.length === 2) return 'Both agents published their findings'
  if (results.length === 1) return 'Only '+role(example,results[0])+' published a finding'
  return 'No findings published'
}


function Controls({ session, setup, example, onStart }) {
  const { latest, pending, busy, act, events } = session
  const phase = latest?.phase || 'idle'
  const [title, description, primary, secondary] = steps(example)[phase]
  const { choice, preset, provider, setProvider } = setup
  const upcoming = primary[0] === 'start'
  const model = provider.startsWith('Qwen')
  const problem = events.some(e => ['exitFailed','cleanupFailed'].includes(e.kind))
  const interrupted = events.filter(e => e.kind === 'blockedRelease' && e.reason === 'cancelled')
  const help = {
    proposal: 'Both agents run once, publish verified findings and exit automatically. You can revoke either grant during the run.',
    ready: 'Run both checks to pause before publication. For a mid-lookup test, the host revokes A after the read and before releasing data.',
    raced: 'The provider read once for A, but A received no data. B delivered its finding.',
    finished: problem ? 'Check the event log. The host could not confirm a clean shutdown.' : outcome(latest) || 'Review the decisions below or export this run before starting another.',
  }
  function command([action, label], main = false) {
    return <button className={main ? 'opPrimary' : ''} disabled={busy} onClick={() => {
      if (action === 'start') onStart()
      act(action, provider, choice, preset)
    }}>{main && <Icon name={action === 'start' ? 'play' : 'next'} size={15}/>}{label}</button>
  }
  return <section className="opControl">
    {upcoming && <div className="opSetup">
      <label className="source">Execution
        <select value={model ? 'Qwen' : 'Synthetic'} onChange={e => setProvider(e.target.value)} disabled={busy}>
          <option value="Synthetic">Guided workers</option><option value="Qwen">Local Qwen</option>
        </select>
      </label>
      <Setup setup={setup} pending={busy}/>
    </div>}
    <div className="opCommands">
      <div role="status">
        <h2>{pending ? 'Waiting for host…' : phase === 'finished' ? summary(events,example) : title}</h2>
        <p>{help[phase] || description}</p>
        {upcoming && (phase === 'idle' || model) && <p>{model
          ? choice === 'storage' ? 'Local Qwen uses llama-server and PostgreSQL in Docker.' : 'Local Qwen uses llama-server and synthetic data.'
          : 'Local workers run scripted checks on synthetic data.'}</p>}
        {phase !== 'raced' && interrupted.map(e => <p key={e.seq}>{role(example,e.alias)} received no data because access was revoked after the lookup.</p>)}
        {phase !== 'finished' && outcome(latest) && <strong>{outcome(latest)}</strong>}
        {events.filter(e => e.kind === 'inconclusive' || e.kind === 'failure' && e.reason).map(e => <p key={e.seq}>{e.alias && role(example,e.alias)+' · '}{modelErrors[e.reason] || 'No confirmed assessment.'}</p>)}
      </div>
      <div className="opButtons">
        {command(phase === 'proposal' ? ['approveRun','Approve & run'] : primary, true)}
        {secondary && command(secondary)}
        {phase === 'ready' && command(['race', 'Revoke A during lookup'])}
      </div>
    </div>
  </section>
}

// Each lane is one worker. The strands illustrate its path, not counts or network traffic.
function Path({ id, active, stopped, pending }) {
  return <svg className="opThread" data-state={stopped ? 'blocked' : active ? 'active' : 'waiting'}
    viewBox="0 0 600 100" preserveAspectRatio="none" aria-hidden="true">
    {Array.from({length:19}, (_,i) => {
      const y = (i-9)*2.3
      const bend = (id === 'a' ? 1 : -1)*(23 + y*2)
      return <path key={i} d={`M0 ${50+y} C120 ${50+bend} 185 ${50-bend} 300 50 S480 ${50+bend} 600 ${50-y}`}/>
    })}
    {active && pending && <path className="opSignal" d="M0 50H600"/>}
  </svg>
}

function finding(w, task) {
  if (w?.finding !== undefined) return w.finding ? task.yes : task.no
  return 'Not published'
}

// The browser clock estimates time remaining. Only the host can confirm expiry.
function Deadline({ deadline }) {
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [])
  const left = Math.ceil((deadline-now)/1000)
  return <small title={'Host deadline '+clock(deadline)+' UTC'}>{left > 0
    ? 'Grant '+Math.floor(left/60) + ':' + String(left%60).padStart(2,'0')
    : 'Check deadline'}</small>
}

function Flow({ events, example, inspect, pending, replay }) {
  const current = events.at(-1)
  const workers = Object.values(current?.workers || {})
  return <section className="opFlow" aria-label="Worker activity">
    <div className="opSummary"><h3>{replay ? 'Recorded activity' : 'Worker activity'}</h3>
      {current && <time title="Last observed host event">{clock(current.at)} UTC</time>}
      <span>Running <b>{workers.filter(w => w.execution === 'Running').length}</b></span>
      <span>Reads <b>{total(workers,'reads')}</b></span>
      <span>Releases <b>{total(workers,'releases')}</b></span>
    </div>
    <div className="opCanvas">
      {aliases.map(id => {
        const w = current?.workers[id]
        const activity = events.filter(e => e.alias === id && e.workers[id]?.version === w?.version)
        const decision = activity.findLast(e => ['allowed','denied','lookup','blockedRelease','released','published','withheld','unavailable','inconclusive','disconnected'].includes(e.kind))
        const stopped = ['Revoked','Expired','Unconfirmed','Not granted'].includes(w?.permission) || w?.execution === 'Unknown'
        const label = activity.at(-1)?.kind
        const inFlight = current?.phase === 'automatic' && !stopped
        const moving = inFlight && !replay && ['checking','allowed','lookup','released'].includes(label)
        const stage = inFlight && ({
          checking:'Requesting access', allowed:'Reading provider', lookup:'Awaiting release',
          released:'Assessing data', prepared:'Ready to publish', revoking:'Revocation pending',
          granted:'Queued', bound:'Identity verified', started:'Starting worker',
        })[label]
        const status = stage || (decision ? eventLabel(decision) : stopped ? w.permission :
          w?.permission === 'Active' ? 'Awaiting read' : 'No request')
        return <div className="opLane" key={id} data-agent={id} data-stopped={stopped} data-moving={moving}>
          <button className="opNode" disabled={!w} title="Inspect last reported worker state" onClick={() => inspect({id})}>
            <span className="agent">{id.toUpperCase()}</span>
            <span><strong data-id={id.toUpperCase()+" · "}>{agentName(example,id)} agent</strong>
              <span className="opTask">{taskLabel(example,id,current?.quantity ?? example.quantity)}</span>
              <small>{w?.execution || 'Not started'} · {w?.permission || 'No grant'}</small>
            </span>
            <span className="opPermission" data-blocked={stopped}>
              {!replay && w?.permission === 'Active' && w.deadline && <Deadline deadline={w.deadline}/>}
            </span>
          </button>
          <Path id={id} stopped={stopped} pending={pending || moving} active={w?.execution === 'Running' && w.permission === 'Active'}/>
          <button className="opResult" disabled={!decision} onClick={() => inspect({event:decision})}>
            <strong>{w?.finding !== undefined ? finding(w,example[id]) : status}</strong>
            <small>{w?.reads ?? 0} read{w?.reads === 1 ? '' : 's'} · {w?.releases ?? 0} release{w?.releases === 1 ? '' : 's'}</small>
          </button>
        </div>
      })}
      <div className="opGate"><Icon name="Assignments" size={22}/><code>metadata.read</code></div>
    </div>
  </section>
}

function Log({ events, example, inspect, compact }) {
  const [alias, setAlias] = useState('')
  const [query, setQuery] = useState('')
  const entries = events.filter(e => e.kind !== 'checkpoint' && (!alias || e.alias === alias) &&
    [eventLabel(e), e.alias ? role(example,e.alias) : 'Host', e.request, e.reason, e.kind, keyFor(e.alias,e.workers[e.alias])].join(' ').toLowerCase().includes(query.toLowerCase().trim()))
  return <section className="opJournal">
    <div className="opRow">
      <h2>{compact ? 'Recent decisions' : 'Decision history'} <code>{entries.length}</code></h2>
      <div className="opFilters">
        <input aria-label="Search events" type="search" placeholder="Search events" value={query} onChange={e => setQuery(e.target.value)}/>
        <select aria-label="Filter by worker" value={alias} onChange={e => setAlias(e.target.value)}>
          <option value="">All workers</option>
          {aliases.map(id => <option key={id} value={id}>{role(example,id)}</option>)}
        </select>
      </div>
    </div>
    <div className="opTable">
      <div className="opEntry opLabels"><span>Time (UTC)</span><span>Worker</span><span>Event</span><span>Assignment</span><span>Request ID</span></div>
      {!entries.length && <p className="opEmpty">{events.length ? 'No events match these filters.' : 'Start an investigation to see worker and tool events here.'}</p>}
      {entries.toReversed().map(e => <button className="opEntry" data-agent={e.alias} data-event={e.kind} key={e.seq} onClick={() => inspect({event:e})}>
        <time>{clock(e.at)}</time><span>{e.alias ? role(example,e.alias) : 'Host'}</span>
        <span><i className={'marker ' + e.kind}/>{eventLabel(e)}</span>
        <code>{keyFor(e.alias,e.workers[e.alias])}</code><code>{e.request?.slice(0,10) || '—'}</code><Icon name="next" size={14}/>
      </button>)}
    </div>
  </section>
}

function Details({ id, event, snapshot, events, example, close, live }) {
  const ref = useRef()
  useEffect(() => { ref.current.showModal() }, [])
  const current = event || snapshot || events.at(-1)
  const alias = id || event?.alias
  const w = current.workers[alias]
  const related = (snapshot ? events.slice(0,snapshot.seq) : events).filter(e => event?.request ? e.request === event.request :
    e.alias === alias && e.kind !== 'checkpoint' && (!w || e.workers[alias]?.version === w.version))
  return <dialog className="opDrawer" ref={ref} onClose={close} aria-labelledby="opDetail">
    <button className="close" onClick={() => ref.current.close()}>Close <Icon name="close"/></button>
    <h2 id="opDetail">{event ? event.kind === 'checkpoint' ? steps(example)[event.phase][0] : eventLabel(event) : role(example,id)}</h2>
    <p>{event ? 'Host snapshot at ' + clock(event.at) + ' UTC' : snapshot ? 'Assignment snapshot at '+clock(snapshot.at)+' UTC' : 'Last confirmed worker state'}</p>
    {live}
    {w && <dl>{Object.entries({
      Execution:w.execution, Identity:w.identity, Assignment:keyFor(alias,w), Permission:w.permission,
      Scope:'metadata.read / '+example[alias].resource, Deadline:w.deadline ? clock(w.deadline)+' UTC' : 'Pending',
      'Worker reads':w.reads, 'Worker releases':w.releases, Finding:finding(w,example[alias]),
    }).map(([label,value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>}
    {event?.reason && <p>Host reason · <code>{event.reason}</code></p>}
    <h3>{event?.request ? 'Matching request events' : 'Related events'}</h3>
    {related.map(e => <div className="opRelated" key={e.seq}><time>{clock(e.at)}</time>{eventLabel(e)}</div>)}
    <details><summary>Host event JSON</summary><pre>{JSON.stringify(current,null,2)}</pre></details>
  </dialog>
}

function Directory({ view, events, example, inspect }) {
  const latest = events.at(-1)
  const assignments = view === 'Assignments'
  const ids = assignments ? events.filter(e => e.kind === 'granted').toReversed() :
    Object.keys(latest?.workers || {}).map(alias => ({alias}))
  return <section className="opJournal">
    <h2>{view}</h2>
    {!ids.length && <p>No {view.toLowerCase()} yet. Approve the review to begin.</p>}
    {ids.map(({alias,workers}) => {
      const version = workers?.[alias].version
      const snapshot = assignments ? events.findLast(e => e.workers[alias]?.version === version) : latest
      const w = snapshot.workers[alias]
      return <button key={keyFor(alias,w)+alias} data-agent={alias} className="opRecord" onClick={() => inspect(assignments ? {snapshot,id:alias} : {id:alias})}>
        <span className="agent">{alias.toUpperCase()}</span><strong>{role(example,alias)}</strong>
        <code>{assignments ? keyFor(alias,w) : w.execution}</code><span>{assignments ? w.permission : w.identity}</span>
        <code>{example[alias].resource}</code><Icon name="next"/>
      </button>
    })}
  </section>
}

function Replay({ events, example, inspect }) {
  const [index, setIndex] = useState(0)
  const history = events
  const event = history[index]
  if (!event) return <p>Start an investigation to replay its events.</p>
  return <>
    <div className="opRow opScrub">
      <button aria-label="Previous event" disabled={!index} onClick={() => setIndex(index-1)}><Icon name="back"/></button>
      <input aria-label="Replay event" type="range" min={0} max={history.length-1} value={index} onChange={e => setIndex(Number(e.target.value))}/>
      <button aria-label="Next event" disabled={index === history.length-1} onClick={() => setIndex(index+1)}><Icon name="next"/></button>
    </div>
    <button className="opMoment" onClick={() => inspect({event,snapshot:event})}><code>{index+1} / {history.length}</code>
      {event.alias && role(example,event.alias)+' · '}{event.kind === 'checkpoint' ? steps(example)[event.phase][0] : eventLabel(event)} <time>{clock(event.at)}</time></button>
    <Flow replay events={history.slice(0,index+1)} example={example} inspect={item => inspect({...item, snapshot:event})}/>
    <p>Read-only replay of the current run. {events.at(-1).phase !== 'finished' && 'The live host and assignment deadlines keep advancing.'}</p>
  </>
}

export default function Lab() {
  const session = useRun()
  const [menu,toggle] = useState(false)
  const {run,latest,events,error} = session
  const setup = useSetup(latest, 'release')
  const quantity = latest?.quantity ?? (setup.preset === 'standard' ? 3 : 2)
  const example = { ...taskFor(latest?.example || setup.choice, quantity), quantity }
  const [view,setView] = useState('Overview')
  const [details,inspect] = useState()
  const finished = latest?.phase === 'finished'
  const automatic = latest?.phase === 'automatic'
  const mast = <aside className="dbSide" data-open={menu}>
    <div className="dbBrand"><a href="/playground">Playground</a>
      <button className="dbMenu" aria-label="Navigation" aria-expanded={menu} onClick={()=>toggle(!menu)}><Icon name="menu"/></button>
    </div>
    <div className="dbNav"><nav aria-label="Lab">
      {views.map(name=><button key={name} aria-current={view===name?'page':undefined}
        onClick={()=>{toggle(false);setView(name)}}><Icon name={name}/>{name}</button>)}
    </nav></div>
  </aside>
  const status = error ? 'Check connection' : view === 'Replay' ? 'Read-only replay' : finished ? 'Run ended' : latest ? 'Live events' : run === null ? 'Host ready' : 'Connecting'
  return <div className="ops dbShell">
    {mast}
    <div className="opBody">
      <div className="opBar"><span>Examples · Test data</span><Icon name="next" size={14}/><b>{view}</b>
        <span className="opStatus" data-live={status === 'Live events'}>{status}</span>
        <button disabled={!events.length} onClick={() => download(events)}><Icon name="export"/>Export</button>
      </div>
      <main>
        <div className="opRow opTitle"><h1>{example.title}</h1>
          <code>{latest ? latest.mode+' / '+latest.provider+' / '+latest.run.slice(0,8) : 'Local workspace'}</code>
        </div>
        {error && <p role="alert">{error} <button onClick={() => location.reload()}>Reload</button></p>}
        {automatic && <LiveControls session={session} example={example} compact={view === 'Replay'}/>}
        {!automatic && view !== 'Replay' && <Controls session={session} setup={setup} example={example} onStart={() => setView('Overview')}/>}
        {view === 'Overview' && <Flow pending={session.pending} events={events} example={example} inspect={inspect}/>}
        {['Overview','Decisions'].includes(view) && <Log key={run} events={events} example={example} inspect={inspect} compact={view === 'Overview'}/>}
        {['Workers','Assignments'].includes(view) && <Directory view={view} events={events} example={example} inspect={inspect}/>}
        {view === 'Replay' && <Replay key={run} events={events} example={example} inspect={inspect}/>}
      </main>
    </div>
    {details && <Details {...details} live={automatic && <LiveControls session={session} example={example} compact/>} events={events} example={example} close={() => inspect()}/>}
  </div>
}
