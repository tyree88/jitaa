import {useState} from 'react'
import {activity} from '../live-graph/network.mjs'
import {Button} from '../../ui/button'

// The task text and the input values are not in the stream. They come only for this action and leave with it.
export function Private({session,source}){
  const [shown,show]=useState()
  const [error,fail]=useState(false)
  const {execution,model,grants,scope}=source.gateway
  if(!model&&![...grants.filter(r=>r.request),...scope].some(r=>r.inputs?.length)) return null
  async function reveal(){
    fail(false)
    if(shown) return show()
    try{show(await session.send('feeds',{action:'reveal',id:source.id,execution}))}
    catch{fail(true)}
  }
  return <div className="gwPrivate">
    <Button aria-expanded={!!shown} onClick={reveal}>{shown?'Hide':'Show'} task and input values</Button>
    {shown?.task&&<p className="gwTask">{shown.task}</p>}
    {shown&&Object.entries(shown.inputs).map(([request,input])=><code key={request}>Request {request} {JSON.stringify(input)}</code>)}
    {error&&<p role="alert">Could not read the private values.</p>}
  </div>
}

const did=r=>[r.actor,r.tool,r.connectionName,r.target,r.operation].filter(Boolean).join(' · ')

// What the agent does now, from the events of the gateway.
export function Now({events,source,unknown}){
  const {open,last}=activity(events,source.id)
  return <div className="gwNow">
    {unknown?last&&<p>Last known · {did(last)}</p>:source.gateway.inFlight>0?open.map(r=><p key={r.call}><b>Now</b> {did(r)}</p>):
      <p>{last?'No call in flight · Last '+did(last):'No call yet'}</p>}
  </div>
}
