import {useLayoutEffect,useRef,useState} from 'react'
import {refusal,send} from '../agents/decide.mjs'
import {Request} from '../approvals/request'
import {Button} from '../../ui/button'
import {Dialog} from '../../ui/dialog'
import {board,clock,crowd,groups,tones} from './overview.mjs'
import {stamp} from '../live-graph/network.mjs'

const wire=(x1,y1,x2,y2)=>{const mid=(x1+x2)/2;return `M${x1} ${y1}C${mid} ${y1} ${mid} ${y2} ${x2} ${y2}`}

// The page decides where the cards are, at every size. The wires follow them.
function measure(root){
  const base=root.getBoundingClientRect()
  const box=el=>{const r=el.getBoundingClientRect();return {left:r.left-base.left,right:r.right-base.left,mid:r.top-base.top+r.height/2,height:r.height}}
  const links=new Map([...root.querySelectorAll('[data-link]')].map(el=>[el.dataset.link,{...box(el),ends:[]}]))
  const wires=[...root.querySelectorAll('[data-wire]')].map(el=>{
    const at=box(el),agent=box(el.closest('.sbRun').querySelector('.sbAgent')),to=links.get(el.dataset.to)
    const found={id:el.dataset.wire,start:wire(agent.right,agent.mid,at.left+2,at.mid),at,to}
    to?.ends.push(found)
    return found
  })
  for(const {ends,height,mid,left} of links.values()) ends.forEach((w,i)=>{
    w.end=wire(w.at.right-2,w.at.mid,left,mid+(i-(ends.length-1)/2)*Math.min(base.width<700?7:14,(height-24)/ends.length))
  })
  // The gaps are narrow on a phone, so the wires are too.
  const scale=base.width<700?.5:1
  return wires.map(({id,start,end})=>({id,start,end,scale}))
}

function Read({read:r,now,known,busy,end}){
  const off=r.status!=='Allowed'
  return <div className="sbRead" data-wire={r.id} data-to={r.to} data-tone={off?tones[r.status]||'off':'on'}>
    <div><b title={r.tool}>{r.tool}</b><small>{off?r.status:<><span>Sees {r.fields.join(', ')}. </span>{r.limit-r.used} of {r.limit} calls left</>}</small></div>
    {known&&!off&&<time>{clock(r.deadline-now)}</time>}
    <Button disabled={!known||!!busy} aria-label={'Cut '+r.tool+' of '+r.name} onClick={()=>end(r)}>{busy===r.id?'Cutting…':'Cut'}</Button>
  </div>
}

// A read that is over keeps its place, but its wire stops here. What the agent tries now does not reach the data.
function Over({read:r,now}){
  const n=r.blocked.length
  return <div className="sbRead sbOver" data-wire={r.id} data-hit={n>0&&now-r.blocked[0].received<3000}>
    <div><b title={r.tool}>{r.tool}</b><small>{r.how} at {stamp(r.at).slice(0,8)}</small></div>
    <strong role="status">{n?count(n,'call')+' blocked since':'No call since'}</strong>
  </div>
}

// A request sits in the middle of its wire. On a phone it opens as a sheet, because the card does not fit there.
function Ask({read:r,source,session,known,fail}){
  const [busy,wait]=useState('')
  const [sheet,open]=useState(false)
  async function decide(decision,input){
    fail('')
    wait(decision)
    try{await send(session,source,decision,input)}
    catch(err){fail(refusal(err))}
    finally{wait('')}
  }
  const g=source.gateway
  const form=<Request request={{...g,state:source.state,id:g.request}} name={r.name} connected={known} brief {...{busy,decide}}/>
  return <div className="sbRead sbCard" data-wire={r.id} data-to={r.to} data-tone="wait">
    {!sheet&&form}
    <Button aria-label={'Review the request of '+r.name} onClick={()=>open(true)}>Asks</Button>
    {sheet&&<Dialog className="sbCard sbSheet" label="Review request" close={()=>open(false)}>{form}
      <Button onClick={()=>open(false)}>Close</Button></Dialog>}
  </div>
}

// One tool of all agents of an app. A request needs a look at its own fields, so the group only opens the agents.
function Shared({read:r,now,known,busy,cut,show}){
  const wait=tones[r.status]==='wait',n=r.reads.length
  return <div className="sbRead" data-wire={r.id} data-to={r.to} data-tone={wait?'wait':'on'}>
    <div><b title={r.tool}>{r.tool}</b><small>{wait?count(n,'agent')+(n===1?' asks':' ask'):<><span>{count(n,'agent')}. </span>Sees {r.fields.join(', ')}</>}</small></div>
    {known&&<time aria-label={'First one ends in '+clock(r.deadline-now)}>{clock(r.deadline-now)}</time>}
    {wait?<Button onClick={show}>Review</Button>:
      <Button disabled={!known||!!busy} aria-label={'Cut '+r.tool+' of '+count(n,'agent')+' of '+r.app} onClick={()=>cut(r)}>{busy===r.id?'Cutting…':n>1?'Cut '+n:'Cut'}</Button>}
  </div>
}

const count=(n,one)=>n+' '+one+(n===1?'':'s')

