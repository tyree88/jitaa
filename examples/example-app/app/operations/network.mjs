import {investigation} from './investigation.mjs'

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
