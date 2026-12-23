import {createHash,randomBytes,randomUUID} from 'node:crypto'
import {execFile,spawn} from 'node:child_process'
import {promisify} from 'node:util'
import {createInterface} from 'node:readline'
import {fileURLToPath} from 'node:url'
import {Server} from '@modelcontextprotocol/sdk/server/index.js'
import {StreamableHTTPServerTransport} from '@modelcontextprotocol/sdk/server/streamableHttp.js'
import {CallToolRequestSchema,ListToolsRequestSchema} from '@modelcontextprotocol/sdk/types.js'
import {Client} from '@modelcontextprotocol/sdk/client/index.js'
import {StdioClientTransport} from '@modelcontextprotocol/sdk/client/stdio.js'
import {checks,descriptors,validDiscovery,measurement} from './gateway-tools.mjs'
import {upstream} from './sources.mjs'

const root=fileURLToPath(new URL('../../../',import.meta.url))
const script=name=>fileURLToPath(new URL(name,import.meta.url))
const hash=value=>createHash('sha256').update(value).digest('hex')
const providerName=rule=>rule.address||new URL(rule.provider).host
const deny=()=>({isError:true,content:[{type:'text',text:'Access denied or result withheld'}]})
const empty={type:'object',properties:{},additionalProperties:false}
const terminal=new Set(['Expired','Revoked','Ended','Denied','Unavailable'])
const label=t=>t.namespace+'/'+t.name
const response=result=>({structuredContent:result,content:[{type:'text',text:JSON.stringify(result)}]})

function agentEnv(){
  const {PATH,HOME,EA_PLANNER_MODEL,EA_MODEL,EA_GATEWAY_MODELS}=process.env
  return {PATH,HOME,EA_PLANNER_MODEL,EA_MODEL,EA_GATEWAY_MODELS,PYTHONPATH:root+':'+root+'sdk/python'}
}

export async function localModels(){
  const {stdout}=await promisify(execFile)('python3',['-B',script('local_models.py')],{
    env:agentEnv(),timeout:7000,maxBuffer:32768})
  return JSON.parse(stdout)
}

export async function selectModel(id){
  if(typeof id!=='string'||!/^[0-9a-f]{64}$/.test(id)) return
  const available=await localModels()
  if(available.runner) return available.models.find(m=>m.id===id)
}

// A private process owns the Authority and assignment handles. No provider
// request blocks its stdin loop, so close can win while a call is outstanding.
function authority(worker,rules,onLoss){
  const child=spawn('python3',['-B','-u',script('gateway_authority.py')],{
    env:{PATH:process.env.PATH,PYTHONPATH:root,EPHEMERAL_ENGINE:process.env.EPHEMERAL_ENGINE,EA_HOST:process.env.EA_HOST},stdio:['pipe','pipe','ignore']})
  const pending=new Map()
  let stopped=false
  function stop(){
    if(stopped) return
    stopped=true
    for(const item of pending.values()) item(false)
    pending.clear()
    child.stdin.end()
    child.kill()
    onLoss()
  }
  child.on('error',stop)
  child.on('exit',stop)
  child.stdin.on('error',stop)
  createInterface({input:child.stdout}).on('line',line=>{
    try{
      const {id,ok}=JSON.parse(line)
      pending.get(id)(ok===true)
      pending.delete(id)
    }catch{stop()}
  })
  function send(data,id=randomUUID()){
    if(stopped) return Promise.resolve(false)
    return new Promise(resolve=>{
      const timer=setTimeout(stop,5000)
      pending.set(id,ok=>{clearTimeout(timer);resolve(ok)})
      child.stdin.write(JSON.stringify({...data,id})+'\n')
    })
  }
  const ready=send({worker,routes:rules},'ready')
  return {ready,send,stop}
}

function project(rule,reply){
  const data=reply.structuredContent
  if(reply.isError||!data||typeof data!=='object'||Array.isArray(data)) throw Error()
  const result={}
  for(const field of rule.projection){
    if(!Object.hasOwn(data,field)) throw Error()
    const value=data[field]
    if(rule.kubernetes&&rule.tool==='job_completions'&&field==='desired'&&value===null){
      result[field]=null
      continue
    }
    if(typeof value==='string'?value.length>2048:typeof value!=='boolean'&&!Number.isFinite(value)) throw Error()
    result[field]=value
  }
  return result
}

