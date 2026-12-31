import {useId,useState} from 'react'
import {AccessFacts} from './access-facts'
import {Now,Private} from './agent-state'
import {Assignments} from './assignments'
import {refusal,send} from './decide.mjs'
import {Rows} from './rows'
import {Allowance,Pass,listed} from '../approvals/delegation'
import {Grant} from '../approvals/grant'
import {Request} from '../approvals/request'
import {assignments,called,cut,direct,ending,standing} from '../live-graph/network.mjs'
import {Countdown} from '../../ui/countdown'
import {Button} from '../../ui/button'

export function AgentAccess({session,source,feeds,selection={},select,hold}){
  const [error,fail]=useState('')
  const [busy,wait]=useState('')
  const aside=useId()
  const {name,about,gateway:g,state}=source
  const {events}=feeds,connected=feeds.state==='Connected',unknown=cut(feeds)
  const ends=ending(feeds,source),off=!connected||!!hold
  const requester=r=>(asked=>!asked||asked==='unknown'?'an agent that no record names':called(feeds,asked))(assignments(feeds).find(a=>a.assignment===r.assignment)?.requester)
  const waiting=['Needs approval','Approving'].includes(state)
  const chosen=selection.source===source.id
  // The session is still open, but nothing that the owner approved is left in it.
  const ended=!unknown&&state==='Connected'&&!g.grants?.length&&!g.allowances?.length&&assignments(feeds).some(a=>a.execution===g.execution)
  // Connected, but each read that it holds has no call left.
  const spent=!unknown&&!waiting&&g.grants?.length>0&&!g.allowances?.length&&g.grants.every(r=>standing(r,feeds.decisions)==='No calls left')
  async function decide(decision,{request,form,assignment,terms,standing}={}){
    fail('')
    wait(terms?decision+assignment:assignment??decision)
    try{
      await send(session,source,decision,{request,form,assignment,terms,standing})
    }catch(err){fail(refusal(err))}
    finally{wait('')}
  }
  const short=item=>[item.tool||item.requestedTool,item.connection,item.target].filter(Boolean).join(' · ')
  return <article className="gwAccess" data-state={unknown?undefined:ended?'Access ended':state} aria-label={name+' gateway'} aria-current={chosen}>
    <div className="opRow">
      <div className="gwName">
        <b>{name}</b><span>{unknown??(ended?'Access ended · agent still Connected':spent?'No calls left · agent still Connected':state)}</span>{chosen&&<b>Selected</b>}
        <code>{(g.model?'Local · '+g.model:'External agent')+(g.supervised?' · Supervised':' · Session only')}</code>
        {g.deadline&&!unknown&&!ended&&<Countdown deadline={g.deadline}/>}
      </div>
      <div className="opButtons">
        <code>{g.calls} {g.calls===1?'call':'calls'} · {g.inFlight} {waiting?'waiting':'in flight'}</code>
        {select&&<Button aria-pressed={chosen} aria-label={'Select '+name} onClick={()=>select(chosen?{}:{source:source.id})}>{chosen?'Selected':'Select'}</Button>}
        {!g.closed && <Button kind="stop" aria-describedby={aside} aria-disabled={busy==='revoke'} onClick={()=>{if(busy!=='revoke') decide('revoke')}}>
          {busy==='revoke'?'Ending execution…':'End execution'}</Button>}
      </div>
    </div>
    {about&&Object.keys(about).length>0&&<p className="gwAside">{[about.user&&'User '+about.user,about.purpose,about.parent&&'Started by '+(about.parentName||'process '+about.parent),
      about.client&&'Program '+about.client].filter(Boolean).join(' · ')}. The app says so, and no access follows from it.</p>}
    <Now {...{events,source,unknown}}/>
    <Private session={session} source={source}/>
    <div className="gwTarget"><strong>{g.connection&&!g.uid&&!g.remote&&g.connection+' · '}{g.target}</strong>{g.sample&&<span>
      Last read · {g.sampleTarget} · {g.sample} · {new Date(g.sampleAt).toISOString().slice(11,19)} UTC
    </span>}
      {state==='Active' && <code>{g.invoked} invoked · {g.released} released</code>}</div>
    <Rows items={g.grants?.map(r=>({...r,id:r.request??r.assignment}))||[]} over={r=>short(r)+' · Assignment '+r.assignment+' is over'} row={r=>
      <Grant grant={r} decisions={feeds.decisions} recipient={name} execution={g.execution} aside={aside} marked={!!selection.source&&r.source===selection.source}
        unknown={unknown} by={requester(r)}
        busy={busy===r.assignment} end={()=>{if(busy!==r.assignment) decide('end',{assignment:r.assignment})}}>
        {g.engineTask&&!r.upstream&&<Pass grant={r} {...{name,off}} allowance={g.allowances?.find(a=>a.read===r.assignment)}
          others={feeds.sources.filter(s=>s.id!==source.id&&s.gateway?.execution&&!s.gateway.closed)} busy={busy==='delegate'+r.assignment}
          allow={terms=>decide('delegate',{assignment:r.assignment,terms})}/>}
      </Grant>}/>
    <Rows items={g.allowances?.map(r=>({...r,id:r.assignment}))||[]} over={r=>'Delegation of '+r.tool+' · Allowance '+r.assignment+' is over'} row={r=>
      <Allowance allowance={r} {...{name,feeds,unknown}} below={ends.filter(a=>a.upstream===r.assignment)}
        busy={busy===r.assignment} end={()=>{if(busy!==r.assignment) decide('end',{assignment:r.assignment})}}/>}/>
    <Rows items={waiting?[{...g,state,id:g.request}]:[]} over={r=>short(r)+' · Request '+r.id+(g.grants?.some(a=>a.request===r.id)?' is approved':' is over')} row={r=>
      <Request request={r} app={feeds.sources.find(s=>s.id===source.app)?.name} {...{name,about,busy,connected,hold,decide}} marked={!!selection.source&&r.requestedSource===selection.source}/>}/>
    {!g.closed&&(g.engineTask!==undefined||ends.length>0)&&<p className="gwAside">{g.engineTask?'Task '+g.engineTask+'. ':g.engineTask===null?'This engine has no tasks and no delegation. Install the Rust engine and start the dashboard with EPHEMERAL_ENGINE=rust for both. ':'No task of its own yet. '}
      End execution ends {unknown?'what is open then. That is not known now.':ends.length?listed(ends,feeds)+'.':'no open assignment.'}</p>}
    {!g.closed&&<p id={aside} className="gwAside">End stops only what goes through the gateway. {direct}</p>}
    {error&&<p role="alert">{error}</p>}
  </article>
}

