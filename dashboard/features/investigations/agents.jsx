import {checks} from './investigation.mjs'
import {Remaining} from '../../ui/countdown'
import {Button} from '../../ui/button'

export function AgentMark({id}) {
  return <span className="agent" aria-hidden="true">{id.toUpperCase()}</span>
}

export function Agents({model,roles,session,replay}) {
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

export function ScopeRequest({agent,role,session,model,select}) {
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
        <Button aria-label={'Deny '+role} onClick={()=>session.decide('deny',id)}>Deny</Button>
        <Button kind="primary" aria-label={'Approve '+role}
          onClick={e=>{if(e.detail<2) session.decide('approve',id)}}>Approve</Button>
      </div>}
      {active && <code>{scope.releases} released</code>}
    </div>
  </section>
}
