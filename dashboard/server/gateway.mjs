import {createHash,randomBytes,randomUUID} from 'node:crypto'
import {execFile,spawn} from 'node:child_process'
import {isDeepStrictEqual,promisify} from 'node:util'
import {createInterface} from 'node:readline'
import {fileURLToPath} from 'node:url'
import {Server} from '@modelcontextprotocol/sdk/server/index.js'
import {StreamableHTTPServerTransport} from '@modelcontextprotocol/sdk/server/streamableHttp.js'
import {StdioServerTransport} from '@modelcontextprotocol/sdk/server/stdio.js'
import {CallToolRequestSchema,ListToolsRequestSchema} from '@modelcontextprotocol/sdk/types.js'
import {Client} from '@modelcontextprotocol/sdk/client/index.js'
import {StdioClientTransport} from '@modelcontextprotocol/sdk/client/stdio.js'
import {z} from 'zod'
import {checks,descriptors,validDiscovery,measurement} from './gateway-tools.mjs'
import {upstream} from './sources.mjs'

const root=fileURLToPath(new URL('../../',import.meta.url))
const script=name=>fileURLToPath(new URL(name,import.meta.url))
const hash=value=>createHash('sha256').update(value).digest('hex')
const providerName=rule=>rule.address||new URL(rule.provider).host
const deny=()=>({isError:true,content:[{type:'text',text:'Access denied or result withheld'}]})
// Only for a worker whose access still stands. It names no reason and repeats nothing that the tool said.
const failed=call=>({isError:true,content:[{type:'text',text:'Tool failed. Reference: '+call}],
  // Not structured content, because an MCP client checks that against the output schema of the tool.
  _meta:{'jitaa/error':{code:'tool_failed',reference:call}}})
const empty={type:'object',properties:{},additionalProperties:false}
// A machine command belongs to its connection. Never lend its state to a second
// execution, even after the first ends. Reconnecting creates a new client.
const machineOwners=new WeakMap()
const terminal=new Set(['Expired','Revoked','Ended','Denied','Unavailable'])
// How the engine records that an assignment is over.
const endings=new Set(['cancelled','completed','expired','surrendered','revoked'])
const label=t=>t.namespace+'/'+t.name
// The read that a grant is for, in every execution.
export const route=rule=>JSON.stringify([rule.source,rule.tool,rule.kubernetes?rule.input.uid:undefined,rule.digest])
// The same read, also after a change of the tool's definition.
const place=rule=>route({...rule,digest:undefined})
// What a worker asks for on its own channel when it is done. Over HTTP this is the DELETE of the session.
const Close=z.object({method:z.literal('close')})
const response=result=>({structuredContent:result,content:[{type:'text',text:JSON.stringify(result)}]})

