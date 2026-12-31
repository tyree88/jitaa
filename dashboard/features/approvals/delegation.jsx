import {useId} from 'react'
import {called,standing} from '../live-graph/network.mjs'
import {Countdown,useNow} from '../../ui/countdown'
import {Button} from '../../ui/button'
import {Check,Field} from '../../ui/field'

export const listed=(rows,feeds)=>rows.map(a=>(a.delegation?'allowance':a.tool)+' of '+called(feeds,a.execution)+(a.waiting?' (waiting)':'')).join(', ')

// The owner lets this agent ask for grants of one approved read for others. The engine checks each of those requests.
export function Pass({grant:r,name,others,allowance,off,busy,allow}){
  const done=r.passed // One allowance for each read, also after its end
  function submit(e){
    e.preventDefault()
    const form=new FormData(e.currentTarget)
    if(!off&&!busy&&!done) allow({recipients:form.getAll('to'),...Object.fromEntries(['grants','reads','seconds'].map(k=>[k,Number(form.get(k))]))})
  }
  return <details className="gwPass">
    <summary>{allowance?'Can be passed on':done?'Was passed on':'Let '+name+' pass on'} · {r.tool} · {r.connection}</summary>
    <form onSubmit={submit} aria-label={'Delegation of '+r.tool+' by '+name}>
      <p>{name} can then ask for a grant of this read for the agents that you choose. Nobody else can use it, and they cannot pass it on.</p>
      <fieldset><legend>Agents</legend>{others.map(s=><Check key={s.id} name="to" value={s.gateway.execution}>{s.name}</Check>)}
        {!others.length&&<p>No other agent is open.</p>}</fieldset>
      <Field label="Grants" type="number" name="grants" min="1" max="255" defaultValue="1" required/>
      <Field label="Calls together" type="number" name="reads" min="1" max="1000" defaultValue="5" required/>
      <Field label="Seconds" type="number" name="seconds" min="1" max="300" defaultValue="120" required/>
      <Button aria-disabled={off||busy||done}>{allowance?'Delegation allowed':done?'Delegation is over':'Allow delegation'}</Button>
    </form>
  </details>
}

// Permission to ask, and no permission to read. Its end takes every grant below it along.
export function Allowance({allowance:r,name,feeds,below,busy,unknown,end}){
  const id=useId(),now=useNow()
  return <div className="gwGrant">
    <details>
      <summary>{unknown??standing(r,feeds.decisions,now)} · Delegation of {r.tool} · {r.connection} to {r.recipients.map(to=>called(feeds,to)).join(', ')} {!unknown&&<Countdown deadline={r.deadline}/>}</summary>
      <code>Up to {r.grants} {r.grants===1?'grant':'grants'} · {r.reads} calls together</code>
      <code>From assignment {r.read}</code>
      <code>Allowance {r.assignment}</code>
    </details>
    <Button kind="stop" aria-describedby={id} aria-label={(busy?'Ending':'End allowance')+' · '+r.tool+' · '+name} aria-disabled={busy} onClick={end}>
      {busy?'Ending…':'End allowance · '+r.tool}</Button>
    <small id={id}>{unknown?'What is below it now is not known.':below.length?'Ends this allowance and below it '+listed(below,feeds)+'.':'Ends this allowance. No grant is open below it.'} An own read of {name} is not affected.</small>
  </div>
}
