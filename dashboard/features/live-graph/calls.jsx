import {useState} from 'react'
import {assignments,called,calls,cut,selected,stamp} from './network.mjs'

// Where the authority of one call came from, as the engine recorded it, and what is left of it now.
function Lineage({call:c,feeds}){
  const known=assignments(feeds),own=known.find(a=>a.assignment===c.assignment)
  if(!c.assignment) return <p>No grant is recorded for this call.</p>
  const above=known.find(a=>a.assignment===own?.upstream)
  const state=a=>a.confirmed==='unknown'?'state not known':a.confirmed.phase+' at '+stamp(a.confirmed.at)
  const rows=[['Agent',called(feeds,c.execution)+' · Execution '+c.execution],
    ['Task',!own||own.task==='unknown'?'Not known':own.task??'This engine has no tasks and no delegation'],
    ['Allowance above',!own||own.upstream==='unknown'?'Not known':!own.upstream?'None. The owner approved this itself.':
      own.upstream+' · '+(above?called(feeds,above.execution)+' · '+state(above):'Its records are not known')],
    [own?.delegation?'Allowance':'Grant',c.assignment+' · '+(own?state(own):'state not known')],
    ['Asked for by',!own||own.requester==='unknown'?'Not known':called(feeds,own.requester)],
    ['Authority now',cut(feeds)??(own?own.live+(own.live==='Allowed'?' until '+stamp(own.deadline):''):'Not known')]]
  return <dl className="netLineage" aria-label="Where the authority came from">{rows.map(([name,value])=>
    <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
}

// Each gateway call of the selection, newest first. The followed one shows its steps: what the gateway, the engine and the
// provider did.
export function Calls({rows,names,call,follow,feeds}){
  const [limit,expand]=useState(12)
  const all=calls(rows).toReversed()
  const steps=call?selected(rows,{call}).sort((a,b)=>a.seq-b.seq):[]
  return <section className="ivBox netCalls" aria-label="Calls and decisions">
    <div className="opRow"><h2>Calls and decisions</h2><code>{all.length} {all.length===1?'call':'calls'}</code></div>
    {!all.length&&<p>No gateway call in this selection.</p>}
    {all.slice(0,limit).map(c=><div key={c.call}>
      <button className="netCall" aria-pressed={c.call===call} onClick={()=>follow(c)}>
        <span>{names.get(c.source)}</span><span>{c.tool||'Unknown tool'}{c.target&&' · '+c.target}</span>
        <b>{c.outcome==='unknown'?'No outcome':c.outcome}</b><code>{stamp(c.phases[0].at).slice(0,12)}</code>
      </button>
      {c.call===call&&<Lineage call={c} feeds={feeds}/>}
      {c.call===call&&<ol className="netSteps">{steps.map(r=><li key={r.id}><b>{r.operation==='Provider answered'?'Provider':r.kind}</b>
        {' · '+[r.operation,r.decision,r.result].filter(Boolean).join(' · ')} <code>{stamp(r.at)}</code></li>)}</ol>}
      {c.call===call&&<p>{c.incomplete&&'Older steps of this call are gone. '}{c.receipt?'The gateway does not see whether the agent received the result.':
        c.outcome==='unknown'?c.phases.some(p=>p.operation==='Invoked')&&(cut(feeds)||feeds.sources.find(s=>s.id===c.source)?.gateway?.closed)?
          'Nobody recorded an outcome. The provider may have got this call. Check there before you repeat it.':'Nobody recorded an outcome yet.':
          c.outcome==='Withheld'?'The provider got this call. The end of the access does not undo what it did.':''}</p>}
    </div>)}
    {all.length>limit&&<button className="ivUse" onClick={()=>expand(limit+12)}>Show more calls · {all.length-limit} remaining</button>}
  </section>
}
