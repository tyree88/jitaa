import { useEffect, useState } from 'react'
import { AccessMap } from './access-map'
import { Repair, Route } from './repair'
import { Findings } from './diagnosis'
import { checks, investigation } from './investigation.mjs'

export function Cube({kind}) {
  return <svg className="wkCube" data-kind={kind} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
    <path d="M12 2 21 7v10l-9 5-9-5V7Z M3 7l9 5 9-5 M12 12v10"/>
    {kind !== 'Pod' && <path d="M7.5 4.5l9 5v5 M7.5 9.5l9-5"/>}
  </svg>
}


const clock = at=>new Date(at).toISOString().slice(11,23)
const labels = {
  commissioned:'Investigation started', launching:'Creating worker pod', started:'Worker running', bound:'Worker UID verified',
  preflight:'Checking identity and current port', applying:'Sending approved patch', applied:'Patch accepted',
  checking:'Reading rollout status', verifying:'Waiting for rollout', verified:'Rollout verified', repairStopped:'Repair stopped',
  planning:'Evaluating next action', planned:'Model choice',
  catalog:'Discovered resources', requested:'Requested access', approving:'Approval submitted', granted:'Granted access',
  declining:'Denial submitted', declined:'Access denied', revoking:'Revocation requested', revoked:'Access revoked',
  skippedGrant:'Request cancelled', expired:'Access expired', closed:'Access closed', completed:'Agent finished',
  waiting:'Waiting for triage', unneeded:'No further access needed', scopeClosed:'Scope closed',
  opening:'Requested a read', lookup:'Lookup returned', released:'Data released', sample:'Result verified',
  watching:'Watching for changes', resynced:'Rechecked identity after watch expired', blockedRelease:'Release blocked', denied:'Read denied', failure:'Check stopped',
  notStarted:'Worker did not start', exited:'Worker retired', exitFailed:'Cleanup unconfirmed', checkpoint:'Investigation closed',
}

export function AgentMark({id}) {
  return <span className="agent" aria-hidden="true">{id.toUpperCase()}</span>
}

function Remaining({until}) {
  const [,tick] = useState(0)
  useEffect(()=>{const id=setInterval(()=>tick(n=>n+1),500);return ()=>clearInterval(id)},[])
  return <code>{Math.max(0,Math.ceil((until-Date.now())/1000))}s left</code>
}

function Agents({model,roles,session,replay}) {
  return <div className="ivAgents">
    {model.agents.map(({id,state,worker,scope,canStop})=>{
      const name = roles[id]
      const waiting = state==='Waiting'
      const acting = ['Active','Approving'].includes(worker.permission)
      return <section key={id} className="wkAgent" data-agent={id} aria-label={name+' agent'}>
        <AgentMark id={id}/>
        <div className="ivRole">
          <div><strong>{name}</strong>
            {!replay && state==='Needs approval' ? <button className="wkState" data-state={state}
              aria-label={'Review request from '+name} onClick={()=>document.getElementById('access-'+id)?.focus()}>{state}</button> :
              <span className="wkState" data-state={state} role="status">{state}</span>}
          </div>
          <code title={worker.pod}>{waiting ? 'Waiting for matching workloads' :
            state==='Planning' ? model.activity.findLast(row=>row.event.alias===id && row.event.kind==='planning').event.trace.model :
            scope && !scope.end && (!worker.repair || worker.permission==='Pending') ? checks[scope.check]+' · '+scope.items.length+(scope.items.length===1?' target':' targets') :
            worker.repair && worker.permission!=='Pending' ? (worker.checks||0)+' rollout checks · '+(worker.patches||0)+' applied' :
            worker.execution==='Exited' || scope ? 'Total · '+worker.reads+(worker.reads===1?' read':' reads')+' · '+worker.releases+' released' :
            worker.pod || 'Starting worker'}</code>
        </div>
        {!replay && canStop && worker.permission!=='Pending' && <button aria-label={'Revoke '+name}
          className="ivCut" onClick={()=>session.decide('revoke',id)}>{acting?'Revoke':'Cancel'}</button>}
      </section>
    })}
    {session.latest.phase==='automatic' && <button className="ivStop"
      disabled={!model.agents.some(agent=>agent.canStop)}
      onClick={()=>model.agents.filter(agent=>agent.canStop).forEach(agent=>session.decide('revoke',agent.id))}>
      <i/>Stop task</button>}
  </div>
}

