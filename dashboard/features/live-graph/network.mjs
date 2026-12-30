import {investigation} from '../investigations/investigation.mjs'

// The owner stream is independent of exporter reports. Use host-assigned
// identities and the same UID resolution as the permission review screen.
export function localRows(events,roles,inventory){
  const rows=inventory.history.filter(row=>!row.failed).map(row=>({
    id:row.id,source:'lab',kind:'Discovery',actor:row.actor,operation:row.operation,
    target:row.context,count:row.total,at:row.at,received:row.at,duration:row.duration,
    message:row.id,reply:row.reply,
  }))
  if(!events.length) return rows
  const research=events[0].example==='research'
  const activity=research?events.map(event=>({event})):investigation(events).activity
  for(const {event:e,target,scope,affected} of activity){
    const t=e.trace||{}
    if(!e.alias) continue
    const items=target?[target]:e.kind==='catalog'?[]:affected||[]
    const actor=roles[e.alias]||e.alias
    for(const item of items.length?items:[null]){
      rows.push({id:[e.run,e.seq,item?.uid].join('/'),at:e.at,received:e.at,source:'run',
        kind:'Supervisor',actor,model:t.model||events[0].trace?.selection?.name,pod:e.workers[e.alias]?.pod,run:e.run,sequence:e.seq,
        operation:e.kind,tool:t.tool||scope?.event.trace.tool,check:t.check||scope?.check,
        target:item?item.namespace+'/'+item.name:t.path||t.tool||t.pod||t.model||'Worker lifecycle',
        uid:item?.uid,resource:item?.kind,count:e.kind==='catalog'?t.items?.length:undefined,
        request:e.request,ticket:scope?.event.trace.ticket})
    }
  }
  return rows
}

export const stamp=at=>new Date(at).toISOString().slice(11,23)+' UTC'

export const direct='A direct call with the agent’s own access is not affected.'
const routed='A supported read that an agent sends through the gateway can be approved and ended. '+direct
const nothing='Nothing to approve or end. No call goes through the gateway on this connection.'
const reports=' An exporter with the trace key can add reports of activity.'
// What the owner can see on a connection and what can be stopped there. The type alone decides that: not the name, the
// listing or a report.
export const reach={
  gateway:{label:'Mediated',observe:'Each call that this agent sends through the gateway, with its decision and outcome. Its other calls are not seen.',
    control:'Each read can be approved, denied and ended, and so can the execution. '+direct},
  app:{label:'Mediated · App key',observe:'Each run that this app opens, as an agent of its own.',control:'Disconnect ends the key and every open run. Each run asks for its own reads. '+direct},
  k8s:{label:'Mediated reads',observe:'Object metadata from a list and watch. It does not show who changed an object.',control:routed},
  mcp:{label:'Mediated reads',observe:'The tool listing, and calls through the gateway.'+reports,control:routed},
  a2a:{label:'Directory only',observe:'The skills on the agent card. A listed skill is offered, not used.'+reports,control:nothing},
  aws:{label:'Directory only · Proved with a fixture only',observe:'The runtime listing. A listed runtime is available, not used. No real AWS account has tested this listing.'+reports,control:nothing},
  agent:{label:'Reported only',observe:'Traces as the exporter reports them. They can be late, incomplete or wrong.',control:nothing},
  platform:{label:'Reported only',observe:'Traces as the exporter reports them. They can be late, incomplete or wrong.',control:nothing},
}

// The label of one connection. The host alone knows whether it started the process of an agent. An execution that this
// host does not hold any more has no such mark.
export const label=({type,gateway})=>reach[type].label+
  (gateway?.supervised===undefined?'':gateway.supervised?' · Supervised':' · Session only')

// How recent the evidence of a connection is. What nobody listed or reported stays unknown and is not a zero.
export function evidence({type,state,updated,lastTrace}){
  const listed=['Synced','Listed','Watching'].includes(state)?'Last data '+stamp(updated):updated?'Stale listing, last read '+stamp(updated):
    state==='Failed'?'Listing failed':'No current listing'
  const reported=lastTrace?'Last report '+stamp(lastTrace):'No reports received, activity unknown'
  return [...(['k8s','mcp','a2a','aws'].includes(type)?[listed]:[]),...(['k8s','gateway','app'].includes(type)?[]:[reported])]
}

