import {AgentMark} from './agents'
import {checks} from './investigation.mjs'
import {Button} from '../../ui/button'

const goals = {
  restart_totals:'Restart counts only', restart_causes:'Restart diagnosis',
  warnings_only:'Warnings only', diagnosis:'Workload diagnosis',
}

export function Plan({model,roles,select}) {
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
        <div className="ivLinks">{items.map(t=><Button key={t.uid} onClick={()=>select(t.uid)}>
          {t.namespace} / {t.name} ↗</Button>)}</div>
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
