// One projection of the owner stream. Rebuilding from a replay never sends a command.
// Worker aliases can make several requests, and workload names can be reused.
export const checks = {
  repair:'Repair readiness port', handoff:'Trace related pods', finish:'Conclude', clarify:'Clarify scope',
  replicas:'Replica status', containers:'Pod status', events:'Pod warnings', restarts:'Restart counts',
  readiness:'Readiness', rollout:'Rollout', failures:'Failures', completions:'Completions',
}

const decisions = {
  requested:'Pending', approving:'Approving', declining:'Denying', granted:'Active',
  scopeClosed:'Closed', completed:'Closed', closed:'Closed', declined:'Denied',
  expired:'Expired', revoked:'Revoked', skippedGrant:'Cancelled', exitFailed:'Unconfirmed',
}

export function investigation(events) {
  const resources = new Map()
  const discovered = new Set()
  const scopes = []
  const current = new Map()
  const calls = new Map()
  const latest = events.at(-1)
  function resource(item) {
    if (!resources.has(item.uid)) resources.set(item.uid, {
      item, scopes:[], findings:new Map(), children:[], involved:false,
    })
    return resources.get(item.uid)
  }
  const activity = events.map(event=>{
    const {kind,alias,trace={},request} = event
    const items = trace.items || (trace.target ? [trace.target] : [])
    if (kind==='catalog') {
      for (const item of items) {
        discovered.add(item.uid)
        const node = resource(item)
        const owner = trace.sources?.[item.uid]
        if (owner && owner.uid !== item.uid) {
          node.parent = resource(owner)
          node.parent.involved = node.involved = true
        }
      }
    }
    if (kind==='requested') {
      const scope = {event, items, id:alias, check:trace.check, releases:0}
      scopes.push(scope)
      current.set(alias,scope)
      for (const item of items) {
        const node = resource(item)
        node.involved = true
        node.scopes.push(scope)
      }
    }
    const assigned = current.get(alias)
    const scope = assigned && (!assigned.end || kind==='sample' || request) ? assigned : undefined
    if (kind==='opening' && request) calls.set(request,trace.target)
    const implicit = !items.length && scope?.items.length===1 && kind!=='catalog'
    const target = trace.target || calls.get(request) || (implicit ? scope.items[0] : undefined)
    if (scope && decisions[kind] && !scope.end) {
      scope.state = decisions[kind]
      if (kind==='granted') scope.grant = event
      if (!['Pending','Approving','Denying','Active'].includes(scope.state)) scope.end = event
    }
    if (kind==='released' && scope) scope.releases++
    if (kind==='verified' && target) {
      resource(target).findings.set(alias+'-repair',{trace:{answer:'Verified · '+trace.data.readyReplicas+'/'+trace.data.desired+' ready'}})
    }
    if (kind==='sample' && target) {
      resource(target).findings.set(alias+'-'+scope?.check,event)
    }
    if (kind==='commissioned' || kind==='completed') {
      for (const item of items) resource(item).involved = true
    }
    // A decision applies to the whole request. Each individual provider call
    // belongs only to the UID it actually named, even in a multi-UID grant.
    const affected = items.length ? items : target ? [target] : scope?.items || []
    return {event,scope,target,affected}
  })
  for (const node of resources.values()) {
    if (node.parent) node.parent.children.push(node)
  }
  const nodes = [...resources.values()]
  const roots = nodes.filter(node=>!node.parent).sort((a,b)=>
    Number(b.children.length>0)-Number(a.children.length>0) || Number(b.involved)-Number(a.involved))
  const agents = Object.keys(latest.workers).map(id=>{
    const worker = latest.workers[id]
    const rows = events.filter(event=>event.alias===id)
    const failure = rows.find(event=>['failure','exitFailed'].includes(event.kind))
    const stopping = rows.some(event=>event.kind==='revoking') &&
      ['Pending','Active','Approving','None'].includes(worker.permission)
    const state = failure ? 'Check failed' : stopping ? 'Revoking…' :
      worker.permission==='Pending' ? 'Needs approval' :
      worker.permission==='Active' && worker.repair ? rows.some(e=>e.kind==='applied')?'Verifying':'Applying' :
      worker.permission!=='None' ? worker.permission :
      rows.at(-1)?.kind==='planning' ? 'Planning' :
      rows.at(-1)?.kind==='waiting' ? 'Waiting' : current.has(id) ? 'Evaluating' : 'Discovering'
    const canStop = !stopping && latest.phase==='automatic' &&
      ['None','Pending','Active','Approving'].includes(worker.permission)
    return {id,worker,state,failure,stopping,canStop,scope:current.get(id)}
  })
  return {resources,discovered:discovered.size,roots,scopes,agents,activity,involved:nodes.filter(n=>n.involved).length}
}
