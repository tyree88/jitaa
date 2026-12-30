import {standing} from '../live-graph/network.mjs'

// One row for each read that an open run holds or asks for, and one for a run without any. What needs the owner is first,
// then what ends soonest.
export function accessRows(feeds,now=Date.now()){
  const app=new Map(feeds.sources.filter(s=>s.type==='app').map(s=>[s.id,s.name]))
  const known=feeds.state==='Connected'
  const rows=feeds.sources.filter(s=>s.gateway?.execution&&!s.gateway.closed).flatMap(s=>{
    const g=s.gateway,run={source:s.id,execution:g.execution,name:s.name,app:app.get(s.app),calls:g.calls}
    const held=(g.grants||[]).map(r=>({...run,id:r.assignment,assignment:r.assignment,tool:r.tool,connection:r.connection,target:r.target,
      status:known?standing(r,feeds.decisions,now):'Not known',deadline:r.deadline,limit:r.reads,
      used:feeds.decisions.filter(d=>d.assignment===r.assignment&&d.operation==='invoke'&&d.decision==='allow').length}))
    if(['Needs approval','Approving'].includes(s.state)) held.unshift({...run,id:g.request,tool:g.requestedTool,connection:g.connection,target:g.target,
      status:known?s.state:'Not known',deadline:g.deadline})
    return held.length?held:[{...run,id:g.execution,status:known?'No access':'Not known'}]
  })
  const rank=r=>r.status==='Needs approval'?0:r.status==='Approving'?1:r.status==='No access'?3:2
  return rows.sort((a,b)=>rank(a)-rank(b)||(a.deadline||0)-(b.deadline||0)||a.name.localeCompare(b.name))
}
