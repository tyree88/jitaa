import {useEffect,useRef,useState} from 'react'
import {useLocalModel} from '../agents/local-model'
import scope from '../../server/research-scope.json'
import {Button} from '../../ui/button'

const names = { a:'Code', b:'Docs' }

const ids = ['a','b']

const labels = {
  approved:'Task approved', launching:'Creating pod', started:'Pod running', bound:'Pod UID checked',
  catalog:'Scope discovered', granted:'Read access granted', loading:'Loading local model',
  inference:'Model request', keywords:'Search terms ready', opening:'File requested', lookup:'File read',
  released:'Excerpt released', reviewed:'Evidence reviewed', published:'Answer published',
  revoking:'Revocation requested', revoked:'Access revoked', skippedGrant:'Grant cancelled', expired:'Access expired',
  denied:'Request denied', blockedRelease:'Delivery withheld', failure:'Task failed', exitFailed:'Pod cleanup unconfirmed',
  closed:'Access closed', notStarted:'Pod not started', inconclusive:'Model unavailable', exited:'Worker retired', checkpoint:'Run closed',
}

const clock = at => new Date(at).toISOString().slice(11,23)

const duration = (start, end) => ((end-start)/1000).toFixed(2)+'s'

function activity(e) {
  const t = e?.trace
  if (e?.kind === 'released' && !t.data.length) return 'No matches'
  if (e?.kind === 'inference') return { 'llm.keywords':'Planning search', 'llm.review':'Checking evidence', 'llm.answer':'Selecting evidence' }[t.tool]
  return e ? labels[e.kind] || e.kind : 'Not started'
}

function Timing({events,latest}) {
  const active = latest.phase === 'automatic'
  const [clock,setClock] = useState(Date.now)
  useEffect(() => {
    if (!active) return
    const refresh = setInterval(() => setClock(Date.now()), 100)
    return () => clearInterval(refresh)
  }, [active])
  const start = events[0].at
  const now = active ? Math.max(clock, latest.at) : latest.at
  const ranges = ids.map(id => {
    const grant = events.find(e => e.alias === id && e.kind === 'granted')
    const end = grant && events.find(e => e.seq > grant.seq && e.workers[id].permission !== 'Active')
    return {id,from:grant?.at, to:end?.at ?? now}
  })
  const count = ids.filter(id => latest.workers[id].permission === 'Active').length
  const overlap = Math.max(0, Math.min(...ranges.map(r => r.to)) - Math.max(...ranges.map(r => r.from ?? now)))
  const status = !active ? 'Run closed' : count ? count+' active '+(count===1?'grant':'grants')
    : ids.some(id => latest.workers[id].permission === 'None') ? 'Starting agents' : 'Closing run'
  const percent = ms => (100 * ms / Math.max(now-start,1))+'%'
  return <section className="rsTiming" aria-label="Grant timeline">
    <span role="status">{status} · {duration(start,now)}</span>
    <span className="rsBars" aria-hidden="true">{ranges.map(({id,from,to}) =>
      <span key={id} data-agent={id}>{from && <i style={{left:percent(from-start),width:percent(to-from)}}/>}</span>)}</span>
    <span>{duration(0,overlap)} grant overlap</span>
  </section>
}

function Access({id, session}) {
  const w = session.latest?.workers[id]
  if (!w) return null
  const done = !['None','Active'].includes(w.permission)
  const pending = session.events.some(e => e.kind === 'revoking' && e.alias === id)
  if (done || pending || w.execution === 'Exited') return <span className="rsState" data-state={w.permission}>{done ? w.permission : pending ? 'Revoking…' : 'Closed'}</span>
  return <button className="rsRevoke" aria-label={'Revoke '+names[id]} onClick={() => session.interrupt(id)}>Revoke</button>
}