// The calls and assignments that the gateway routed to one connection. The engine names no connection in its records.
export function routedIds(rows,sources,connection){
  const all=new Set(sources.flatMap(s=>s.gateway?.grants||[]).filter(g=>g.source===connection).map(g=>g.assignment))
  for(const r of rows) if(r.kind==='Gateway'&&r.connection===connection) for(const id of [r.call,r.assignment]) if(id) all.add(id)
  return all
}

// The rows of one selection. A call also brings the engine's records of the assignment that it used. A trace joins neither,
// whatever ID it reports.
export function selected(rows,{source,call},sources=[]){
  const ids=source?routedIds(rows,sources,source):undefined
  const own=r=>['Gateway','Engine'].includes(r.kind)
  const assignment=call&&rows.find(r=>own(r)&&r.call===call&&r.assignment)?.assignment
  return rows.filter(r=>(!source||r.source===source||r.connection===source||own(r)&&(ids.has(r.call)||ids.has(r.assignment)))&&
    (!call||own(r)&&(r.call===call||!!assignment&&!r.call&&r.assignment===assignment)))
}

export function paths(rows){
  const actors=new Map()
  for(const row of rows){
    const key=JSON.stringify([row.source,row.actor,row.pod,row.podUid,row.execution])
    if(!actors.has(key)) actors.set(key,{key,row,edges:new Map()})
    const {edges}=actors.get(key)
    const path=JSON.stringify([row.operation,row.tool,row.target,row.uid,row.resource,row.kind,row.server,row.connection,row.result])
    if(!edges.has(path)) edges.set(path,{path,row,count:0})
    edges.get(path).count++
  }
  return Array.from(actors.values())
}

// One row for each seq, newest first. The host numbers its feed and the engine's records with one counter, so a row that
// arrives twice counts once and a late one takes its own place.
const newest=rows=>[...new Map(rows.map(row=>[row.seq,row])).values()].sort((a,b)=>b.seq-a.seq)

// One message of the owner's stream: a snapshot with events, or a delta.
export function merge(previous,{sources,events,delta,decisions}){
  const known=new Map(sources.map(s=>[s.id,s]))
  const kept=(before,rows)=>newest(events?rows:[...before,...rows]).filter(row=>known.has(row.source))
  return {sources,events:kept(previous.events,events||delta).slice(0,300),
    decisions:kept(previous.decisions,decisions).filter(row=>row.seq>=known.get(row.source).decisions?.since)}
}

export const issuing=row=>['approve','allow'].includes(row.operation)

// What an open grant or allowance is worth now. An end that the engine recorded is final, and without the engine's record
// of the grant nothing is certain. The stream says nothing when an assignment reaches its deadline, so the clock decides.
// The gateway counts no calls. Old records go first, so with the grant every use after it is there too.
export function standing(g,decisions,now=Date.now()){
  const own=decisions.filter(r=>r.assignment===g.assignment&&r.decision==='allow')
  const last=own.find(r=>!r.call&&r.operation!=='delegate')
  if(last&&!issuing(last)) return 'Not allowed'
  if(!own.some(issuing)) return 'unknown'
  if(g.ending) return 'End not confirmed'
  if(g.deadline<=now) return 'Not allowed'
  return !g.recipients&&own.filter(r=>r.operation==='invoke').length>=g.reads?'No calls left':'Allowed'
}

// Without the stream the page knows no present state, only when it last heard from the host.
export const cut=({state,at})=>state==='Connected'?undefined:'Not known'+(at?' since '+stamp(at):'')

// The name of an execution, also of one that is gone while a record still names it.
export const called=({sources,decisions},execution)=>execution==='owner'?'The owner':
  sources.find(s=>s.gateway?.execution===execution)?.name??decisions.find(r=>r.execution===execution)?.actor??'Execution '+execution