export function GatewayAccess({session,feeds,selection={},select,panel,hold}){
  const agents=feeds.sources.filter(s=>s.gateway?.execution)
  return <section className="gwAgents" aria-label="Gateway access">
    {agents.filter(s=>s.gateway.problem).map(s=>
      <p key={s.id} role="alert">{s.name} · {s.gateway.problem}</p>)}
    <Rows items={agents.filter(s=>!s.gateway.closed)} over={s=>s.name+' · Execution '+s.gateway.execution+' is over'} row={s=>
      <AgentAccess source={s} {...{session,feeds,selection,select,hold}}/>}/>
    {agents.filter(s=>s.gateway.closed&&s.gateway.model&&s.gateway.sample).map(s=>
      <details className="gwResult" key={s.id}>
        <summary>{s.name} · {s.state} · Last read · {s.gateway.sampleTarget} · {s.gateway.sample}</summary>
        <Private session={session} source={s}/>
        {feeds.events.filter(e=>e.execution===s.gateway.execution&&e.measurement).reverse().map(e=>
          <div key={e.seq}><code>{e.target} · {e.tool}</code> {e.measurement}</div>)}
      </details>)}
    <Assignments {...{feeds,selection}} open={panel==='Assignments'}/>
    {agents.length>0&&<AccessFacts {...{feeds,selection}}/>}
  </section>
}