function Detail({item, session, close}) {
  const ref = useRef()
  useEffect(() => { ref.current.showModal() }, [])
  const event = item.event
  const data = event?.trace
  const related = event?.request && session.events.filter(e => e.alias === event.alias && e.request === event.request)
  const release = related && related.find(e => e.kind === 'released')
  const lookup = related && related.find(e => e.kind === 'lookup')
  const access = related && related.find(e => e.kind === 'opening')
  return <dialog className="opDrawer rsDetail" ref={ref} onClose={close} aria-label="Access details">
    <button className="close" onClick={() => ref.current.close()}>Close ×</button>
    <h2>{event ? data?.tool || activity(event) : names[item.id]+' scope'}</h2>
    {session.latest?.phase === 'automatic' && <div className="rsMini">{ids.map(id =>
      <div key={id} data-agent={id}>{names[id]}<Access id={id} session={session}/></div>)}</div>}
    {!event ? <>
      <p>Read-only access to these working tree files. Each request checks the grant again. Only selected lines go to the pod.</p>
      {scope[item.id].map(path => <code key={path}>{path}</code>)}
    </> : <>
      <p>{names[event.alias] || 'Host'} · {clock(event.at)} UTC · {activity(event)}</p>
      {data?.path && <code>{data.path}</code>}
      {access && <><h3>Arguments</h3><pre>{JSON.stringify(access.trace.args,null,2)}</pre></>}
      {lookup && <><h3>Provider read</h3><p>{lookup.trace.size.toLocaleString()} bytes · SHA-256</p><code>{lookup.trace.digest}</code></>}
      {related && <><h3>Released to agent</h3>
        <pre>{!release ? 'No confirmed release' : release.trace.data.length ? release.trace.data.map(row => row.line+'  '+row.text).join('\n') : '[] · No matches'}</pre>
        <h3>Request history</h3>
        {related.map(e=><div key={e.seq} className="opRelated"><time>{clock(e.at)}</time>{activity(e)}</div>)}</>}
      {data?.instruction && <><h3>Local model instruction</h3><pre>{data.instruction}</pre><h3>Model input</h3><pre>{data.prompt}</pre></>}
      <details open={!related && !data?.instruction}><summary>Event JSON</summary><pre>{JSON.stringify(event,null,2)}</pre></details>
    </>}
  </dialog>
}

function Agent({id,session,inspect}) {
  const rows = session.events.filter(e => e.alias === id)
  const w = session.latest?.workers[id]
  const last = rows.at(-1)
  const answer = rows.find(e => e.kind === 'published')
  const issue = rows.find(e => ['inconclusive','failure','exitFailed'].includes(e.kind))
  const files = new Set(rows.filter(e => e.kind === 'lookup').map(e => e.trace.path))
  const contexts = rows.filter(e => e.kind === 'released' && e.trace.tool === 'repo.context')
  const model = rows.filter(e => e.kind === 'inference')
  const status = issue ? activity(issue) : answer ? 'Answer published' : ['Revoked','Not granted'].includes(w?.permission) ? 'Access stopped' : activity(last)
  const stages = ['started','catalog','lookup','reviewed','published']
  const busy = w && !answer && !issue && ['Active','None'].includes(w.permission) && w.execution !== 'Exited'
  return <section className="rsAgent" data-agent={id} aria-label={names[id]+' agent'}>
    <div className="rsHead"><span className="agent">{id.toUpperCase()}</span>
      <div><h2>{names[id]} agent</h2><code>{w?.pod || (w ? w.execution : 'Not started')}</code></div>
      <button className="rsScope" onClick={()=>inspect({id})}>{scope[id].length} files ↗</button>
    </div>
    <div className="rsStages">{stages.map((stage,i) => <span key={stage} data-hit={rows.some(e => e.kind === stage)}>{['Pod','Discover','Read','Review','Publish'][i]}</span>)}</div>
    <div className="rsWork">
      <strong data-live={!!busy}>{status}</strong>
      {!w && <p>{id === 'a' ? 'Trace the implementation and its regression tests.' : 'Check the documented behavior and its limits.'}</p>}
      {w && <p>{files.size} files read · {w.releases} releases · {model.length} model calls</p>}
      {issue && <p>{issue.reason || 'Check the access log.'}</p>}
      {answer && <div className="rsAnswer">{answer.trace.answer.split('\n\n').map((part, i) => {
        const ref = answer.trace.sources[i]
        const event = contexts.find(e => e.trace.path === ref?.path)
        return event ? <button key={i} className="rsEvidence" onClick={()=>inspect({event})}>
          <span>{ref.path} · L{ref.line} ↗</span>{part}
        </button> : <p key={i}>{part}</p>
      })}</div>}
      {busy && <code>{last?.trace?.path || last?.trace?.tool || w.pod || w.execution}</code>}
      {w && !answer && !busy && !issue && <p>No answer published. Earlier releases remain in the access log.</p>}
    </div>
    {contexts.length>0 && <div className="rsRefs">{contexts.map(e => <Button title={e.trace.path} key={e.seq} onClick={()=>inspect({event:e})}>
      {e.trace.path.split('/').at(-1)} · L{e.trace.data[0]?.line}–{e.trace.data.at(-1)?.line}</Button>)}</div>}
  </section>
}

