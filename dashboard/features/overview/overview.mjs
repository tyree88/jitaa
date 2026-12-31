import {standing} from '../live-graph/network.mjs'

// One row for each read that an open run holds or asks for, and one for a run without any. What needs the owner is first,
// then what ends soonest.
export function accessRows(feeds,now=Date.now()){
  const app=new Map(feeds.sources.filter(s=>s.type==='app').map(s=>[s.id,s.name]))
  const known=feeds.state==='Connected'
  const rows=feeds.sources.filter(s=>s.gateway?.execution&&!s.gateway.closed).flatMap(s=>{
    const g=s.gateway,run={source:s.id,execution:g.execution,name:s.name,app:app.get(s.app),agent:s.app||s.id,about:s.about,calls:g.calls}
    const held=(g.grants||[]).map(r=>({...run,id:r.assignment,assignment:r.assignment,tool:r.tool,connection:r.connection,to:r.source,target:r.target,
      status:known?standing(r,feeds.decisions,now):'Not known',deadline:r.deadline,limit:r.reads,fields:r.fields,
      used:feeds.decisions.filter(d=>d.assignment===r.assignment&&d.operation==='invoke'&&d.decision==='allow').length}))
    if(['Needs approval','Approving'].includes(s.state)) held.unshift({...run,id:g.request,tool:g.requestedTool,connection:g.connection,to:g.requestedSource,target:g.target,
      status:known?s.state:'Not known',deadline:g.deadline})
    return held.length?held:[{...run,id:g.execution,status:known?'No access':'Not known'}]
  })
  const rank=r=>r.status==='Needs approval'?0:r.status==='Approving'?1:r.status==='No access'?3:2
  return rows.sort((a,b)=>rank(a)-rank(b)||(a.deadline||0)-(b.deadline||0)||a.name.localeCompare(b.name))
}

// The reads that ended while their run goes on, with the calls that the gateway stopped since then. The last one of each
// tool is enough, and a new request or read of that tool takes its place.
const endings={'Assignment ended':'Ended','Request expired':'Nobody answered','Request ended':'Connection changed',Denied:'Denied'}
function over(own,events){
  const mine=events.filter(e=>e.kind==='Gateway'&&e.execution===own[0].execution),found=new Map()
  for(const e of mine){
    const key=JSON.stringify([e.connection,e.tool])
    // The owner let it ask again, so what was before does not count.
    if(e.operation==='Can ask again'&&!found.has(key)) found.set(key)
    if(!endings[e.operation]||found.has(key)||own.some(r=>r.tool===e.tool&&r.to===e.connection)) continue
    found.set(key,{id:e.request||e.assignment,request:e.request,source:own[0].source,tool:e.tool,name:own[0].name,at:e.received,
      how:e.operation!=='Assignment ended'?endings[e.operation]:e.result==='expired'?'Time was up':e.result==='completed'?'Ended':'Cut',
      blocked:mine.filter(b=>b.seq>e.seq&&b.tool===e.tool&&b.connection===e.connection&&['Blocked','Withheld'].includes(b.operation))})
  }
  return [...found.values()].filter(Boolean)
}

// The board: each run with its reads, and each connection. Both keep the order of the host, so nothing moves under the
// pointer while an owner cuts a read. A read of a connection that is gone still shows where it goes.
export function board(rows,sources,events=[]){
  const at=new Map(sources.map((s,i)=>[s.id,i])),runs=new Map()
  for(const r of rows) runs.set(r.source,[...runs.get(r.source)||[],r])
  const links=sources.filter(s=>!['gateway','app'].includes(s.type)).map(s=>({id:s.id,name:s.name,state:s.state,problem:s.problem}))
  for(const r of rows) if(r.tool&&!links.some(l=>l.id===r.to)) links.push({id:r.to,name:r.connection||r.target,state:'Not listed'})
  return {runs:[...runs].sort(([a],[b])=>at.get(a)-at.get(b)).map(([id,own])=>({...own[0],id,
      reads:own.filter(r=>r.tool).sort((a,b)=>(a.assignment?0:1)-(b.assignment?0:1)),over:over(own,events)})),
    links:links.map(l=>({...l,readers:new Set(rows.filter(r=>r.to===l.id&&r.status==='Allowed').map(r=>r.agent)).size}))}
}

// An app is one agent, and each time it connects it is a process of that agent. One row stands for the agent, and in it one
// for each user that its processes name, with one entry for each tool that they can read or ask for. What ends first
// gives the time. An agent without an app is its own process.
export const crowd=12
function gather(runs,within,part){
  const found=new Map()
  for(const run of runs){
    const [key,name]=part(run)
    if(!found.has(key)) found.set(key,{id:within+'/'+key,name,runs:[]})
    found.get(key).runs.push(run)
  }
  return [...found.values()].map(g=>{
    const tools=new Map()
    for(const r of g.runs.flatMap(run=>run.reads)){
      if(!['on','wait'].includes(tones[r.status])) continue
      const id=JSON.stringify([g.id,tones[r.status],r.to,r.tool])
      tools.set(id,[...tools.get(id)||[],r])
    }
    return {...g,reads:[...tools].map(([id,reads])=>({...reads[0],id,reads,deadline:Math.min(...reads.map(r=>r.deadline)),
      fields:[...new Set(reads.flatMap(r=>r.fields||[]))]}))}
  })
}
export const groups=runs=>gather(runs,'group',r=>[r.agent,r.app||r.name]).map(g=>({...g,
  users:g.runs.some(r=>r.about?.user)?gather(g.runs,g.id,r=>[r.about?.user||'',r.about?.user||'No user named']).map(u=>({...u,within:g.runs})):[]}))
// What a process says about itself, for a line below its name.
export const says=about=>[about?.user&&'For '+about.user,about?.purpose,about?.parent&&'Started by '+(about.parentName||'a process that is gone')].filter(Boolean).join(' · ')

// The open processes that this one started, and those that they started. It is what the app says.
export function started(sources,execution){
  const open=sources.filter(s=>s.gateway?.execution&&!s.gateway.closed),found=new Set(),from=[execution]
  for(const parent of from) for(const s of open) if(s.about?.parent===parent&&!found.has(s)&&s.gateway.execution!==execution){
    found.add(s)
    from.push(s.gateway.execution)
  }
  return [...found]
}

// The same thing many times in a row is one line, with how often and since when. The rows are newest first.
export function fold(rows){
  const lines=[]
  for(const r of rows){
    const last=lines.at(-1)
    if(last&&['operation','tool','target','principal'].every(k=>last[k]===r[k])) Object.assign(last,{n:last.n+1,since:r.at,first:r.seq})
    else lines.push({...r,n:1,since:r.at,first:r.seq})
  }
  return lines
}

export const clock=ms=>{
  const s=Math.max(0,Math.ceil(ms/1000))
  return Math.floor(s/60)+':'+String(s%60).padStart(2,'0')
}
export const tones={'Needs approval':'wait',Approving:'wait',Allowed:'on','End not confirmed':'bad'}
