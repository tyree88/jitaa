import {ReadScope,given} from './read-scope'
import {Button} from '../../ui/button'
import {Countdown} from '../../ui/countdown'

// The one request that waits for the owner. Its controls name it, so they never decide the next one. `brief` is the card
// on the switchboard: the same decision, with the long identifiers folded away.
export function Request({request:g,name,about,busy,connected,hold,marked,brief,decide}){
  const pending=g.state==='Needs approval',off=!!busy||!connected||!!hold||!pending
  function approve(e){
    e.preventDefault()
    if(!off) decide('approve',{request:g.id,form:g.remote&&new FormData(e.currentTarget)})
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
    {hold&&<p>{hold}</p>}
    <div className="opButtons">
      <Button kind="primary" aria-disabled={off}>Approve access</Button>
      <Button type="button" aria-disabled={!!busy||!pending} onClick={()=>{if(!busy&&pending) decide('deny',{request:g.id})}}>Deny request</Button>
    </div>
  </form>
}