// A gateway belongs to one owner-created execution. Only the registration
// credential reaches the client. Never accept caller-supplied routes or handles.
export class Gateway {
  constructor(cfg,record,inventory,syncing){
    this.syncing=syncing
    this.inventory=inventory
    this.remote=new Map()
    this.clients=new Map()
    this.cfg=cfg
    this.grants=new Map()
    this.catalog=new Map()
    this.discoveries=0
    this.record=record
    this.execution=randomUUID()
    this.target=cfg.dynamic?'Connected sources':cfg.address||new URL(cfg.url).host
    this.state=cfg.model?'Loading model':'Waiting for agent'
    this.inFlight=0
    this.calls=0
    this.invoked=0
    this.released=0
    this.stop=new AbortController()
    this.expire(300000)
  }
  launch(origin,key,task){
    this.task=task
    const child=spawn('python3',['-B','-u',script('gateway_agent.py')],{
      env:agentEnv(),stdio:['pipe','ignore','ignore']})
    child.stdin.on('error',()=>{})
    child.stdin.end(JSON.stringify([origin+'/ops/mcp',key,{id:this.cfg.modelId,name:this.cfg.model},task])+'\n')
    child.on('error',()=>this.finish('Unavailable'))
    child.once('close',code=>{
      if(this.closed&&this.state!=='Ended') return
      if(code===3) this.problem='No supported read matched the task. Check the synced workload kinds and MCP tool names.'
      if(code===4) this.problem='No exact match or too many matches. Check the connected sources or narrow the task.'
      if(code===1 && this.state==='Loading model'){
        this.problem='Model failed to load. Check the configured GGUF file, SHA-256 and llama-server.'
      }else if(code===1) this.problem='Could not complete this task. Check the model and gateway events.'
      if(this.closed && this.problem) this.emit('Task incomplete')
      else if(!this.closed) this.finish(code===0?'Ended':'Unavailable')
    })
    this.emit('Starting agent')
  }
  issue(){
    const key='ea_mcp_'+randomBytes(32).toString('hex')
    this.digest=hash(key)
    return key
  }
  matches(key){return this.digest===hash(key)}
  get closed(){return this.ending || terminal.has(this.state)}
  view(){
    const p=this.pending
    return {execution:this.execution,task:this.task,context:p?.rule.kubernetes?p.rule.provider:undefined,connection:p?.rule.connection??this.cfg.connection,
      remote:p?.rule.remote?{server:p.rule.source,tool:p.rule.tool,inputs:p.rule.inputs,outputs:p.rule.outputs}:undefined,model:this.cfg.model,problem:this.problem,sample:this.sample,sampleAt:this.sampleAt,
      sampleTarget:this.sampleTarget,state:this.state,deadline:p?.deadline??this.deadline,calls:this.calls,
      request:p?.call,requestedTool:p?.rule.tool,invoked:this.invoked,released:this.released,inFlight:this.inFlight,
      target:p?.target??this.target,uid:p?.uid,closed:this.closed,
      grants:this.closed?[]:[...this.grants.values()].filter(g=>g.active).map(g=>({tool:g.rule.tool,target:g.target,uid:g.uid,connection:g.rule.connection,source:g.rule.source})),
      scope:p?[{tool:p.rule.tool,projection:p.rule.projection,input:this.cfg.dynamic?undefined:p.rule.input}]:[]}
  }
  emit(operation,detail={}){
    this.record({at:Date.now(),kind:'Gateway',actor:this.cfg.name,target:this.target,
      operation,execution:this.execution,model:this.cfg.model,modelId:this.cfg.modelId,...detail})
  }
  expire(ms){
    clearTimeout(this.timer)
    this.deadline=Date.now()+ms
    this.until=performance.now()+ms
    this.timer=setTimeout(()=>this.finish('Expired'),ms).unref()
  }
  stopCalls(){
    clearTimeout(this.timer)
    this.deadline=undefined
    this.stop.abort()
    this.pending?.gate.resolve(false)
    clearTimeout(this.pending?.timer)
    for(const {client} of this.clients.values()) client.close().catch(()=>{})
    this.pending=undefined
  }
  async finish(state){
    if(this.closed) return this.closing
    this.ending=true
    this.state=state==='Revoked'?'Revoking':'Closing'
    this.stopCalls()
    this.closing=(async()=>{
      const outcomes=await Promise.all([...this.grants.values()].map(async g=>{
        if(!g.auth) return true
        const ok=await g.auth.send({phase:'close',outcome:state==='Ended'?'completed':'cancelled'})
        g.auth.stop()
        return ok
      }))
      const ok=outcomes.every(Boolean)
      this.state=ok?state:'Unavailable'
      this.emit(this.state)
      return ok
    })()
    return this.closing
  }
  async decide(action,request,scope){
    if(this.closed) return false
    if(action==='revoke') return this.finish('Revoked')
    const p=this.pending
    if(this.state!=='Needs approval'||!p||performance.now()>=p.until||
        (this.cfg.dynamic && request!==p.call)) return false
    if(action==='deny') return this.finish('Denied')
    if(action!=='approve') return false
    if(!this.current(p.rule)){
      this.problem='The connection or resource changed. Rediscover it in a fresh task.'
      await this.finish('Unavailable')
      return false
    }
    if(p.rule.remote){
      if(!scope||scope.server!==p.rule.source||scope.tool!==p.rule.tool||!scope.trusted) return false
      p.rule.input=scope.input
      p.rule.projection=scope.fields
    }
    this.state='Approving'
    p.note('Approving')
    const started=performance.now()
    p.auth=authority(this.execution,[p.rule],()=>{if(!this.closed) this.finish('Unavailable')})
    if(!await p.auth.ready||this.closed||performance.now()>=p.until) return false
    if(!this.current(p.rule)){
      await this.finish('Unavailable')
      return false
    }
    clearTimeout(p.timer)
    p.active=true
    this.pending=undefined
    this.state='Active'
    // Subsequent approvals never renew the first grant's deadline.
    if(!this.started){
      this.started=true
      this.expire(Math.max(0,300000-(performance.now()-started)))
    }
    p.note('Approved')
    p.gate.resolve(true)
    return true
  }
  async access(rule,call,note,signal){
    const uid=rule.kubernetes?rule.input.uid:undefined
    const key=JSON.stringify([rule.source,rule.tool,uid,rule.digest])
    // Serialize distinct approval prompts. Concurrent calls on an identical
    // route share one decision. Previously approved tools can keep running.
    while(this.live(signal)&&this.current(rule)){
      const existing=this.grants.get(key)
      if(existing){
        if(uid && (existing.target!==label(rule.input)||existing.rule.provider!==rule.provider)) return null
        return await existing.gate.promise?existing:null
      }
      if(this.pending){
        if(!await this.pending.gate.promise) return null
        continue
      }
      if(this.grants.size>=24) return null
      const ms=Math.min(45000,this.until-performance.now())
      const p={rule,call,note,uid,gate:Promise.withResolvers(),target:uid?label(rule.input):rule.remote?providerName(rule):this.target,
        deadline:Date.now()+ms,until:performance.now()+ms,
        timer:setTimeout(()=>this.finish('Expired'),ms).unref()}
      this.pending=p
      this.grants.set(key,p)
      this.state='Needs approval'
      note('Waiting for approval')
      return await p.gate.promise?p:null
    }
  }
  uses(source){
    return [...this.grants.values()].some(g=>g.rule.source===source)
  }
  current(rule){
    if(!rule.source) return true
    const feed=this.inventory().find(s=>s.id===rule.source)
    if(!feed) return false
    if(rule.remote||rule.fixed) return feed.type==='mcp' && feed.url===rule.provider &&
      feed.items.some(t=>t.name===rule.tool && t.detail==='Read-only hint' && t.digest===rule.digest)
    return feed.type==='k8s' && feed.context===rule.input.context && feed.cluster===rule.provider &&
      feed.items.some(t=>['uid','name','namespace','kind'].every(k=>t[k]===rule.input[k]))
  }
  discover(args,signal,note){
    if(!validDiscovery(args)||!this.live(signal)||this.discoveries>=10) return deny()
    this.discoveries++
    const matches=[]
    for(const feed of this.inventory()){
      if(feed.type!=='k8s') continue
      const count=matches.length
      for(const item of feed.items){
        // An overlapping watch is still a distinct, independently revocable route.
        if(item.kind!==args.kind) continue
        matches.push({...item,source:feed.id,connection:feed.name,cluster:feed.cluster,context:feed.context})
      }
      note('Discovered',{connection:feed.id,target:feed.name,provider:feed.cluster,resource:args.kind,
        count:matches.length-count,fields:'source, cluster, kind, namespace, name, uid'})
    }
    this.catalog.set(args.kind,matches)
    return response({workloads:matches.map(({context,...item})=>item)})
  }
  tools(){
    if(this.closed) return []
    if(!this.cfg.dynamic) return [{name:this.cfg.tool,
      description:'Read '+this.cfg.fields.join(', ')+' for the owner-selected '+this.target+'. No arguments.',
      inputSchema:empty}]
    const available=this.inventory()
    const kinds=new Set(available.filter(s=>s.type==='k8s').flatMap(s=>s.items.map(t=>t.kind)))
    const tools=descriptors.filter(t=>t.name==='discover_workloads'||kinds.has(checks[t.name].kind))
    const connections=available.filter(s=>s.type==='k8s').map(({id,name,cluster,context})=>({
      id,name,cluster,contextGroup:hash(context),
    }))
    tools[0]={...tools[0],_meta:{connections}}
    this.remote.clear()
    for(const s of available){
      if(s.type!=='mcp') continue
      let count=0
      for(const t of s.items){
        if(t.detail!=='Read-only hint'||!/^[-.\w]{1,128}$/.test(t.name)) continue
        // Stable connection-qualified names keep same-named upstream tools separate.
        const name='mcp_'+hash(JSON.stringify([s.id,t.name,t.digest])).slice(0,20)
        const rule={tool:t.name,provider:s.url,address:s.address,source:s.id,connection:s.name,digest:t.digest,
          remote:true,input:{},projection:[],inputs:t.inputs,outputs:t.outputs}
        this.remote.set(name,rule)
        tools.push({name,title:t.name,description:s.name+' · '+t.name+' · Owner supplies fixed inputs and allowed output fields at approval.',
          inputSchema:empty,annotations:{title:s.name,readOnlyHint:true,destructiveHint:false}})
        count++
      }
      this.emit('Discovered',{connection:s.id,target:s.name,resource:'MCP read tools',count})
    }
    return tools
  }
  route(name,args){
    if(!this.cfg.dynamic) return name===this.cfg.tool&&!Object.keys(args).length?
      {tool:name,provider:this.cfg.url,address:this.cfg.address,projection:this.cfg.fields,input:this.cfg.input,
        fixed:true,source:this.cfg.server,connection:this.cfg.connection,digest:this.cfg.digest}:null
    if(this.remote.has(name)&&!Object.keys(args).length) return {...this.remote.get(name)}
    if(!Object.hasOwn(checks,name)||Object.keys(args).some(k=>k!=='uid'&&k!=='source')) return
    const spec=checks[name]
    const matches=this.catalog.get(spec.kind)?.filter(t=>t.uid===args.uid &&
      (args.source===undefined||t.source===args.source))
    if(matches?.length!==1) return
    const {source,connection,cluster,...input}=matches[0]
    return {source,connection,provider:cluster,tool:name,projection:spec.projection,input,kubernetes:true}
  }
  async connect(rule){
    // The source owns this session. Revoking an execution cancels its calls
    // without closing another execution's approved route to the same source.
    if(rule.address){
      const feed=this.inventory().find(s=>s.id===rule.source&&s.url===rule.provider)
      if(!feed?.client) throw Error('Disconnected')
      return feed.client
    }
    const signal=this.stop.signal
    const key=rule.kubernetes?'k8s':rule.source
    if(!this.clients.has(key)){
      const transport=rule.kubernetes?
        new StdioClientTransport({command:process.execPath,args:[script('gateway-mcp.mjs')],stderr:'ignore',
          env:process.env.KUBECONFIG?{KUBECONFIG:process.env.KUBECONFIG}:{}}):
        upstream(rule.provider,signal)
      const client=new Client({name:'Ephemeral Agents gateway',version:'0.1.0'})
      const ready=client.connect(transport,{signal,timeout:10000})
      this.clients.set(key,{client,ready})
    }
    const {client,ready}=this.clients.get(key)
    await ready
    return client
  }
  live(signal){
    return !this.closed && !['Waiting for agent','Loading model'].includes(this.state)
      && !signal.aborted && performance.now()<this.until
  }
  async call({name,arguments:args={},task},extra){
    const call=randomUUID()
    const discover=this.cfg.dynamic && name==='discover_workloads'
    const rule=this.route(name,args)
    const tool=rule?.tool||(/^[-.\w]{1,128}$/.test(name)?name:'Unrecognized tool')
    const started=performance.now()
    const signal=AbortSignal.any([this.stop.signal,extra.signal])
    const target=rule?.kubernetes?{target:label(rule.input),uid:rule.input.uid,resource:rule.input.kind,
      provider:rule.provider,connection:rule.source,connectionName:rule.connection}:
      (rule?.remote||rule?.fixed)?{target:rule.connection,connection:rule.source,provider:providerName(rule)}:{}
    const note=(op,details)=>this.emit(op,{tool,call,...target,...details})
    const blocked=(!rule&&!discover)||task||!this.live(signal)||this.inFlight>=4||rule&&!this.current(rule)
    this.calls++
    if(!blocked) this.inFlight++
    note('Requested')
    if(blocked){
      note('Blocked')
      return deny()
    }
    if(discover){
      const pending=this.syncing?.()
      if(pending) await pending.catch(()=>{})
      const result=this.discover(args,signal,note)
      this.inFlight--
      if(result.isError) note('Blocked')
      else note('Discovery complete',{resource:args.kind,count:result.structuredContent.workloads.length})
      return result
    }
    let auth,grant,admitted=false,settled=false,outcome='Blocked',result,sample
    try{
      grant=await this.access(rule,call,note,signal)
      const allowed=()=>this.live(signal)&&this.current(rule)
      if(!grant||!allowed()) return deny()
      auth=grant.auth
      const client=await this.connect(grant.rule)
      if(!allowed()) return deny()
      admitted=await auth.send({phase:'invoke',tool,call})
      if(!admitted||!allowed()) return deny()
      const {input,projection}=grant.rule
      this.invoked++
      note('Invoked',{fields:projection.join(', '),provider:rule.kubernetes?rule.provider:providerName(rule),
        argumentNames:Object.keys(input).join(', ')||'None'})
      const reply=await client.callTool({name:tool,arguments:input},undefined,{signal,timeout:20000})
      result=project(grant.rule,reply)
      if(rule.kubernetes) sample=measurement(tool,result)
      if(!allowed()) return deny()
      const released=await auth.send({phase:'release',tool,call})
      settled=true
      if(!released||!allowed()) return deny()
      this.released++
      if(sample){
        this.sample=sample
        this.sampleTarget=rule.connection+' · '+target.target
        this.sampleAt=Date.now()
      }
      outcome='Released'
      return response(result)
    }catch{
      outcome=this.closed?'Blocked':'Failed'
      return deny()
    }finally{
      this.inFlight--
      if(admitted&&!settled&&!this.closed) auth.send({phase:'fail',tool,call})
      if(outcome==='Blocked'&&admitted) outcome='Withheld'
      note(outcome,{duration:Math.round(performance.now()-started),
        ...(outcome==='Released'?{fields:grant.rule.projection.join(', '),measurement:sample}:{})})
    }
  }
  async http(req,res,body,reply){
    if(!this.transport){
      if(this.closed||body?.method!=='initialize'||req.headers['mcp-session-id']) return reply(403)
      this.server=new Server({name:'Ephemeral Agents gateway',version:'0.1.0'},{capabilities:{tools:{}}})
      this.transport=new StreamableHTTPServerTransport({sessionIdGenerator:()=>randomUUID(),enableJsonResponse:true,
        onsessionclosed:()=>this.finish('Ended')})
      this.server.oninitialized=()=>{
        if(this.state!=='Waiting for agent' && this.state!=='Loading model') return
        this.state='Connected'
        this.emit('Connected')
      }
      this.server.setRequestHandler(ListToolsRequestSchema,async()=>{
        const pending=this.cfg.dynamic&&this.syncing?.()
        if(pending) await pending.catch(()=>{})
        this.emit('tools/list')
        return {tools:this.tools().map(t=>({...t,annotations:t.annotations||{readOnlyHint:true,destructiveHint:false}}))}
      })
      this.server.setRequestHandler(CallToolRequestSchema,(req,extra)=>this.call(req.params,extra))
      await this.server.connect(this.transport)
    }else if(!this.transport.sessionId || req.headers['mcp-session-id']!==this.transport.sessionId ||
        body?.method==='initialize') return reply(403)
    return this.transport.handleRequest(req,res,body)
  }
  dispose(){
    this.state='Ended'
    this.record=()=>{}
    this.stopCalls()
    for(const g of this.grants.values()) g.auth?.stop()
    this.server?.close().catch(()=>{})
  }
}
