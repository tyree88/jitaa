// Only public workload identities cross the discovery boundary. Status and
// configuration projections are separate tools, each approved on one UID.
export const checks={
  deployment_readiness:{kind:'Deployment',projection:['count','desired']},
  watch_deployment:{kind:'Deployment',projection:['changed']},
  deployment_probe:{kind:'Deployment',projection:['probePort','declaredPort']},
  statefulset_readiness:{kind:'StatefulSet',projection:['count','desired']},
  daemonset_readiness:{kind:'DaemonSet',projection:['count','desired']},
  job_completions:{kind:'Job',projection:['count','desired']},
  pod_readiness:{kind:'Pod',projection:['count','desired']},
  pod_restarts:{kind:'Pod',projection:['restarts']},
}
const kinds=[...new Set(Object.values(checks).map(t=>t.kind))]
const tools=Object.entries(checks).map(([name,{kind,projection}])=>({
  name,description:'Request '+projection.join(', ')+' for one discovered '+kind+'. Pass source and uid from discovery. Requires owner approval.',
  inputSchema:{type:'object',properties:{source:{type:'string'},uid:{type:'string'}},required:['uid'],additionalProperties:false},
}))
export const descriptors=[{
  name:'discover_workloads',description:'List workload identities from current Kubernetes feeds. Use a returned source and UID to request a read.',
  inputSchema:{type:'object',properties:{kind:{type:'string',enum:kinds}},required:['kind'],additionalProperties:false},
},...tools]
export function validDiscovery(args){
  return Object.keys(args).length===1 && kinds.includes(args.kind)
}

export function measurement(tool,data){
  if(tool==='watch_deployment'){
    if(typeof data.changed!=='boolean') throw Error()
    return
  }
  if(tool==='deployment_probe'){
    const {probePort,declaredPort}=data
    if(probePort==='unknown'&&declaredPort==='unknown') return 'No comparable ports'
    if(![probePort,declaredPort].every(n=>Number.isInteger(n)&&n>0&&n<=65535)) throw Error()
    return 'Probe '+probePort+' · declared '+declaredPort
  }
  if(tool==='job_completions'&&data.desired===null){
    if(!Number.isSafeInteger(data.count)||data.count<0) throw Error()
    return data.count+' succeeded · no fixed completion target'
  }
  if(!Object.values(data).every(n=>Number.isSafeInteger(n)&&n>=0)) throw Error()
  if(tool==='job_completions') return data.count+' / '+data.desired+' complete'
  return tool==='pod_restarts'?data.restarts+' restarts':data.count+' / '+data.desired+' ready'
}
