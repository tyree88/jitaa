import {useId} from 'react'
import {given} from './read-scope'
import {standing} from '../live-graph/network.mjs'
import {Countdown,useNow} from '../../ui/countdown'
import {Button} from '../../ui/button'

// One approved request. It has its own limit, deadline and reference, and the owner can end it alone.
// It stays on the card until the authority confirms the end.
export function Grant({grant:r,decisions,recipient,execution,busy,aside,end,marked,unknown,by,children}){
  const id=useId(),now=useNow()
  return <div className="gwGrant" aria-current={marked}>
  <details>
    <summary>{unknown??standing(r,decisions,now)} · {r.connection} · {r.tool} · {r.target} {r.upstream&&'· Delegated by '+by} {marked&&<b>Selected</b>} {!unknown&&<Countdown deadline={r.deadline}/>}</summary>
    {r.uid&&<code>Workload {r.uid}</code>}
    <code>Source {r.source}</code>
    <code>Read {r.tool}{given(r.inputs)} → {r.fields.join(', ')}</code>
    <code>Results go to {recipient} · Up to {r.reads} calls</code>
    <code>Execution {execution}</code>
    {r.request&&<code>Request {r.request}</code>}
    {r.upstream&&<code>Allowance {r.upstream}</code>}
    <code>Assignment {r.assignment}</code>
  </details>
  <Button kind="stop" aria-describedby={id+' '+aside} aria-label={(busy?'Ending':'End assignment')+' · '+r.tool+' · '+r.connection+' · '+r.target} aria-disabled={busy} onClick={end}>
    {busy?'Ending…':'End assignment · '+r.tool}</Button>
  <small id={id}>Ends only {recipient} → gateway → {r.connection} · {r.tool} · {r.target}</small>
  {children}
  </div>
}
