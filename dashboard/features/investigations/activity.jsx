import {AgentMark} from './agents'
import {checks} from './investigation.mjs'
import {Cube} from '../../ui/cube'
import {Button} from '../../ui/button'

export const clock = at=>new Date(at).toISOString().slice(11,23)

export const labels = {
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

export function History({scopes,roles,select}) {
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
      {items.map(item=><Button key={item.uid} onClick={()=>select(item.uid)}>{item.namespace} / {item.name} ↗</Button>)}
    </details>)}
  </section>
}

export function describe({event,scope,affected}) {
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

export function Activity({model,roles,selected,select,filter,setFilter,query,search}) {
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
            {affected.map(item=><Button key={item.uid} onClick={()=>select(item.uid)}>
              {item.namespace} / {item.name} ↗
            </Button>)}
          </div>}
          <pre>{JSON.stringify({sequence:seq,time:new Date(e.at),request:e.request,reason:e.reason,...trace},null,2)}</pre>
        </details>
      })}
    </div>
  </section>
}