// Agents on the left, connections on the right, and one wire for each read that is allowed now. A wire gets thinner as
// its time runs out. Its dashes move only while the gateway releases data over it.
export function Switchboard({session,feeds,rows,now,known,busy,end,cut,stop,open,fail,focus}){
  const [shown,show]=useState()
  const root=useRef()
  const [paths,draw]=useState([])
  const {runs,links}=board(rows,feeds.sources,feeds.events)
  const apps=runs.length>crowd?groups(runs):[]
  const reads=new Map([...apps,...runs].flatMap(r=>[...r.reads,...(r.over||[]).map(o=>({...o,status:'Over'}))]).map(r=>[r.id,r]))
  const flowing=new Set(feeds.events.filter(e=>e.operation==='Released'&&now-e.received<6000).map(e=>e.assignment))
  function redraw(){
    const next=measure(root.current)
    draw(last=>JSON.stringify(last)===JSON.stringify(next)?last:next)
  }
  useLayoutEffect(redraw)
  useLayoutEffect(()=>{
    const watch=new ResizeObserver(redraw)
    watch.observe(root.current)
    return ()=>watch.disconnect()
  },[])
  const one=run=>{
    const [title,part]=run.app&&run.name.startsWith(run.app+' · ')?[run.app,run.name.slice(run.app.length+3)]:[run.name]
    const allowed=run.reads.filter(r=>r.status==='Allowed').length,asks=run.reads.some(r=>tones[r.status]==='wait')
    const source=feeds.sources.find(s=>s.id===run.id)
    return <article className="sbRun" key={run.id} aria-label={run.name}>
      <div className="sbAgent" data-tone={asks?'wait':allowed?'on':undefined}>
        <button className="sbOpen" onClick={()=>open(run.id)} aria-label={'Open '+run.name}><b>{title}</b>
          <small>{part&&part[0].toUpperCase()+part.slice(1)+'. '}<span>{!known?'Not known':asks?'Needs approval':allowed?count(allowed,'read')+' allowed':'No access'}</span></small></button>
        <Button aria-label={'End run of '+run.name} disabled={!known||!!busy} onClick={()=>stop(run)}>{busy===run.id?'Ending…':'End run'}</Button>
      </div>
      <div className="sbReads">{run.reads.map(r=>r.assignment||!known?<Read key={r.id} read={r} {...{now,known,busy,end}}/>:
        <Ask key={r.id} read={r} {...{source,session,known,fail}}/>)}
        {known&&run.over.map(r=><Over key={r.id} read={r} now={now}/>)}</div>
    </article>
  }
  return <section className="sb" aria-label="Switchboard" ref={root}>
    <svg className="sbWires" aria-hidden="true">{paths.map(({id,start,end,scale})=>{
      const r=reads.get(id)
      if(!r) return null
      const tone=r.status==='Allowed'?'on':tones[r.status]||'off'
      const width=tone==='on'&&known?3+Math.max(0,Math.min(300,(r.deadline-now)/1000))/30:4
      return <g key={id} data-tone={tone} data-flow={r.reads?r.reads.some(r=>flowing.has(r.id)):flowing.has(id)}>{[start,end].map((d,i)=>d&&<g key={i} data-part={i?'end':'start'}>
        <path d={d} strokeWidth={width*scale}/>{tone==='on'&&<path className="sbDash" d={d}/>}</g>)}</g>
    })}</svg>
    <div className="sbRuns">
      <div className="sbNames"><h2>Agents</h2><h2>What each one can read right now</h2></div>
      {apps.length?apps.map(g=>g.runs.length===1?one(g.runs[0]):<div className="sbGroup" key={g.id} data-open={shown===g.id}>
        <article className="sbRun" aria-label={g.name}>
          <div className="sbAgent" data-tone={g.reads.some(r=>tones[r.status]==='wait')?'wait':g.reads.length?'on':undefined}>
            <button className="sbOpen" aria-expanded={shown===g.id} onClick={()=>show(shown===g.id?undefined:g.id)}><b>{g.name}</b>
              <small>{!known?'Not known':count(g.runs.length,'agent')+', '+g.runs.filter(r=>r.reads.some(r=>r.status==='Allowed')).length+' with access'}</small></button>
            <Button aria-label={(shown===g.id?'Hide':'Show')+' agents of '+g.name} onClick={()=>show(shown===g.id?undefined:g.id)}>{shown===g.id?'Hide':'Show'}</Button>
          </div>
          <div className="sbReads">{g.reads.map(r=><Shared key={r.id} read={r} {...{now,known,busy,cut}} show={()=>show(g.id)}/>)}</div>
        </article>
        {shown===g.id&&g.runs.map(one)}
      </div>):runs.map(one)}
    </div>
    <div className="sbLinks"><h2>Your data</h2>
      {links.map(l=><button className="sbLink" key={l.id} data-link={l.id} data-bad={!!l.problem} onClick={()=>focus('Connections')}>
        <b>{l.name}</b><small>{!known?'Not known':l.problem?l.state:l.readers?count(l.readers,'agent')+' reading':'Nobody is reading'}</small></button>)}
      {!links.length&&<p>No tool is connected yet.</p>}
    </div>
  </section>
}