function Journal({events,inspect}) {
  const [filter,setFilter] = useState('')
  const [query,setQuery] = useState('')
  const rows = events.filter(e => (!filter || e.alias === filter) && [e.kind,activity(e),e.request,e.trace?.tool,e.trace?.path,e.trace?.pod].join(' ').toLowerCase().includes(query.toLowerCase().trim()))
  return <section className="opJournal"><div className="opRow">
    <h2>Access log <code>{rows.length}</code></h2>
    <div className="opFilters"><input type="search" placeholder="Tool, file or event" aria-label="Search access log" value={query} onChange={e=>setQuery(e.target.value)}/>
      <select aria-label="Filter agent" value={filter} onChange={e=>setFilter(e.target.value)}><option value="">All agents</option><option value="a">Code</option><option value="b">Docs</option></select></div>
    </div>
    <div className="opTable">
      <div className="rsEvent opLabels"><span>Time UTC</span><span>Agent</span><span>Decision</span><span>Tool</span><span>Resource</span></div>
      {!rows.length && <p className="opEmpty">{events.length?'No matching activity.':'No reads yet. Select an event during a run to inspect its details.'}</p>}
      {rows.toReversed().map(e => <button className="rsEvent" key={e.seq} data-agent={e.alias} onClick={()=>inspect({event:e})}>
        <time>{clock(e.at)}</time><span>{names[e.alias] || 'Host'}</span><span>{activity(e)}</span>
        <code>{e.trace?.tool || ({catalog:'discover',granted:'approve',revoked:'cancel',published:'publish',launching:'pods.create',bound:'pods.get',started:'pods.ready',exited:'pods.delete'}[e.kind] || '—')}</code>
        <code dir="auto">{e.trace?.path || e.trace?.pod || e.trace?.model || e.workers[e.alias]?.pod || '—'}</code><span>›</span>
      </button>)}
    </div>
  </section>
}

export function Research({session,mast,download,task='',setTask}) {
  const {events,latest,act,busy,error,run} = session
  const [item,inspect] = useState()
  const [editing,setEditing] = useState(false)
  const active = latest?.phase === 'automatic'
  const compose = !latest || (editing && !active)
  const model=useLocalModel(session,compose,'research')
  const question = events[0]?.trace?.question
  const finished = latest?.phase === 'finished'
  const status = error ? 'Check connection' : active ? 'Live events' : finished ? 'Run closed' : run === undefined ? 'Connecting' : 'Host ready'
  const visible = compose ? {...session, latest:null,events:[]} : session
  function launch(e) {
    e.preventDefault()
    if (!task.trim() || busy || !model.id) return
    setEditing(false)
    act('research',{question:task.trim(),modelId:model.id})
  }
  return <div className="ops research dbShell">
    {mast}
    <div className="opBody">
      <div className="opBar"><Button onClick={()=>document.querySelector('.opJournal').scrollIntoView()}>Access log</Button>
        <span className="opStatus" data-live={active}>{status}</span>
        <Button disabled={!events.length} title="Includes this question, source excerpts and model inputs" onClick={()=>download(events)}>Export JSON</Button></div>
      <main>
        <div className="opRow opTitle"><h1>Investigate the project</h1><code>Current working tree</code></div>
        {error && <p role="alert">{error}<Button onClick={()=>location.reload()}>Reconnect</Button></p>}
        {compose ? <form className="rsComposer" onSubmit={launch}>
          <label htmlFor="mission">Research question</label>
          <textarea id="mission" placeholder="Ask about the code or documentation" value={task} maxLength={500} required onChange={e=>setTask(e.target.value)} rows={2}/>
          <div className="opRow">{model.picker}
            <div className="opButtons">{editing && <Button type="button" onClick={()=>setEditing(false)}>Back</Button>}
              <Button kind="primary" disabled={busy || !model.id || !task.trim()}>Approve &amp; run</Button></div></div>
          <p>Two Kubernetes pods · Read-only access to the listed files for up to 5 minutes</p>
        </form> : <div className="opRow rsQuestion"><h2>{question}</h2><code>{events[0]?.trace?.selection?.name}</code>
          {finished && <div className="opButtons"><Button kind="primary" onClick={()=>{setTask(question);setEditing(true)}}>New task</Button></div>}</div>}
        {latest && !compose && <section className="rsStrip" aria-label="Agent access">
          <Timing events={events} latest={latest}/>
          {ids.map(id => <div key={id} data-agent={id}><b>{names[id]}</b><Access session={session} id={id}/></div>)}
        </section>}
        <div className="rsPair">{ids.map(id => <Agent key={id} id={id} session={visible} inspect={inspect}/>)}</div>
        {latest && !compose && <p className="rsNote">Findings come from selected lines and test names. Open a source to check the surrounding code. Revocation stops future access and publication. Data already released cannot be recalled.</p>}
        <Journal key={run} events={visible.events} inspect={inspect}/>
      </main>
    </div>
    {item && <Detail item={item} session={session} close={()=>inspect()}/>}
  </div>
}
