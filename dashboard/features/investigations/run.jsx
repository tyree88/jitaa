import {useEffect,useState} from 'react'
import {AccessMap} from './access-map'
import {Activity,History,clock,describe,labels} from './activity'
import {Agents,ScopeRequest} from './agents'
import {Findings} from './diagnosis'
import {checks,investigation} from './investigation.mjs'
import {Plan} from './plan'
import {Repair,Route} from './repair'
import {Trail} from './resources'
import {Badge} from '../../ui/badge'
import {Button} from '../../ui/button'

export function Run({panel,session,start,download,roles:roleNames,connections,selection,select:choose}) {
  const {latest,events:journal} = session
  const [cursor,seek] = useState(null)
  const view = panel.name
  const overview = view==='Overview'
  const playing = view==='Replay'
  const replay = playing && latest.phase==='finished' && cursor && cursor<journal.length
  const events = replay ? journal.slice(0,cursor) : journal
  const [selected,setSelected] = useState('')
  const [scope,focusScope] = useState(null)
  const filter = {agent:selection.source==='run' && selection.agent || '',scope}
  const [query,search] = useState('')
  function setFilter(next) {
    if ('scope' in next) focusScope(next.scope)
    if ('agent' in next) choose(next.agent ? {source:'run',agent:next.agent} : {})
  }
  const model = investigation(events)
  const roles = {a:roleNames[0],b:roleNames[1]}
  const task = events[0].trace
  const active = latest.phase==='automatic'
  function select(uid) {
    setSelected(uid)
    if (uid && window.matchMedia('(max-width: 850px)').matches)
      document.getElementById('activity').scrollIntoView({block:'start'})
  }
  useEffect(()=>{
    if (playing) document.querySelector('.dbScrub input')?.focus()
  },[playing])
  const graph = <AccessMap {...{model,roles,events,filter,setFilter,select,selected}}/>
  const grants = model.scopes.filter(scope=>scope.grant)
  const decisions = model.activity.filter(({event})=>[
    'granted','declined','revoked','expired','skippedGrant','blockedRelease','denied','applied','repairStopped','verified'
  ].includes(event.kind))
  const repair = model.scopes.find(scope=>scope.check==='repair')
  const open = model.agents.filter(agent=>agent.scope && !agent.scope.end)
    .sort((a,b)=>Number(b.scope.state==='Pending')-Number(a.scope.state==='Pending'))
  return <>
    <div className="opRow ivTitle">
      <div><Badge live={active && !session.error}>
        {view} · {session.error?'Disconnected':active?'Live':replay?'Read only':'Closed'} · {latest.run.slice(0,8)} · {clock(events[0].at).slice(0,8)} UTC</Badge>
        <h1>{task.question || task.target.name}</h1>
        {task.target && <code>{task.target.namespace} / {task.target.kind} · {task.mode==='diagnose'?'Pinned UID · '+task.target.uid:task.mode==='watch'?'Monitor changes':'Check once'}</code>}</div>
      <div className="opButtons"><Button onClick={download}>Export JSON</Button>
        {!active && <Button kind="primary" onClick={start}>New task</Button>}</div>
    </div>
    <span className="ivAnnounce" role="status">
      {!replay && open.filter(a=>a.scope.state==='Pending').map(a=>roles[a.id]+' requests '+checks[a.scope.check]).join('. ')}
    </span>
    {(overview || playing) && <Route events={journal} active={active} position={events.length} seek={playing?seek:undefined}/>}
    <Agents model={model} session={session} roles={roles} replay={replay}/>
    {panel.name==='Replay' && active && <p className="rsNote">Replay unlocks when this task ends. Live access controls remain available.</p>}
    {playing && <p className="dbMoment"><code>{clock(events.at(-1).at)} UTC</code> {roles[events.at(-1).alias] || 'Host'} · {describe(model.activity.at(-1))}</p>}
    {connections}
    <div className="ivColumns" data-panel={panel.name}>
      <div className="ivMain">
        {model.agents.map(({id,failure})=>failure && <p key={id} role="alert">{failure.reason || 'Check worker cleanup.'}</p>)}
        {view==='Access map' && graph}
        {repair && (!repair.end || overview || playing || view==='Requests') && <Repair key={repair.event.seq} scope={repair} events={events} session={session} select={select} replay={replay}/>}
        {!replay && open.filter(a=>a.scope.check!=='repair').map(agent=><ScopeRequest key={agent.scope.event.seq} agent={agent} role={roles[agent.id]}
          session={session} model={model} select={select}/>)}
        {overview && task.mode==='diagnose' && <Findings events={events} active={active} repair={repair}/>}
        {view==='Workers' && <section className="ivBox dbRoster"><h2>Workers <code>{model.agents.length}</code></h2>
          {model.agents.map(({id,worker})=>{
            const started = events.find(e=>e.alias===id && e.kind==='started')
            const last = events.findLast(e=>e.alias===id)
            return <div key={id} data-agent={id}>
              <b>{roles[id]} · {worker.execution}</b>
              <code>{worker.pod || 'No pod recorded'}</code>
              {started && <><code>UID {started.trace.uid}</code><code>{started.trace.image} · Started {clock(started.at)} UTC</code></>}
              <p>{worker.identity} · {worker.permission}</p>
              <p>{worker.reads} provider reads · {worker.releases} releases · {worker.patches || 0} patches</p>
              {last && <code>{clock(last.at)} UTC · {last.trace?.tool || labels[last.kind] || last.kind}</code>}
              <button className="ivUse" onClick={()=>setFilter({agent:filter.agent===id?'':id})}>
                {filter.agent===id?'Clear worker filter':'Trace '+roles[id]} ↗</button>
            </div>
          })}</section>}
        {view==='Assignments' && <section className="ivBox dbRoster"><h2>Assignments <code>{grants.length} approved requests</code></h2>
          {!grants.length && <p>No grants issued.</p>}
          {grants.toReversed().map(s=><div key={s.event.seq} data-agent={s.id}>
            <b>{roles[s.id]} · {checks[s.check]} · {s.state}</b>
            <code>{s.check==='repair'?'1 write + up to '+s.event.trace.change.samples+' status checks':s.releases+' released · '+s.event.trace.limit+' allowed reads'}</code>
            <code>Granted {clock(s.grant.at)} UTC · {s.end?'Ended '+clock(s.end.at):'Deadline '+clock(s.grant.workers[s.id].deadline)} UTC</code>
            <p>{s.event.trace.fields.join(' · ')}</p>
            {s.items.map(t=><button key={t.uid} className="ivUse" onClick={()=>select(t.uid)}>{t.namespace} / {t.name} ↗<code>{t.uid}</code></button>)}
            <button className="ivUse" onClick={()=>setFilter({scope:s.event.seq})}>Trace request #{s.event.seq} ↗</button>
          </div>)}</section>}
        {view==='Requests' && !model.scopes.length && <p>{active?'Waiting for the first access request.':'No access was requested.'}</p>}
        {view==='Decisions' && <section className="ivBox dbRoster"><h2>Access decisions <code>{decisions.length}</code></h2>
          {!decisions.length && <p>No access decisions recorded.</p>}
          {decisions.toReversed().map(row=><div key={row.event.seq} data-agent={row.event.alias}>
            <b>{roles[row.event.alias]} · {describe(row)}</b><code>{clock(row.event.at)} UTC</code>
            {row.event.reason && <p>{row.event.reason}</p>}
            {row.scope && <button className="ivUse" onClick={()=>setFilter({scope:row.scope.event.seq})}>
              Trace request #{row.scope.event.seq} ↗</button>}
          </div>)}</section>}
        {(overview || view==='Decisions') && <Plan model={model} roles={roles} select={select}/>}
        {(overview || view==='Resources' || playing) && <Trail model={model} roles={roles} selected={selected} select={select}/>}
        {(overview || view==='Requests') && <History scopes={model.scopes} roles={roles} select={select}/>}
      </div>
      <div className="dbObserve">
        {(overview || playing) && graph}
        <Activity {...{model,roles,selected,select,filter,setFilter,query,search}}/>
      </div>
    </div>
  </>
}
