import {useState} from 'react'
import {ReadScope,given} from './read-scope'
import {Button} from '../../ui/button'
import {Countdown} from '../../ui/countdown'

const times=[[3600,'1 hour'],[86400,'1 day'],[604800,'7 days'],[2592000,'30 days']]

// The one request that waits for the owner. Its controls name it, so they never decide the next one. `brief` is the card
// on the switchboard: the same decision, with the long identifiers folded away.
export function Request({request:g,name,app,about,busy,connected,hold,marked,brief,decide}){
  const pending=g.state==='Needs approval',off=!!busy||!connected||!!hold||!pending
  const [standing,extend]=useState('')
  function approve(e){
    e.preventDefault()
    if(!off) decide('approve',{request:g.id,form:g.remote&&new FormData(e.currentTarget),standing:standing?Number(standing):undefined})
  }
  const reason=[about?.user&&'for '+about.user,about?.purpose&&'to do this: '+about.purpose].filter(Boolean).join(', ')
  const why=reason?'Its app says this is '+reason+'. That is not checked.':'The agent gave no reason.'
  const ids=<>
      <code>Results go to {name} · Execution {g.execution} · Request {g.id}</code>
      {g.uid&&<code>{g.connection!==g.context&&g.connection+' · '}{g.context} · {g.target} · UID {g.uid}</code>}
  </>
  return <form className="gwScope" onSubmit={approve} aria-label={'Request '+g.requestedTool+' of '+name}>
    {brief?<><div className="sbAsk"><b>{g.requestedTool}</b><Countdown deadline={g.deadline}/></div>
      <p>{name} asks to read from {g.connection||g.target} for 5 minutes, up to 20 calls. {why}</p></>:<>
      <b>Requested {g.requestedTool}{marked&&' · Selected'}</b>
      <p>{name} called {g.requestedTool} on {g.connection||g.target}. The first use of a read in an execution needs your approval. {why}</p>
      <span>Only this tool and target · Up to 20 calls · 5 minutes from this approval</span>
    </>}
    {!(brief&&g.remote)&&ids}
    {g.remote?<div className="gwReview">
      {!brief&&<strong>{g.connection} · {g.target}</strong>}
      <ReadScope remote={g.remote} brief={brief}>{ids}</ReadScope>
    </div>:g.scope.map(r=><code key={r.tool}>{r.tool}{given(r.inputs)} → {r.projection.join(', ')}</code>)}
    {app&&<label className="gwEvery">Approve for <select value={standing} onChange={e=>extend(e.target.value)}>
      <option value="">this process only</option>
      {times.map(([value,name])=><option key={value} value={value}>every process of {app} for {name}</option>)}</select></label>}
    {standing&&<p>Each process that connects with the key of {app} then gets this read without asking you, whoever it says it works for. It still has 5 minutes and 20 calls at a time. You can stop it at any time.</p>}
    {hold&&<p>{hold}</p>}
    <div className="opButtons">
      <Button kind="primary" aria-disabled={off}>Approve access</Button>
      <Button type="button" aria-disabled={!!busy||!pending} onClick={()=>{if(!busy&&pending) decide('deny',{request:g.id})}}>Deny request</Button>
    </div>
  </form>
}