function agentEnv(){
  const {PATH,HOME,EA_PLANNER_MODEL,EA_MODEL,EA_GATEWAY_MODELS}=process.env
  return {PATH,HOME,EA_PLANNER_MODEL,EA_MODEL,EA_GATEWAY_MODELS,PYTHONPATH:root+'src:'+root+':'+root+'sdk/python'}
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

// One private process holds every grant of one investigation: the executions of one owner that are open together.
// It decides and the gateway only asks. No provider request blocks its stdin loop, so close can win while a call is
// outstanding. When it is lost, all of those executions end.
function authority(){
  // Both engines fix the workers when an authority is built, so every execution ID exists before the first approval.
  // shortcut: 256 executions, then no new one until all have ended. Raise it when an engine can add a worker.
  const workers=Array.from({length:256},()=>randomUUID())
  const members=new Set()
  const executions=new Map() // Also those that left: a record can still name them.
  const pending=new Map()
  let child,joined=0,ended=false
  function stop(){
    if(ended) return
    ended=true
    for(const settle of pending.values()) settle({ok:false})
    pending.clear()
    child?.stdin.end()
    child?.kill()
    for(const gateway of members) gateway.finish('Unavailable')
  }
  function start(){
    child=spawn('python3',['-B','-u',script('gateway_authority.py')],{
      env:{PATH:process.env.PATH,PYTHONPATH:root+'src:'+root,EPHEMERAL_ENGINE:process.env.EPHEMERAL_ENGINE,EA_HOST:process.env.EA_HOST},stdio:['pipe','pipe','ignore']})
    child.on('error',stop)
    child.on('exit',stop)
    child.stdin.on('error',stop)
    createInterface({input:child.stdout}).on('line',line=>{
      try{
        const {id,records,...reply}=JSON.parse(line)
        // First, so that a decision stands before what the gateway does with it.
        for(const {worker,...record} of records) executions.get(worker)?.decided(record)
        pending.get(id)(reply)
        pending.delete(id)
      }catch{stop()}
    })
    child.stdin.write(JSON.stringify({workers})+'\n')
  }
  return {
    get ended(){return ended},
    get full(){return joined===workers.length},
    execution:worker=>executions.get(worker),
    // The grants that the engine gave under one allowance.
    below:({assignment,recipients})=>assignment&&recipients?[...members].flatMap(g=>[...g.grants.values()]).filter(g=>g.upstream===assignment):[],
    join(gateway){
      members.add(gateway)
      executions.set(workers[joined],gateway)
      return workers[joined++]
    },
    leave(gateway){
      members.delete(gateway)
      if(!members.size) stop()
    },
    // The caller can act on a reply before the records of the next one arrive.
    send(data,then){
      if(ended) return Promise.resolve({ok:false})
      if(!child) start()
      return new Promise(resolve=>{
        const id=randomUUID()
        const timer=setTimeout(stop,5000)
        pending.set(id,reply=>{clearTimeout(timer);then?.(reply);resolve(reply)})
        child.stdin.write(JSON.stringify({...data,id})+'\n')
      })
    },
  }
}

// Nothing here uses this assignment again. Only the engine says that it ended.
function halt(p){
  p.active=false
  p.ending=true
  for(const request of p.requests) request.abort()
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

// A gateway belongs to one owner-created execution. Its worker is the process that the host started, on the channel that
// this process inherited, or whoever holds the registration credential. Never accept caller-supplied routes or handles.
export class Gateway {
  constructor(cfg,record,inventory,syncing,shared=authority(),standing=()=>{}){
    this.standing=standing // The owner's approval of a read for every process of this app, while it lasts.
    this.authority=shared
    this.syncing=syncing
    this.inventory=inventory
    this.remote=new Map()
    this.clients=new Map()
    this.cfg=cfg
    this.grants=new Map()
    this.read=new Map() // What each read here was last approved for, also after its end.
    this.catalog=new Map()
    this.discoveries=0
    this.record=record
    this.execution=shared.join(this)
    this.target=cfg.dynamic?'Connected sources':cfg.address||new URL(cfg.url).host
    this.state=cfg.model?'Loading model':'Waiting for agent'
    this.inFlight=0
    this.calls=0
    this.invoked=0
    this.released=0
    this.stop=new AbortController()
    this.expire(300000)
  }
  launch(task){
    this.task=task
    // Descriptor 3 of the new process is the other end of this channel, and nobody else gets one. So the channel is the
    // worker, and this execution has no key that somebody could copy, show or send again.
    const child=spawn('python3',['-B','-u',script('gateway_agent.py')],{
      env:agentEnv(),stdio:['pipe','ignore','ignore','pipe']})
    const channel=this.channel=child.stdio[3]
    child.stdin.on('error',()=>{})
    child.stdin.end(JSON.stringify([{id:this.cfg.modelId,name:this.cfg.model},task])+'\n')
    // As much as one HTTP request can have. A longer frame, or one without an end, closes the transport.
    this.serve(new StdioServerTransport(channel,channel,{maxBufferSize:32768}))
    this.server.setRequestHandler(Close,async()=>{await this.finish('Ended');return {}})
    let lost // The channel ended before the exit code came.
    const gone=()=>{
      if(this.closed) return
      lost=true
      if(this.state==='Loading model')
        this.problem='Model failed to load. Check the configured GGUF file, SHA-256 and llama-server.'
      this.finish('Unavailable')
    }
    this.server.onclose=gone
    channel.on('error',()=>{}).once('end',gone).once('close',gone).on('data',()=>{
      if(channel.writableLength>16*1024*1024) channel.destroy() // It asks on and reads no reply.
    })
    child.on('error',()=>this.finish('Unavailable'))
    // Not 'close', which waits for every process that still holds a copy of the channel.
    child.once('exit',code=>{
      if(this.closed&&!lost&&this.state!=='Ended') return
      if(code===3) this.problem='No supported read matched the task. Check which connections this agent can find, their workload kinds and MCP tool names.'
      if(code===4) this.problem='No exact match or too many matches. Check which connections this agent can find, or narrow the task.'
      if(code===2) this.problem='A read was refused, so the task stopped. Check the gateway events.'
      if(code===1 && this.state==='Loading model') return gone()
      if(code===1) this.problem??='Could not complete this task. Check the model and gateway events.'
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
  // Only the host sets this, when it starts the process. No name, key, session or message of a client does.
  get supervised(){return !!this.channel}
  get closed(){return this.ending || this.over}
  // The end is final. Until then it can still turn out that the engine did not confirm it.
  get over(){return terminal.has(this.state)}
  view(){
    const p=this.pending
    const open=this.closed?[]:[...this.grants.values()].filter(g=>g.assignment&&!g.outcome)
    const shown=g=>({ending:g.ending,tool:g.rule.tool,target:g.target,uid:g.uid,connection:g.rule.connection,source:g.rule.source,
      assignment:g.assignment,reads:g.reads,deadline:g.deadline})
    return {execution:this.execution,supervised:this.supervised,engineTask:this.engineTask,context:p?.rule.kubernetes?p.rule.provider:undefined,connection:p?.rule.connection??this.cfg.connection,
      remote:p?.rule.remote?{server:p.rule.source,tool:p.rule.tool,inputs:p.rule.inputs,outputs:p.rule.outputs}:undefined,model:this.cfg.model,problem:this.problem,sample:this.sample,sampleAt:this.sampleAt,
      sampleTarget:this.sampleTarget,state:this.state,deadline:p?.deadline??this.deadline,calls:this.calls,
      request:p?.call,requestedTool:p?.rule.tool,requestedSource:p?.rule.source,invoked:this.invoked,released:this.released,inFlight:this.inFlight,
      target:p?.target??this.target,uid:p?.uid,closed:this.closed,
      grants:open.filter(g=>!g.recipients).map(g=>({...shown(g),request:g.call,upstream:g.upstream,passed:!!this.grants.get('delegate/'+g.assignment)?.assignment,inputs:Object.keys(g.rule.input),fields:g.rule.projection})),
      allowances:open.filter(g=>g.recipients).map(g=>({...shown(g),read:g.read,recipients:g.recipients,grants:g.limit})),
      scope:p?[{tool:p.rule.tool,projection:p.rule.projection,inputs:this.cfg.dynamic?undefined:Object.keys(p.rule.input)}]:[]}
  }
  // What the view leaves out: the task text and the input values by request. Only for an owner who asks for them.
  reveal(){
    return {task:this.task,inputs:Object.fromEntries([...this.grants.values()].filter(p=>p.call).map(p=>[p.call,p.rule.input]))}
  }
  emit(operation,detail={}){
    this.record({at:Date.now(),kind:'Gateway',actor:this.cfg.name,target:this.target,
      operation,execution:this.execution,user:this.cfg.about?.user,model:this.cfg.model,modelId:this.cfg.modelId,...detail})
  }
  // One record of the engine, as it wrote it. The time is when it arrived, because the engine has its own clock. A record
  // of a use names the call. The other records have an ID that only the engine knows.
  decided({number,phase,decision,reason,assignment,request,task,upstream,requester}){
    const use=['invoke','release','status','failed'].includes(phase)
    this.record({at:Date.now(),kind:'Engine',actor:this.cfg.name,target:assignment||'No assignment',execution:this.execution,
      operation:phase,result:reason,decision,assignment,task,upstream,requester,number,[use?'call':'engineRequest']:request})
    // Each approval of this execution names its task, or none when the engine has no tasks.
    if(phase==='approve'&&!upstream) this.engineTask=task??null
    // A grant under an allowance can end with that allowance, so without a command to this execution.
    const p=upstream&&this.holding(assignment)
    if(p&&!p.outcome&&endings.has(phase)){
      halt(p)
      this.ended(p,phase)
    }
  }
  expire(ms){
    clearTimeout(this.timer)
    this.deadline=Date.now()+ms
    this.until=performance.now()+ms
    this.timer=setTimeout(()=>this.finish('Expired'),ms).unref()
  }
  holding(assignment){return [...this.grants.values()].find(g=>g.assignment&&g.assignment===assignment)}
  // The time of an assignment that starts now. The execution lasts at least as long.
  begin(p,until){
    const left=until-performance.now()
    Object.assign(p,{active:true,until,deadline:Date.now()+left})
    if(until>this.until) this.expire(left)
    if(this.state==='Connected') this.state='Active'
  }
  // The engine confirmed the end of this one.
  ended(p,outcome){
    p.outcome=outcome
    const now=performance.now()
    const left=[...this.grants.values()].filter(g=>g.active&&g.until>now)
    // The execution lasts as long as the last one that is left. With none left it keeps the time it has.
    if(!this.closed&&left.length) this.expire(Math.max(...left.map(g=>g.until))-now)
    if(this.state==='Active'&&!left.length) this.state='Connected'
    p.note('Assignment ended',{result:outcome})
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
  async finish(state,principal){
    if(this.closed) return this.closing
    this.ending=true
    this.state=state==='Revoked'?'Revoking':'Closing'
    this.stopCalls()
    for(const p of this.grants.values()) this.authority.below(p).forEach(halt)
    this.closing=(async()=>{
      const {ok}=this.asked?await this.authority.send({phase:'close',worker:this.execution,
        outcome:state==='Ended'?'completed':'cancelled'}):{ok:true}
      this.authority.leave(this)
      this.state=ok?state:'Unavailable'
      this.emit(this.state,principal?{principal}:{})
      this.channel?.destroy()
      return ok
    })()
    return this.closing
  }
  // The request that a decision names. Only an execution with one fixed route may leave the name out.
  requested(request){
    if(request===undefined) return this.cfg.dynamic?undefined:this.pending
    return [...this.grants.values()].find(p=>p.call===request)
  }
  async decide(action,request,scope,principal,automatic){
    const by={...(principal&&{principal}),...(automatic&&{result:'Automatic'})}
    if(this.closed) return false
    if(action==='revoke') return await this.finish('Revoked',principal)||{outcome:'unconfirmed'}
    const p=this.requested(request)
    if(action==='reopen'){
      // Only what is over for certain. The agent has to call again, and that is a new request.
      const over=g=>g.ending?g.outcome||!g.assignment:g.active&&performance.now()>=g.until
      if(!p||p.recipients||!this.family(p).every(over)) return false
      for(const [key,g] of this.grants) if(this.family(p).includes(g)) this.grants.delete(key)
      p.note('Can ask again',{...by,assignment:undefined})
      return true
    }
    if(!p||p.ending||!p.active&&performance.now()>=p.until) return false
    if(action==='deny'){
      if(this.state!=='Needs approval'||p!==this.pending) return false
      await this.retire(p,'Denied',principal)
      return true
    }
    if(action!=='approve') return false
    if(!p.active&&!this.current(p.rule)){
      this.problem='The connection or resource changed. Rediscover it in a fresh task.'
      await this.retire(p,'Request ended',principal)
      return false
    }
    let rule=p.rule
    if(rule.remote){
      if(!scope||scope.server!==rule.source||scope.tool!==rule.tool||!scope.trusted) return false
      rule={...rule,input:scope.input,projection:scope.fields}
    }
    if(this.state==='Needs approval'&&p===this.pending){
      this.state='Approving'
      p.note('Approving',by)
    }
    const started=performance.now()
    this.asked=true
    // A repeat goes to the authority too. It returns the first assignment, or refuses a scope that differs.
    p.asked=this.authority.send({phase:'approve',worker:this.execution,request:p.call,route:rule})
    const {ok,assignment,reads,seconds}=await p.asked
    // Also when the request ended meanwhile: what the engine approved then has to end too.
    if(ok&&!p.assignment) Object.assign(p,{rule,assignment,reads})
    if(this.closed||p.ending) return false
    if(!ok){
      if(p===this.pending) this.state='Needs approval'
      p.note('Approval refused',by)
      return false
    }
    if(!p.active){
      const late=performance.now()>=p.until
      if(late||!this.current(rule)||automatic&&!this.covered(p.rule)){
        await this.retire(p,late?'Request expired':'Request ended',principal)
        return false
      }
      const left=seconds*1000-(performance.now()-started)
      // Each assignment has its own deadline, which the authority decides. The execution lasts as long as the last one,
      // so both take it from one reading of the clock.
      this.expire(left)
      Object.assign(p,{active:true,deadline:this.deadline,until:this.until})
      this.read.set(place(rule),rule)
      this.settle(p,'Active')
      p.note('Approved',by)
    }
    return {assignment:p.assignment,deadline:p.deadline}
  }
  // The owner's approval for every process, unless this process had other inputs or fields for the same read. The agent
  // cannot see the inputs, so a change of them is a decision of the owner.
  covered(rule){
    const given=this.standing(rule),last=this.read.get(place(rule))
    if(!last||given&&isDeepStrictEqual(given.input,last.input)&&isDeepStrictEqual(new Set(given.fields),new Set(last.projection))) return given
  }
  // The engine makes one assignment for this process, as after a click. True when the owner approved this read for every
  // process of the app.
  standby(){
    const p=this.pending,given=p&&this.state==='Needs approval'&&this.covered(p.rule)
    if(!given) return false
    this.decide('approve',p.call,{server:p.rule.source,tool:p.rule.tool,trusted:true,input:given.input,fields:given.fields},given.by,true)
    return true
  }
  // A read that goes on under the approval for every process changes its assignment. The owner ends the read, so its
  // next assignment ends too, also while the engine still decides on it, and also when the page still showed an older one.
  family(p){return p.line?[...this.grants.values()].filter(g=>g.line===p.line):[p]}
  async end(assignment,principal){
    const p=this.holding(assignment)??[...this.grants.values()].find(g=>g.line?.includes(assignment))
    if(!p) return
    const ended=await Promise.all(this.family(p).map(g=>this.retire(g,'Request ended',principal)))
    return {assignment,outcome:ended.includes('unconfirmed')?'unconfirmed':ended.find(Boolean)}
  }
  // The owner lets this agent ask for grants of one approved read for other executions. The engine decides whom it can
  // name, how many, how much and until when. A read that came by delegation is not passed on: the new branch would not
  // end with the allowance above it.
  async delegate(assignment,{recipients,grants:limit,reads,seconds},principal){
    const from=this.holding(assignment),key='delegate/'+assignment
    if(this.closed||!from?.active||from.recipients||from.upstream||this.grants.has(key)) return
    const {rule,target,uid}=from,started=performance.now()
    const p=this.entry({rule,target,uid,read:assignment,recipients,limit,reads})
    this.grants.set(key,p) // Before the engine knows it, so that a disconnect of the source finds it.
    p.asked=this.authority.send({phase:'allow',worker:this.execution,assignment,route:rule,recipients,grants:limit,reads,seconds})
    const reply=await p.asked
    if(!reply.ok) this.grants.delete(key)
    else p.assignment=reply.assignment
    if(!reply.ok||this.closed||p.ending) return
    this.begin(p,started+seconds*1000)
    p.note('Delegation allowed',principal?{principal}:{})
    return {assignment:p.assignment,deadline:p.deadline}
  }
  // This agent asks for one of those grants. All agents of the owner share the engine's process, so only a recipient of
  // the allowance and positive whole numbers go there, as they came. The engine decides the rest.
  async pass({allowance,worker,reads,seconds}){
    const p=this.holding(allowance),started=performance.now()
    if(!p?.recipients?.includes(worker)||!p.active||started>=p.until) return
    if(![reads,seconds].every(n=>Number.isSafeInteger(n)&&n>0)) return
    // Not to an execution that the owner does not let read there itself.
    if(!this.authority.execution(worker)?.current(p.rule)) return
    let grant
    await this.authority.send({phase:'delegate',worker:this.execution,assignment:allowance,recipient:worker,reads,seconds},({ok,assignment})=>{
      if(!ok) return
      if(this.authority.execution(worker)?.receive(p,assignment,reads,started+seconds*1000)) grant=assignment
      else this.authority.send({phase:'end',worker,assignment})
    })
    return grant
  }
  // The engine gave this execution a grant under the allowance of another one. It is not taken once this execution or that
  // allowance is ending, or beside the request that this execution made for the same read: that one is the owner's to
  // decide. When the whole other execution ends meanwhile, the grant is taken and ends with the close that is on its way.
  receive(above,assignment,reads,until){
    const {rule,target,uid}=above,key=route(rule),held=this.grants.get(key)
    if(held?.assignment===assignment) return !held.ending
    if(!above.active||this.closed||held) return false
    const p=this.entry({rule,target,uid,upstream:above.assignment,assignment,reads})
    this.grants.set(key,p)
    this.asked=true // The engine holds something of this execution now, so it must hear of its end.
    this.read.set(place(rule),rule)
    this.begin(p,until)
    p.note('Delegated grant')
    return true
  }
  // An assignment that no request of this execution asked for.
  entry(fields){
    const {rule,target}=fields
    const p={...fields,requests:new Set(),gate:{},note:(op,details)=>this.emit(op,{tool:rule.tool,connection:rule.source,
      connectionName:rule.connection,target,assignment:p.assignment,...details})}
    return p
  }
  // The owner removed this source or its listing failed. Ends what waits or is approved on it, and nothing else.
  // Every source has its own client, but all Kubernetes feeds share one and a local server belongs to its source.
  async lose(source,tools){
    if(this.closed) return this.over||this.closing
    const lost=[...this.grants.values()].filter(g=>g.rule.source===source&&(!tools||tools.has(g.rule.tool)))
    const ends=lost.map(p=>this.retire(p,'Request ended'))
    if(!tools){
      this.clients.get(source)?.client.close().catch(()=>{})
      this.clients.delete(source)
    }
    return !(await Promise.all(ends)).includes('unconfirmed')
  }
  // Ends one request, with its assignment if it has one, and keeps the session. The command alone stops every use here,
  // before the first wait, and only the engine's answer says that the assignment ended. The same read then gets no new
  // prompt in this execution. A request that is at the provider is given up at once: its late result is never offered to
  // the engine for release.
  async retire(p,reason,principal,outcome='cancelled'){
    const by=principal?{principal}:{}
    if(p.outcome) return p.outcome
    for(const each of [p,...this.authority.below(p)]) halt(each)
    if(p===this.pending){
      this.settle(p,[...this.grants.values()].some(g=>g.active)?'Active':'Connected')
      p.note(reason,by)
    }
    // The engine can be deciding an approval of it now. Without an answer nobody knows what it approved.
    if(!p.assignment){
      await p.asked
      if(!p.assignment) return p.asked&&this.authority.ended?'unconfirmed':undefined
    }
    p.note('Ending assignment',by)
    const reply=await this.authority.send({phase:'end',worker:this.execution,assignment:p.assignment,outcome})
    if(!reply.ok) p.note('End unconfirmed',by)
    else if(!p.outcome) this.ended(p,reply.outcome)
    return p.outcome??'unconfirmed'
  }
  settle(p,state){
    clearTimeout(p.timer)
    this.pending=undefined
    this.state=state
    p.gate.resolve(!p.ending)
  }
  // One call more on it. The count can be higher than the engine's and never lower.
  take(p){
    p.used=(p.used||0)+1
    p.using=(p.using||0)+1
    return p
  }
  // A read that another one replaced ends when its last call is back.
  async leave(p){
    if(!p?.replaced||p.using||p.ending) return
    await this.retire(p,undefined,undefined,'completed')
    if(p.outcome) this.grants.delete('replaced/'+p.assignment)
  }
  async access(rule,call,note,signal){
    const uid=rule.kubernetes?rule.input.uid:undefined
    const key=route(rule)
    // Serialize distinct approval prompts. Concurrent calls on an identical
    // route share one decision. Previously approved tools can keep running.
    while(this.live(signal)&&this.current(rule)){
      const existing=this.grants.get(key)
      if(existing){
        if(uid && (existing.target!==label(rule.input)||existing.rule.provider!==rule.provider)) return null
        await existing.gate.promise // One that ended stays inactive, and the refusal then names it.
        // The approval for every process also goes on for one that runs longer. What the owner ended stays ended.
        if(this.grants.get(key)!==existing) continue
        // With other inputs or fields it asks the owner, and only when no call is left.
        const left=existing.used<existing.reads&&(!this.covered(rule)||existing.until-performance.now()>60000)
        if(!existing.active||existing.upstream||left||!this.standing(rule)) return this.take(existing)
      }
      if(this.pending){
        await this.pending.gate.promise
        continue
      }
      if(!existing&&this.grants.size>=24) return null // The next assignment of a read takes the place of the last one.
      const ms=Math.min(45000,this.until-performance.now())
      const p={rule,call,uid,note:(op,details)=>note(op,{request:call,assignment:p.assignment,...details}),requests:new Set(),gate:Promise.withResolvers(),target:uid?label(rule.input):rule.remote?providerName(rule):this.target,
        deadline:Date.now()+ms,until:performance.now()+ms,
        timer:setTimeout(()=>this.retire(p,'Request expired'),ms).unref()}
      if(existing){
        // Only now, with no wait since the check above, so that an end in the meantime holds.
        this.grants.set('replaced/'+existing.assignment,existing)
        existing.replaced=true
        p.line=existing.line??=[]
        p.line.push(existing.assignment)
        if(p.line.length>50) p.line.shift()
      }
      this.pending=p
      this.grants.set(key,p)
      this.state='Needs approval'
      if(!this.standby()) p.note('Waiting for approval')
      await p.gate.promise
      this.leave(existing)
      return this.take(p)
    }
  }
  // Asked before the owner, before the provider and before the release, of a direct, a repeated and a delegated read.
  current(rule){
    if(!rule.source) return true
    const feed=this.inventory().find(s=>s.id===rule.source)
    if(!feed||feed.revision!==rule.revision||feed.verified&&!this.supervised) return false
    if(rule.remote||rule.fixed) return feed.type==='mcp' && feed.url===rule.provider && feed.address===rule.address &&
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
        matches.push({...item,revision:feed.revision,source:feed.id,connection:feed.name,cluster:feed.cluster,context:feed.context})
      }
      note('Discovered',{connection:feed.id,target:feed.name,provider:feed.cluster,resource:args.kind,
        count:matches.length-count,fields:'source, cluster, kind, namespace, name, uid'})
    }
    this.catalog.set(args.kind,matches)
    return response({workloads:matches.map(({context,revision,...item})=>item)})
  }
  tools(){
    if(this.closed) return []
    if(!this.cfg.dynamic) return [{name:this.cfg.tool,
      description:'Read '+this.cfg.fields.join(', ')+' for the owner-selected '+this.target+'. No arguments.',
      inputSchema:empty},...this.passing()]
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
        const rule={tool:t.name,provider:s.url,revision:s.revision,address:s.address,source:s.id,connection:s.name,digest:t.digest,
          remote:true,input:{},projection:[],inputs:t.inputs,outputs:t.outputs}
        this.remote.set(name,rule)
        tools.push({name,title:t.name,description:s.name+' · '+t.name+' · Owner supplies fixed inputs and allowed output fields at approval.',
          inputSchema:empty,annotations:{title:s.name,readOnlyHint:true,destructiveHint:false}})
        count++
      }
      this.emit('Discovered',{connection:s.id,target:s.name,resource:'MCP read tools',count})
    }
    return [...tools,...this.passing()]
  }
  // The one tool that is no read. It is there while the owner allows this agent to pass a read on.
  passing(){
    const open=[...this.grants.values()].filter(p=>p.recipients&&p.active&&performance.now()<p.until)
    if(!open.length) return []
    return [{name:'delegate_read',title:'Delegate read',annotations:{title:'Gateway',readOnlyHint:false,destructiveHint:false},
      description:'Ask for a grant of a read for another agent. '+open.map(p=>p.assignment+': '+p.rule.tool+' on '+(p.rule.connection??p.target)).join('. '),
      inputSchema:{type:'object',additionalProperties:false,required:['allowance','worker','reads','seconds'],properties:{
        allowance:{type:'string',enum:open.map(p=>p.assignment)},
        worker:{type:'string',enum:[...new Set(open.flatMap(p=>p.recipients))]},
        reads:{type:'integer',minimum:1},seconds:{type:'integer',minimum:1}}}}]
  }
  // A listed HTTP tool never requested can ask for its first approval after a retry, at the source's revision.
  // A grant, pending, approved or ended, keeps the revision it was made with, so a later source change refuses it.
  first(rule){
    if(!rule.address){
      const from=this.grants.get(route(rule))?.rule??this.inventory().find(s=>s.id===rule.source)
      if(from) rule.revision=from.revision
    }
    return rule
  }
  route(name,args){
    if(!this.cfg.dynamic) return name===this.cfg.tool&&!Object.keys(args).length?
      this.first({tool:name,provider:this.cfg.url,revision:this.cfg.revision,address:this.cfg.address,projection:this.cfg.fields,input:this.cfg.input,
        fixed:true,source:this.cfg.server,connection:this.cfg.connection,digest:this.cfg.digest}):null
    if(this.remote.has(name)&&!Object.keys(args).length) return this.first({...this.remote.get(name)})
    if(!Object.hasOwn(checks,name)||Object.keys(args).some(k=>k!=='uid'&&k!=='source')) return
    const spec=checks[name]
    const matches=this.catalog.get(spec.kind)?.filter(t=>t.uid===args.uid &&
      (args.source===undefined||t.source===args.source))
    if(matches?.length!==1) return
    const {source,connection,cluster,revision,...input}=matches[0]
    return {source,connection,revision,provider:cluster,tool:name,projection:spec.projection,input,kubernetes:true}
  }
  async connect(rule){
    // The source owns this session. Revoking an execution cancels its calls
    // without closing another execution's approved route to the same source.
    if(rule.address){
      const feed=this.inventory().find(s=>s.id===rule.source&&s.url===rule.provider)
      if(!feed?.client || !this.current(rule)) throw Error('Disconnected')
      const owner=machineOwners.get(feed.client)
      if(owner && owner!==this.execution) throw Error('This connection requires a separate session')
      machineOwners.set(feed.client,this.execution)
      return feed.client
    }
    const signal=this.stop.signal
    const key=rule.kubernetes?'k8s':rule.source
    if(!this.clients.has(key)){
      const transport=rule.kubernetes?
        new StdioClientTransport({command:process.execPath,args:[script('gateway-mcp.mjs')],stderr:'ignore',
          env:process.env.KUBECONFIG?{KUBECONFIG:process.env.KUBECONFIG}:{}}):
        upstream(rule.provider,signal,this.inventory().find(s=>s.id===rule.source)?.token)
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
  // The authority compares the worker and the whole route with the approval, at the call and again at the release.
  async ask(phase,{assignment,rule},call){
    return (await this.authority.send({phase,worker:this.execution,assignment,route:rule,call})).ok
  }
  async call({name,arguments:args={},task},extra){
    const call=randomUUID()
    const discover=this.cfg.dynamic && name==='discover_workloads'
    const passing=name==='delegate_read'
    const rule=this.route(name,args)
    // A name that nobody offers is text of the worker.
    const tool=rule?.tool||this.remote.get(name)?.tool||
      (discover||passing||name===this.cfg.tool||Object.hasOwn(checks,name)?name:'Unrecognized tool')
    const started=performance.now()
    const signal=AbortSignal.any([this.stop.signal,extra.signal])
    const target=rule?.kubernetes?{target:label(rule.input),uid:rule.input.uid,resource:rule.input.kind,
      provider:rule.provider,connection:rule.source,connectionName:rule.connection}:
      (rule?.remote||rule?.fixed)?{target:rule.connection,connection:rule.source,provider:providerName(rule)}:{}
    let grant,admitted=false,settled=false,outcome='Blocked',result,sample
    // The clock of the authority can stop while the machine sleeps, so the deadline is checked on this one too.
    const allowed=()=>this.live(signal)&&performance.now()<grant.until&&this.current(rule)&&this.current(grant.rule)
    const note=(op,details)=>this.emit(op,{tool,call,request:grant?.call,assignment:grant?.assignment,...target,...details})
    const blocked=(!rule&&!discover&&!passing)||task||!this.live(signal)||this.inFlight>=4||rule&&!this.current(rule)
    this.calls++
    if(!blocked) this.inFlight++
    note('Requested')
    if(blocked){
      note('Blocked')
      return deny()
    }
    if(passing){
      const given=await this.pass(args)
      this.inFlight--
      note(given?'Delegated':'Blocked',{assignment:this.holding(args.allowance)?.assignment})
      return given?response({grant:given}):deny()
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
    try{
      grant=await this.access(rule,call,note,signal)
      if(!grant?.active||!allowed()) return deny()
      const client=await this.connect(grant.rule)
      if(!allowed()) return deny()
      admitted=await this.ask('invoke',grant,call)
      if(!admitted||!grant.active||!allowed()) return deny()
      const {input,projection}=grant.rule
      this.invoked++
      note('Invoked',{fields:projection.join(', '),provider:rule.kubernetes?rule.provider:providerName(rule),
        argumentNames:Object.keys(input).join(', ')||'None'})
      // One for each request and only until it returns. On a shared one the MCP client would cancel finished requests too.
      const request=new AbortController()
      grant.requests.add(request)
      const reply=await client.callTool({name:tool,arguments:input},undefined,
        {signal:AbortSignal.any([signal,request.signal]),timeout:20000}).finally(()=>grant.requests.delete(request))
      note('Provider answered',{result:reply.isError?'Error':'OK'})
      result=project(grant.rule,reply)
      if(rule.kubernetes) sample=measurement(tool,result)
      if(!allowed()) return deny()
      const released=await this.ask('release',grant,call)
      settled=true
      if(!released||!grant.active||!allowed()) return deny()
      this.released++
      if(sample){
        this.sample=sample
        this.sampleTarget=rule.connection+' · '+target.target
        this.sampleAt=Date.now()
      }
      outcome='Released'
      return response(result)
    }catch{
      // The engine has the last word on the access, so an end that only it knows wins.
      const stands=grant?.active&&allowed()&&await this.ask('status',grant,call)&&grant.active&&allowed()
      outcome=this.closed||grant?.ending?'Blocked':'Failed'
      return stands?failed(call):deny()
    }finally{
      this.inFlight--
      if(grant){
        grant.using--
        this.leave(grant)
      }
      if(admitted&&!settled&&!this.closed) this.ask('fail',grant,call)
      if(outcome==='Blocked'&&admitted) outcome='Withheld'
      note(outcome,{duration:Math.round(performance.now()-started),
        ...(outcome==='Released'?{fields:grant.rule.projection.join(', '),measurement:sample}:{})})
    }
  }
  serve(transport){
    this.server=new Server({name:'Ephemeral Agents gateway',version:'0.1.0'},{capabilities:{tools:{}}})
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
    return this.server.connect(transport)
  }
  async http(req,res,body,reply){
    if(!this.transport){
      if(this.closed||body?.method!=='initialize'||req.headers['mcp-session-id']) return reply(403)
      this.transport=new StreamableHTTPServerTransport({sessionIdGenerator:()=>randomUUID(),enableJsonResponse:true,
        onsessionclosed:()=>this.finish('Ended')})
      await this.serve(this.transport)
    }else if(!this.transport.sessionId || req.headers['mcp-session-id']!==this.transport.sessionId ||
        body?.method==='initialize') return reply(403)
    return this.transport.handleRequest(req,res,body)
  }
  dispose(){
    this.state='Ended'
    this.record=()=>{}
    this.stopCalls()
    if(this.asked) this.authority.send({phase:'close',worker:this.execution,outcome:'cancelled'})
    this.authority.leave(this)
    this.channel?.destroy()
    this.server?.close().catch(()=>{})
  }
}