function Access({agent,role,session,model,select}) {
  const {id,worker,scope,stopping} = agent
  if (!scope || scope.end) return null
  const {event,items,check} = scope
  const {fields,expires,seconds,limit} = event.trace
  const pending = worker.permission==='Pending'
  const active = worker.permission==='Active'
  if (active && session.latest.mode==='watch') return <section className="ivMonitor ivBox" data-agent={id} aria-label={role+' monitor'}>
    <span className="ivBy"><AgentMark id={id}/>{role} · {items[0].name}</span>
    <Remaining until={worker.deadline}/>
    <code>{scope.releases} released · Up to {limit} reads</code>
  </section>
  const why = event.reason || 'Read the selected workload’s '+checks[check].toLowerCase()+' counters.'
  return <section className="ivRequest ivBox" id={'access-'+id} tabIndex={-1} data-agent={id} aria-label={role+' access request'}>
    <div className="opRow"><h2>{pending?'Access requested':active?'Access active':scope.state}</h2>
      <span className="ivBy"><AgentMark id={id}/>{role}</span></div>
    <p>{session.latest.mode==='diagnose' && <b>Model proposal · </b>}{why}</p>
    <div className="wkScope">
      <strong>{checks[check]} · {items.length} {items.length===1?'target':'targets'}</strong>
      <div>{items.map(item=>{
        const owner = model.resources.get(item.uid).parent?.item
        return <details key={item.uid}>
          <summary><b>{item.name}</b> <code>{item.namespace} / {item.kind}</code></summary>
          <code>UID {item.uid}</code>
          {owner && <code>Owned by {owner.kind} / {owner.name}</code>}
          <button className="ivUse" onClick={()=>select(item.uid)}>Show related activity</button>
        </details>
      })}</div>
    </div>
    <div className="wkFields">{fields.map(field=><code key={field}>{field}</code>)}</div>
    <div className="opRow wkActions">
      <div><b>Read only · {limit===items.length?'1 read per UID':'Up to '+limit+' reads'} · {seconds}s</b>
        {pending && <Remaining until={expires}/>}
        {active && <Remaining until={worker.deadline}/>}</div>
      {pending && !stopping && <div className="opButtons">
        <button aria-label={'Deny '+role} onClick={()=>session.decide('deny',id)}>Deny</button>
        <button className="opPrimary" aria-label={'Approve '+role}
          onClick={e=>{if(e.detail<2) session.decide('approve',id)}}>Approve</button>
      </div>}
      {active && <code>{scope.releases} released</code>}
    </div>
  </section>
}

function Node({node,roles,selected,select}) {
  const {item,findings,scopes,children,parent} = node
  const focused = selected===item.uid
  return <li>
    <button className="ivNode" aria-pressed={focused} aria-label={'Show activity for '+item.namespace+'/'+item.name}
      onClick={()=>select(focused ? '' : item.uid)}>
      <Cube kind={item.kind}/>
      <span className="ivIdentity"><b>{item.name}</b><code>{item.namespace} / {item.kind}</code>
        {parent && <small>From {parent.item.name}</small>}</span>
      <span className="ivEvidence">
        {!scopes.length && <small>{node.involved?'Matched':'Metadata only'}</small>}
        {scopes.map(scope=>{
          const finding = findings.get(scope.id+'-'+scope.check)
          return <span key={scope.event.seq} data-agent={scope.id}>
            <b>{roles[scope.id]}{roles[scope.id]!==checks[scope.check] && ' · '+checks[scope.check]}</b>
            <span>{finding?.trace.answer || scope.state}</span>
          </span>
        })}
      </span>
    </button>
    {focused && <div className="ivInspect">
      <code>UID {item.uid}</code>
      {scopes.map(({event,id,state})=><div key={event.seq} data-agent={id}>
        <b>{roles[id]} · {state}</b><span>{event.trace.fields.join(' · ')}</span>
      </div>)}
    </div>}
    {!!children.length && <ul>{children.map(child=><Node key={child.item.uid} node={child} roles={roles}
      selected={selected} select={select}/>)}</ul>}
  </li>
}

function Trail({model,roles,selected,select}) {
  const [all,showAll] = useState(false)
  const {resources,discovered,involved,roots} = model
  const visible = roots.filter(node=>all || node.involved || !involved || selected===node.item.uid)
  return <section className="ivBox ivTrail" aria-label="Resource trail">
    <div className="opRow">
      <h2>Resource trail</h2>
      {involved>0 && resources.size>involved && <button className="ivToggle" aria-pressed={all} onClick={()=>{
        if (all && !resources.get(selected)?.involved) select('')
        showAll(!all)
      }}>{all?'Show related':'Show all '+resources.size}</button>}
    </div>
    <p>{!discovered ? (model.activity.at(-1).event.phase==='finished' ? 'No discovery results.' : 'Waiting for workload identities…') :
      discovered+' discovered · '+involved+' related. Select a resource to trace its activity.'}</p>
    <ul>{visible.map(node=><Node key={node.item.uid} node={node} roles={roles}
      selected={selected} select={select}/>)}</ul>
  </section>
}

