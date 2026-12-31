import {useState} from 'react'
import {advise,ask,told} from './authority.mjs'
import {useNow} from '../../ui/countdown'

// What the records prove about the selection, or about all. The words come from code, and the advice ends nothing.
function Facts({feeds,selection}){
  useNow() // A deadline can pass without an event.
  const source=feeds.sources.find(s=>s.id===selection.source),execution=source?.gateway?.execution
  const {facts,limits}=ask(feeds,source&&(execution?{execution}:{resource:source.id}))
  const held=execution?facts.find(f=>f.fact==='holds').value:[]
  const advice=held!=='unknown'&&held.length>0&&advise(feeds,held.map(r=>r.assignment))
  return <>
    {advice&&<p className="gwAdvice">Narrowest end of all this access. {advice.problem??told(feeds,[advice.fact])[0].text}</p>}
    {told(feeds,facts).map(f=><div className="gwFact" key={[f.execution,f.assignment,f.resource,f.fact].join()}>{f.text}<br/><small>{f.cited.join(' · ')||'No record'}</small></div>)}
    {limits.map(text=><p key={text}>{text}</p>)}
  </>
}

export function AccessFacts(props){
  const [open,setOpen]=useState(false)
  return <details className="gwResult" aria-label="Access facts" onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary>Who can do what now, and the record of each fact</summary>
    {open&&<Facts {...props}/>}
  </details>
}