// What the engine last confirmed of each assignment, beside what the gateway allows now. The two can differ. Its task, the
// allowance above it and who asked for it come from the records of the engine alone: null when a record says that there is
// none, and unknown without a record.
export function assignments({sources,decisions,state}){
  const all=new Map(),related=new Map()
  for(const row of newest(decisions).reverse()){
    if(!row.assignment) continue
    const {task=null,upstream=null,requester=null,operation}=row
    related.set(row.assignment,{task,upstream,requester,delegation:operation==='allow'||!!related.get(row.assignment)?.delegation})
    // A record of a use names a call, and one of a delegation is about the request. Both leave the assignment as it was.
    if(!row.call&&operation!=='delegate') all.set(row.assignment,{source:row.source,execution:row.execution,
      assignment:row.assignment,confirmed:{phase:operation,at:row.at,seq:row.seq}})
  }
  for(const {id,gateway} of sources) for(const g of [...gateway?.grants||[],...gateway?.allowances||[]]){
    all.set(g.assignment,{source:id,execution:gateway.execution,confirmed:'unknown',...all.get(g.assignment),
      assignment:g.assignment,request:g.request,tool:g.tool,deadline:g.deadline,live:standing(g,decisions)})
  }
  const unknown={task:'unknown',upstream:'unknown',requester:'unknown'}
  return [...all.values()].map(row=>({...row,...(related.get(row.assignment)??unknown),live:state==='Connected'?row.live||'Not allowed':'unknown'}))
}

// What an end takes with it now. Each text that names it uses this, so no two of them can differ: for an execution what it
// holds or waits for and each grant under its allowances, for a connection all that uses it.
export function ending({sources,decisions},{id,gateway}){
  const own=new Set(gateway?.allowances?.map(a=>a.assignment))
  return sources.filter(s=>s.gateway).flatMap(({id:agent,gateway:g})=>
    [...g.grants||[],...(g.allowances||[]).map(a=>({...a,delegation:true})),
      ...(g.request?[{request:g.request,source:g.requestedSource,connection:g.connection,tool:g.requestedTool,target:g.target,waiting:true}]:[])]
      .map(r=>({...r,agent,execution:g.execution,label:r.waiting?'Waiting for approval':standing(r,decisions)}))
      .filter(r=>r.label!=='Not allowed'&&(gateway?agent===id||own.has(r.upstream):r.source===id)))
}

const outcomes=new Set(['Released','Withheld','Blocked','Failed','Discovery complete','Delegated'])
// The phases of each gateway call that somebody recorded, oldest first, and nothing for the others. No row can say that
// a worker received a result, because the gateway does not see that. An ID belongs to one execution of one source.
export function calls(rows){
  const all=new Map()
  for(const row of newest(rows.filter(r=>r.call&&['Gateway','Engine'].includes(r.kind))).reverse()){
    const {source,execution,call,request,assignment,tool,target,kind,operation,result,at,seq}=row
    const key=JSON.stringify([source,execution,call])
    if(!all.has(key)) all.set(key,{source,execution,call,outcome:'unknown',phases:[]})
    const entry=all.get(key)
    entry.phases.push({kind,operation,result,at,seq})
    if(kind==='Engine') continue
    Object.assign(entry,{tool,target},request&&{request},assignment&&{assignment})
    if(outcomes.has(operation)) entry.outcome=operation
    if(operation==='Released') entry.receipt='unknown'
  }
  // Every call starts with this row, so without it older ones are gone.
  for(const entry of all.values()) entry.incomplete=!entry.phases.some(p=>p.operation==='Requested')
  return [...all.values()]
}

// What an agent does now: the latest row of each gateway call without an outcome, and the outcome of its latest call.
export function activity(rows,source){
  const own=newest(rows.filter(r=>r.source===source&&r.kind==='Gateway'&&r.call))
  const over=own.filter(r=>outcomes.has(r.operation)),ended=new Set(over.map(r=>r.call))
  const open=own.filter((r,i)=>!ended.has(r.call)&&own.findIndex(other=>other.call===r.call)===i)
  return {open,last:over[0]}
}

// The record that the owner downloads: the rows on the page, and the whole history of the calls in them.
export function record({feeds,rows,visible=rows,paused=false}){
  const shown=new Set(visible.map(r=>JSON.stringify([r.source,r.execution,r.call])))
  return {exportedAt:new Date().toISOString(),stream:feeds.state,paused,filtered:visible.length<rows.length,
    sources:feeds.sources.map(({id,name,type,state,dropped,decisions,gateway})=>({id,name,type,label:label({type,gateway}),execution:gateway?.execution,
      state:{live:feeds.state==='Connected'?state:'unknown',lastReceived:state},
      dropped:{events:dropped,...(type==='gateway'?{decisions:decisions?.dropped??'unknown'}:{})}})),
    assignments:assignments(feeds),
    calls:calls(rows).filter(c=>shown.has(JSON.stringify([c.source,c.execution,c.call]))),
    rows:visible.map(({id,ticket,...row})=>row)} // The ticket is what decides a request of the current task.
}