function History({scopes,roles,select}) {
  if (!scopes.length) return null
  return <section className="ivBox ivHistory">
    <h2>Access history <code>{scopes.length}</code></h2>
    {scopes.map(({event,id,check,grant,end,items,state,releases})=><details key={event.seq} data-agent={id}>
      <summary><AgentMark id={id}/><span><b>{checks[check]}</b>
        <code>{roles[id]} · {items.length} {items.length===1?'target':'targets'} · {check==='repair'?'1 patch requested':releases+' released'}</code></span>
        <span>Access {state.toLowerCase()}</span></summary>
      <p>{event.reason || 'Manual check'}</p>
      <code>Requested {clock(event.at)} UTC{grant && ' · Granted '+clock(grant.at)}{end && ' · Ended '+clock(end.at)}</code>
      <p>{event.trace.fields.join(' · ')}</p>
      {items.map(item=><button key={item.uid} onClick={()=>select(item.uid)}>{item.namespace} / {item.name} ↗</button>)}
    </details>)}
  </section>
}
const goals = {
  restart_totals:'Restart counts only', restart_causes:'Restart diagnosis',
  warnings_only:'Warnings only', diagnosis:'Workload diagnosis',
}

function Plan({model,roles,select}) {
  const steps = model.activity.map(row=>row.event).filter(e=>e.kind==='planned')
  const planning = model.agents.find(agent=>agent.state==='Planning')
  if (!steps.length && !planning) return null
  return <section className="ivBox ivPlan" aria-label="Planner decisions">
    <div className="opRow"><h2>Decisions</h2><code>{goals[steps[0]?.trace.goal] || 'Local'} · {steps[0]?.trace.model || 'Planning'}</code></div>
    {steps.map(({alias,seq,trace,reason})=>{
      const {items,resources,evidence,options,check}=trace
      const facts = Object.entries(evidence).flatMap(([name,rows])=>
        Object.entries(rows).map(([ref,value])=>({ref,name,value})))
      return <details data-agent={alias} key={seq}>
        <summary>
          <span className="ivBy"><AgentMark id={alias}/>{roles[alias]}</span>
          <strong>{checks[check]}</strong>
          <code>{items.length===1?items[0].name:items.length?items.length+' targets':facts.length+' observations'}</code>
        </summary>
        <p>{reason}</p>
        {!!options.length && <small>Available actions · {options.map(o=>checks[o]).join(' / ')}</small>}
        {!!facts.length && <ul>{facts.map(({ref,name,value})=>
          <li key={ref+name}><b>{resources[ref].name}</b> · {checks[name]}
            <code>{Object.entries(value).map(([k,v])=>k+' '+(Array.isArray(v)?v.join(', ')||'none':String(v))).join(' · ')}</code>
          </li>)}</ul>}
        <div className="ivLinks">{items.map(t=><button key={t.uid} onClick={()=>select(t.uid)}>
          {t.namespace} / {t.name} ↗</button>)}</div>
      </details>
    })}
    {model.scopes.filter(s=>s.check==='repair').map(({event,id})=>
      <details key={event.seq} data-agent={id}>
        <summary><span className="ivBy"><AgentMark id={id}/>{roles[id]}</span>
          <strong>Propose repair</strong><code>{event.trace.change.target.name}</code></summary>
        <p>{event.reason}</p><button className="ivUse" onClick={()=>select(event.trace.change.target.uid)}>Inspect patch activity ↗</button>
      </details>)}
    {planning && <p role="status" data-agent={planning.id} className="ivBy"><AgentMark id={planning.id}/>
      {roles[planning.id]} is {steps.length?'evaluating the evidence':'matching your question to the inventory'}…</p>}
  </section>
}

