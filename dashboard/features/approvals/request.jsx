import {ReadScope,given} from './read-scope'
import {Button} from '../../ui/button'

// The one request that waits for the owner. Its controls name it, so they never decide the next one.
export function Request({request:g,name,busy,connected,hold,marked,decide}){
  const pending=g.state==='Needs approval',off=!!busy||!connected||!!hold||!pending
  function approve(e){
    e.preventDefault()
    if(!off) decide('approve',{request:g.id,form:g.remote&&new FormData(e.currentTarget)})
  }
  return <form className="gwScope" onSubmit={approve} aria-label={'Request '+g.requestedTool+' of '+name}>
    <b>Requested {g.requestedTool}{marked&&' · Selected'}</b>
    <p>{name} called {g.requestedTool} on {g.connection||g.target}. The first use of a read in an execution needs your approval. The agent gave no reason.</p>
    <span>Only this tool and target · Up to 20 calls · 5 minutes from this approval</span>
    <code>Results go to {name} · Execution {g.execution} · Request {g.id}</code>
    {g.uid&&<code>{g.connection!==g.context&&g.connection+' · '}{g.context} · {g.target} · UID {g.uid}</code>}
    {g.remote?<div className="gwReview">
      <strong>{g.connection} · {g.target}</strong>
      <ReadScope remote={g.remote}/>
    </div>:g.scope.map(r=><code key={r.tool}>{r.tool}{given(r.inputs)} → {r.projection.join(', ')}</code>)}
    {hold&&<p>{hold}</p>}
    <div className="opButtons">
      <Button kind="primary" aria-disabled={off}>Approve access</Button>
      <Button type="button" aria-disabled={!!busy||!pending} onClick={()=>{if(!busy&&pending) decide('deny',{request:g.id})}}>Deny request</Button>
    </div>
  </form>
}