function describe({event,scope,affected}) {
  const {trace={},kind} = event
  const label = labels[kind] || kind
  if (kind==='verified'||kind==='verifying') return label+' · '+trace.data.readyReplicas+'/'+trace.data.desired+' ready'
  if (kind==='requested' && trace.change) return 'Requested repair · '+trace.change.before+' → '+trace.change.after
  if (kind==='planning') return trace.model+' · Turn '+trace.turn
  if (kind==='planned') return (trace.tool==='scope.match'?'Scope check':label)+' · '+checks[trace.check]
  if (kind==='catalog') return trace.tool==='k8s.owners' ?
    'Traced '+affected.length+' related '+(affected.length===1?'pod':'pods') :
    'Discovered '+affected.length+' workload identities'
  if (kind==='launching' || kind==='started') return label+' · '+trace.pod
  if (kind==='sample') return 'Verified · '+trace.answer
  if (kind==='commissioned') return trace.question || 'Started '+trace.mode+' check'
  if (kind==='completed' && trace.answer) return trace.check ? label+' · '+checks[trace.check] : trace.answer
  if (['requested','granted','scopeClosed','declined','revoked'].includes(kind) && scope)
    return label+' · '+checks[scope.check]+' ('+scope.items.length+')'
  return label
}

function Activity({model,roles,selected,select,filter,setFilter,query,search}) {
  const agent = filter.agent || ''
  const node = model.resources.get(selected)
  const entries = model.activity.filter(({event,affected,scope})=>
    (!agent || event.alias===agent) && (!filter.scope || scope?.event.seq===filter.scope) &&
    (!selected || affected.some(item=>item.uid===selected)) &&
    (!query || [labels[event.kind],event.kind,event.request,roles[event.alias],event.reason,JSON.stringify(event.trace)]
      .join(' ').toLowerCase().includes(query.toLowerCase())))
  return <section id="activity" className="ivBox ivActivity" aria-label="Agent activity">
    <div className="opRow">
      <h2>Activity <code>{entries.length}</code></h2>
      <div className="opFilters"><select aria-label="Filter agent" value={agent} onChange={e=>setFilter({agent:e.target.value})}>
        <option value="">All agents</option>
        {model.agents.map(({id})=><option key={id} value={id}>{roles[id]}</option>)}
      </select></div>
    </div>
    <input type="search" className="dbSearch" aria-label="Search activity" placeholder="Search events, tools or resources…"
      value={query} onChange={e=>search(e.target.value)}/>
    {filter.scope && <button className="ivFocus" aria-label="Clear permission filter" onClick={()=>setFilter({scope:null})}>
      Request #{filter.scope} · {checks[model.scopes.find(s=>s.event.seq===filter.scope)?.check] || 'Outside replay'} <b>×</b></button>}
    {selected && <button className="ivFocus" aria-label="Clear resource filter" onClick={()=>select('')}>
      <Cube kind={node?.item.kind}/>{node ? node.item.namespace+' / '+node.item.name : 'Outside replay'} <b>×</b></button>}
    <div className="ivFeed" key={selected+agent+filter.scope} aria-label="Activity from newest to oldest">
      {!entries.length && <p>No activity for this selection.</p>}
      {entries.toReversed().map(entry=>{
        const {event:e,target,affected} = entry
        const {trace={},alias,kind,seq} = e
        return <details key={seq} data-agent={alias} data-kind={kind}>
          <summary>
            <span className="ivDot"/>
            <span className="ivLine"><span><b>{roles[alias] || 'Host'}</b><code>{trace.tool}</code>
              <time>{clock(e.at)}</time></span>
              <strong>{describe(entry)}</strong>
              {target && <code>{target.namespace} / {target.name}</code>}
              {e.reason && <small>{e.reason}</small>}
            </span>
          </summary>
          {!!affected.length && kind!=='catalog' && <div className="ivLinks">
            {affected.map(item=><button key={item.uid} onClick={()=>select(item.uid)}>
              {item.namespace} / {item.name} ↗
            </button>)}
          </div>}
          <pre>{JSON.stringify({sequence:seq,time:new Date(e.at),request:e.request,reason:e.reason,...trace},null,2)}</pre>
        </details>
      })}
    </div>
  </section>
}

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
      <div><code className="ivTag"><i data-live={active && !session.error}/>
        {view} · {session.error?'Disconnected':active?'Live':replay?'Read only':'Closed'} · {latest.run.slice(0,8)} · {clock(events[0].at).slice(0,8)} UTC</code>
        <h1>{task.question || task.target.name}</h1>
        {task.target && <code>{task.target.namespace} / {task.target.kind} · {task.mode==='diagnose'?'Pinned UID · '+task.target.uid:task.mode==='watch'?'Monitor changes':'Check once'}</code>}</div>
      <div className="opButtons"><button onClick={download}>Export JSON</button>
        {!active && <button className="opPrimary" onClick={start}>New task</button>}</div>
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
        {!replay && open.filter(a=>a.scope.check!=='repair').map(agent=><Access key={agent.scope.event.seq} agent={agent} role={roles[agent.id]}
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
