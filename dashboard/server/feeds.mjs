import {Gateway,localModels,route,selectModel} from './gateway.mjs'
import {DatabaseSync} from 'node:sqlite'
import {randomBytes,createHash} from 'node:crypto'
import {spawn,execFile} from 'node:child_process'
import {promisify} from 'node:util'
import {setTimeout as delay} from 'node:timers/promises'
import {fileURLToPath} from 'node:url'
import {createInterface} from 'node:readline'
import {mkdirSync,chmodSync,readFileSync} from 'node:fs'
import {homedir} from 'node:os'
import {delimiter,dirname} from 'node:path'
import {z} from 'zod'
import {Client} from '@modelcontextprotocol/sdk/client/index.js'
import {history as recorded} from './history.mjs'
import {about} from './about.mjs'
import {machine} from './machine.mjs'
import {dashboardURL,directory,exposed,listMcpTools} from './sources.mjs'
import {receive} from './telemetry.mjs'
import {sampleAgent,samplePath} from './sample.mjs'

const observer=fileURLToPath(new URL('./observe.py',import.meta.url))
const digest=value=>createHash('sha256').update(value).digest('hex')
const key=()=>randomBytes(32).toString('hex')
const lab=fileURLToPath(new URL('../../.scratch/operations/kubeconfig',import.meta.url))
// The provider reads the kubeconfig again on each call, so a context can get another server under the same name.
// shortcut: any edit of the files counts, also one that leaves this context alone. Compare its entry when that gets in the way.
export const binding=context=>digest(JSON.stringify(
  (context==='lab'?[lab]:(process.env.KUBECONFIG??'~/.kube/config').split(delimiter)).map(file=>{
    try{return readFileSync(file.replace(/^~(?=\/)/,homedir()),'utf8')}catch{return null}
  })))
// The same until a check sees other contents, and never again after that. A change back must not bring an approval back.
const revisions=new Map()
export function revision(context){
  const now=binding(context)
  if(revisions.get(context)?.now!==now) revisions.set(context,{now,id:crypto.randomUUID()})
  return revisions.get(context).id
}
const name=z.string().trim().min(1).max(64).regex(/^[\p{L}\p{N} ._:@/-]+$/u)
// The owner lets only executions read here whose process the host started itself.
const verified=z.boolean().optional()
const selection=z.strictObject({name,id:z.string().length(64),version:z.string().length(64),confirmed:z.literal(true),verified})
const url=z.string().trim().min(1).max(512).refine(value=>{
  try {dashboardURL(value);return true} catch{return false}
})
const property=z.string().regex(/^[A-Za-z][A-Za-z0-9_.-]{0,63}$/).refine(v=>!Object.hasOwn(Object.prototype,v))
const external=z.strictObject({server:z.uuid(),tool:z.string().regex(/^[\w.-]{1,128}$/),
  fields:z.array(property).min(1).max(12),trusted:z.literal(true),
  input:z.record(property,z.union([z.string().max(256),z.number(),z.boolean()]))})
// The engine sets the limits. This is only their shape.
const amount=z.int().min(1).max(1000)
const terms=z.strictObject({recipients:z.array(z.uuid()).min(1).max(255),grants:amount,reads:amount,seconds:amount})
// The connections that the owner lets a worker find, by ID. Without the list it finds none.
const discover=z.array(z.union([z.uuid(),z.literal('lab')])).max(17).default([])
const config=z.discriminatedUnion('type',[
  z.strictObject({type:z.literal('gateway'),name,route:z.union([external,
    z.strictObject({local:z.literal(false),discover}),
    z.strictObject({task:z.string().trim().min(1).max(500),local:z.literal(true),discover,modelId:z.string().regex(/^[0-9a-f]{64}$/)})])}),
  z.strictObject({type:z.literal('k8s'),name,verified,context:z.string().max(512),kind:z.string(),
    namespace:z.string().max(63).regex(/^[a-z0-9]([-a-z0-9]*[a-z0-9])?$/)}),
  z.strictObject({type:z.literal('aws'),name,profile:z.string().regex(/^[\w@.+-]{1,128}$/),
    region:z.string().regex(/^[a-z]{2}(-[a-z]+){1,3}-\d+$/)}),
  // Sent to this server only. It is stored on the host and no view, event or agent gets it.
  z.strictObject({type:z.literal('mcp'),name,verified,url,token:z.string().regex(/^[\x21-\x7e]{1,4096}$/).optional()}),
  z.strictObject({type:z.literal('app'),name,discover}),
  z.strictObject({type:z.literal('a2a'),name,url}),
  z.strictObject({type:z.enum(['agent','platform']),name}),
])
async function contexts(){
  const {stdout}=await promisify(execFile)('python3',['-B',observer],{timeout:7000})
  return JSON.parse(stdout)
}
// How long an owner can approve a read for every process of an app, in seconds.
const lasting=new Set([3600,86400,604800,2592000])
const capacity=300
// The engine's records of all executions of one owner. One execution can use 24 grants of 20 calls and stay below. With
// many executions each keeps the records of two full reads, because without the record of a grant its state is unknown.
// shortcut: 3 full reads open in every one of 100 executions go above this. Then the page shows the oldest as unknown.
const history=executions=>Math.max(1200,executions*50)
const managed=new Set(['mcp','a2a','aws'])
const access=cfg=>cfg.address?cfg.address:cfg.type==='app'?'Connects with its own key':cfg.type==='k8s'?cfg.namespace+'/'+cfg.kind:
  cfg.type==='aws'?cfg.region:managed.has(cfg.type)?new URL(cfg.url).host:'OTLP / HTTP'

export function openStream(res){
  res.writeHead(200,{'Content-Type':'text/event-stream','Cache-Control':'no-store','X-Accel-Buffering':'no'})
  res.flushHeaders()
}
export const frame=data=>'data: '+JSON.stringify(data)+'\n\n'
export function send(res,data){
  // Slow tabs reconnect to a bounded snapshot instead of queuing events.
  // The first message can be larger than that, so only what waits before this one counts.
  if(res.writableLength>2*1024*1024) return res.destroy()
  res.write(frame(data))
}

// Store connector configuration and observations. Execution keys and grants stay in memory.
// Browser ownership and exporter keys are independent, revocable capabilities.
export function feeds(file=':memory:',origin,deployed){
  const internal=deployed?.internal??origin
  if(file!==':memory:') mkdirSync(dirname(file),{recursive:true,mode:0o700})
  const db=new DatabaseSync(file)
  if(file!==':memory:') chmodSync(file,0o600)
  db.exec(`PRAGMA secure_delete=ON;
    CREATE TABLE IF NOT EXISTS sources(id TEXT PRIMARY KEY, owner TEXT, cfg TEXT, token TEXT UNIQUE);
    CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY, owner TEXT, source TEXT, dedup TEXT, row TEXT,
      UNIQUE(source,dedup));
    CREATE INDEX IF NOT EXISTS recent ON events(owner,seq);
    CREATE TABLE IF NOT EXISTS gaps(source TEXT PRIMARY KEY, dropped INTEGER)`)
  const log=recorded(db)
  const sources=new Map()
  const listeners=new Map()
  const insert=db.prepare('INSERT OR IGNORE INTO events(seq,owner,source,dedup,row) VALUES(?,?,?,?,?)')
  const trim=db.prepare('DELETE FROM events WHERE owner=? AND seq < (SELECT seq FROM events WHERE owner=? ORDER BY seq DESC LIMIT 1 OFFSET ?) RETURNING source')
  const gap=db.prepare('INSERT INTO gaps VALUES(?,1) ON CONFLICT(source) DO UPDATE SET dropped=dropped+1')
  // One number for each row, also for the engine's records. SQLite would give the number of a removed last row again.
  let last=db.prepare('SELECT max(seq) AS seq FROM events').get().seq||0
  const recent=db.prepare('SELECT seq,row FROM events WHERE owner=? ORDER BY seq DESC LIMIT ?')
  const forOwner=owner=>[...sources.values()].filter(s=>s.owner===owner)
  function view(owner){
    return forOwner(owner).map(({id,cfg,state,updated,lastTrace,records,problem,gateway,dropped,decisions})=>({
      id,name:cfg.name,type:cfg.type,address:cfg.type==='gateway'?'MCP gateway':access(cfg),context:cfg.context,profile:cfg.profile,machine:cfg.machine,verified:cfg.verified,app:cfg.app,about:cfg.about,
      allow:cfg.allow?.filter(a=>Date.now()<a.until).map(({id,tool,source,connection,target,input,fields,until,by})=>({id,tool,source,connection,target,inputs:Object.keys(input),fields,until,by})),
      state:gateway?.state||state,updated,lastTrace,records,problem,dropped,
      // Without a gateway the host does not hold these records any more.
      decisions:gateway&&{dropped:decisions.dropped,since:decisions.rows[0]?.seq??0},
      ...(cfg.type==='gateway'?{gateway:gateway?.view()||{closed:true,model:cfg.model,target:cfg.target?cfg.target.namespace+'/'+cfg.target.name:cfg.tool||(cfg.dynamic?'Connected sources':'Kubernetes'),scope:[]}}:{}),
    }))
  }
  function snapshot(owner){
    return {sources:view(owner),events:recent.all(owner,capacity).map(({seq,row})=>({...JSON.parse(row),seq})),
      decisions:forOwner(owner).flatMap(s=>s.decisions.rows).sort((a,b)=>b.seq-a.seq)}
  }
  // Every message holds the full list of sources. With many of them the changes of a moment go out as one message.
  const waiting=new Map()
  function tell(owner,delta,decisions=[]){
    if(!listeners.has(owner)) return
    const next=waiting.get(owner)||{delta:[],decisions:[]}
    next.delta.push(...delta)
    next.decisions.push(...decisions)
    if(waiting.has(owner)) return
    waiting.set(owner,next)
    const flush=()=>{
      waiting.delete(owner)
      for(const res of listeners.get(owner)||[]) send(res,{sources:view(owner),delta:next.delta.slice(-capacity),decisions:next.decisions})
    }
    if(sources.size<25) flush()
    else setTimeout(flush,Math.min(300,2*sources.size)).unref()
  }
  // The records of the engine stay in memory with their execution, so no other row can push them out of the feed.
  function decided(owner,s,row){
    row={...row,source:s.id,received:Date.now(),seq:++last}
    s.decisions.rows.push(row)
    const all=forOwner(owner).map(s=>s.decisions)
    if(all.reduce((n,d)=>n+d.rows.length,0)>history(all.filter(d=>d.rows.length).length)){
      // The longest history pays, so a busy execution takes nothing from the others.
      const most=all.reduce((a,b)=>b.rows.length>a.rows.length?b:a)
      most.rows.shift()
      most.dropped++
    }
    tell(owner,[],[row])
  }
  function publish(owner,source,rows=[]){
    const delta=[]
    if(rows.length){
      const received=Date.now()
      db.exec('BEGIN')
      try {
        for(const row of rows){
          const event={...row,source,received}
          const dedup=row.spanId?row.trace+'/'+row.spanId:null
          const seq=++last
          if(insert.run(seq,owner,source,dedup,JSON.stringify(event)).changes) delta.push({...event,seq})
          log.add(owner,row)
        }
        const old=trim.all(owner,owner,capacity-1)
        for(const row of old) gap.run(row.source)
        db.exec('COMMIT')
        for(const row of old) if(sources.has(row.source)) sources.get(row.source).dropped++
      } catch(e){db.exec('ROLLBACK');throw e}
    }
    tell(owner,delta)
  }
  function stream(owner,res){
    const set=listeners.get(owner)||new Set()
    listeners.set(owner,set)
    openStream(res)
    set.add(res)
    send(res,snapshot(owner))
    const timer=setInterval(()=>res.write(': heartbeat\n\n'),15000)
    res.once('close',()=>{
      clearInterval(timer)
      set.delete(res)
      if(!set.size) listeners.delete(owner)
    })
  }
  function active(s){return sources.get(s.id)===s && !s.controller.signal.aborted}
  function stop(s){
    clearTimeout(s.timer)
    s.controller.abort()
    s.client?.close().catch(()=>{})
    s.gateway?.dispose()
    s.child?.kill()
  }
  function later(s,delay){
    clearTimeout(s.timer) // Two requests can both have started it.
    if(active(s)) s.timer=setTimeout(function refreshFeed(){return start(s)},delay).unref()
  }
  function fail(s){
    if(!active(s)) return
    s.revision=crypto.randomUUID()
    s.state=s.updated?'Stale':'Failed'
    s.problem=s.cfg.machine?
      'Could not list tools. Check the local command or endpoint and required sign-in. Review it under On this machine to reconnect.':
      s.cfg.type==='k8s'?'Watch interrupted. Check context, list/watch RBAC and the 500 object limit. Retrying with a fresh list.':
      'Discovery failed. Check the endpoint, profile, access token and permissions. Retrying in 60s.'
    // A later listing can offer the same tools again, so what was approved before must not come back with it.
    for(const child of forOwner(s.owner)) child.gateway?.lose(s.id)
    publish(s.owner,s.id)
    if(s.cfg.machine) stop(s)
    else later(s,60000)
  }
  function watch(s){
    const {context,kind,namespace}=s.cfg
    s.binding=binding(context) // Before the watch reads them, so that a change in between counts.
    const child=spawn('python3',['-B','-u',observer,context,kind,namespace],{stdio:['ignore','pipe','ignore']})
    s.child=child
    const lines=createInterface({input:child.stdout})
    child.on('error',()=>{}) // close also fires for a spawn failure
    child.once('close',()=>fail(s))
    lines.on('line',line=>{
      if(!active(s)) return
      try {
        const item=JSON.parse(line)
        const at=Date.now()
        s.seen=at
        if(item.heartbeat && s.state==='Watching') return
        const event={kind:'Kubernetes',at,actor:context==='lab'?s.cluster:context.slice(5),version:item.version,namespace,resource:kind}
        if(item.snapshot){
          s.cluster=item.cluster
          event.actor=item.cluster
          s.records=item.snapshot
          event.operation='LIST'
          event.target=access(s.cfg)
          event.count=s.records.length
          s.state='Listed'
        }else if(item.heartbeat){
          s.state='Watching'
          publish(s.owner,s.id)
          return
        }else{
          event.operation=item.event
          event.target=namespace+'/'+item.name
          event.uid=item.uid
          s.records=s.records.filter(r=>r.uid!==item.uid)
          if(s.records.length>=500 && item.event!=='DELETED') throw Error()
          if(item.event!=='DELETED') s.records.push({name:item.name,uid:item.uid,version:item.version})
          s.state='Watching'
        }
        s.updated=at
        s.problem=undefined
        const initial=item.snapshot?.map(r=>({kind:'Inventory',at,actor:s.cluster,resource:kind,namespace,
          uid:r.uid,version:r.version,operation:'Listed',target:namespace+'/'+r.name}))||[]
        publish(s.owner,s.id,[...initial,event])
      } catch {child.kill()}
    })
  }
  async function start(s,entry){
    if(!active(s)) return
    if(s.cfg.type==='k8s') return watch(s)
    if(!managed.has(s.cfg.type)) return
    try{
      const signal=s.controller.signal
      if(entry){
        const client=new Client({name:'Operations directory',version:'1.0.0'})
        s.client=client
        s.provider=crypto.randomUUID()
        client.onclose=()=>fail(s)
        await client.connect(entry.transport(signal),{signal,timeout:25000})
        if(!active(s)) return
      }
      const data=s.cfg.machine?
        await listMcpTools(s.client,s.cfg.address,AbortSignal.any([signal,AbortSignal.timeout(12000)])):
        await directory(s.cfg,signal)
      if(!active(s)) return
      const at=Date.now()
      const operation={mcp:'tools/list',a2a:'Agent card',aws:'ListAgentRuntimes'}[s.cfg.type]
      const rows=[{kind:'Discovery',actor:data.name,operation,target:data.host,at,count:data.rows.length}]
      if(!s.records){
        for(const r of data.rows) rows.push({kind:'Inventory',actor:data.name,operation:'Listed',target:r.name,detail:r.detail,at})
      }else{
        const prev=new Map(s.records.map(r=>[r.name,r]))
        for(const r of data.rows){
          if(prev.get(r.name)?.detail!==r.detail||prev.get(r.name)?.digest!==r.digest) rows.push({kind:'Inventory',actor:data.name,
            operation:prev.has(r.name)?'Changed':'Added',target:r.name,detail:r.detail,at})
          prev.delete(r.name)
        }
        for(const target of prev.keys()) rows.push({kind:'Inventory',actor:data.name,operation:'Removed',target,at})
      }
      // Do not revive an old grant when a definition changes back. An unrelated
      // change in the same directory must leave the other tools running.
      if(s.cfg.type==='mcp' && s.records){
        const lost=new Set(rows.filter(r=>r.operation==='Changed'||r.operation==='Removed').map(r=>r.target))
        if(lost.size) for(const child of forOwner(s.owner)) child.gateway?.lose(s.id,lost)
      }
      // An approval for every process holds for the definition that the owner saw, also after a restart.
      if(s.cfg.type==='mcp') restrict(s.owner,a=>a.source!==s.id||data.rows.some(r=>r.name===a.tool&&r.digest===a.digest&&r.detail==='Read-only hint'))
      Object.assign(s,{state:'Synced',records:data.rows,updated:at,problem:undefined})
      publish(s.owner,s.id,rows)
      later(s,60000)
    }catch{fail(s)}
  }
  const note=(owner,operation,{cfg},principal,detail)=>log.add(owner,{at:Date.now(),kind:'Owner',actor:cfg.name,operation,target:cfg.type==='gateway'?'MCP gateway':access(cfg),result:cfg.type,...(principal&&{principal}),...detail})
  // The reads that an owner approved for every process of an app. They are part of the app, so they stay as its key does.
  function allow(app,list){
    app.cfg.allow=list
    db.prepare('UPDATE sources SET cfg=? WHERE id=?').run(JSON.stringify(app.cfg),app.id)
  }
  function restrict(owner,test,principal){
    for(const app of forOwner(owner)){
      const over=app.cfg.allow?.filter(a=>!test(a,app))
      if(!over?.length) continue
      allow(app,app.cfg.allow.filter(a=>test(a,app)))
      for(const {tool,connection} of over) note(owner,'Stopped for every process',app,principal,{tool,target:connection})
    }
  }
  function attach(owner,id,cfg,entry){
    const s={owner,id,cfg,revision:crypto.randomUUID(),controller:new AbortController(),state:managed.has(cfg.type)||cfg.type==='k8s'?'Connecting':'Awaiting traces',
      dropped:db.prepare('SELECT dropped FROM gaps WHERE source=?').get(id)?.dropped||0,decisions:{rows:[],dropped:0}}
    const last=db.prepare("SELECT row FROM events WHERE source=? AND dedup IS NOT NULL ORDER BY seq DESC LIMIT 1").get(id)
    if(last){
      s.lastTrace=JSON.parse(last.row).received
      if(s.state==='Awaiting traces') s.state='Traces received'
    }
    if(cfg.type==='gateway') s.state='Ended'
    if(cfg.type==='app') s.state='Ready'
    sources.set(id,s)
    if(cfg.machine&&!entry) s.state='Paused'
    else start(s,entry)
    return s
  }
  for(const {owner,id,cfg} of db.prepare('SELECT owner,id,cfg FROM sources').all()) attach(owner,id,JSON.parse(cfg))
  // Discovery reads the same owner-scoped snapshots as the dashboard. No
  // provider lookup, kubeconfig enumeration or expansion of a watched namespace.
  function inventory(owner,local){
    const current=[]
    for(const s of forOwner(owner)){
      if(!active(s)||s.problem||!s.records) continue
      const {type,name,kind,namespace,context,url,verified}=s.cfg
      if(type==='k8s'&&['Listed','Watching'].includes(s.state)&&Date.now()-s.seen<15000){
        // The watch still has its old connection. Its end takes the approvals along and lists again later.
        if(s.binding!==binding(context)){s.child.kill();continue}
        current.push({id:s.id,type,name,verified,revision:s.revision,cluster:s.cluster,context,items:s.records.map(
          ({name,uid})=>({name,uid,kind,namespace}))})
      }
      if(type==='mcp'&&s.state==='Synced'&&Date.now()-s.updated<90000){
        current.push({id:s.id,type,name,verified,revision:s.revision,url:s.provider||url,address:s.cfg.address,client:s.client,token:s.cfg.token,items:s.records})
      }
    }
    const catalog=local?.()
    if(catalog&&Date.now()-catalog.observedAt<45000){
      current.push({id:'lab',name:catalog.context,type:'k8s',revision:catalog.revision,context:'lab',cluster:catalog.context,items:catalog.items})
    }
    return current
  }
  // The open executions of an owner are one investigation and share one authority.
  const investigation=owner=>forOwner(owner).map(s=>s.gateway?.authority).find(a=>a&&!a.ended)
  function execute(source,shared,local,syncing){
    const {owner,id,cfg}=source
    // All that the worker finds, asks for, calls and gets back goes through this one view.
    const found=cfg.dynamic?cfg.discover:[cfg.server]
    return source.gateway=new Gateway(cfg,row=>row.kind==='Engine'?decided(owner,source,row):publish(owner,id,[row]),
      ()=>inventory(owner,local).filter(s=>found.includes(s.id)),syncing,shared,
      rule=>sources.get(cfg.app)?.cfg.allow?.find(a=>a.key===route(rule)&&a.provider===rule.provider&&Date.now()<a.until))
  }
  const appKey=()=>'ea_app_'+key()
  const runs=app=>[...sources.values()].filter(s=>s.cfg.app===app.id)
  function forget(s){
    sources.delete(s.id)
    stop(s)
    for(const [table,column] of [['sources','id'],['events','source'],['gaps','source']]) db.prepare(`DELETE FROM ${table} WHERE ${column}=?`).run(s.id)
  }
  // An app keeps one key and opens a new execution each time it connects. The key gives no read: the owner approves each
  // one in each run, as for any other agent. The end of a run leaves the key and the other runs.
  function run(app,claims){
    const {owner,cfg:{name,discover}}=app
    const all=runs(app),over=all.filter(s=>s.gateway?.over!==false)
    // One app cannot take all places of its workspace, and one workspace not all places of the host.
    const open=[...sources.values()].filter(s=>s.cfg.app&&s.gateway?.over===false)
    if(all.length-over.length>=100||open.filter(s=>s.owner===owner).length>=128||open.length>=512) return
    const cfg={type:'gateway',app:app.id,run:Math.max(0,...all.map(s=>s.cfg.run))+1,dynamic:true,discover,about:claims}
    cfg.name=name+' · process '+cfg.run
    // The last one that ended stays, so that the owner still sees how it ended. The app keeps the events of the others.
    const old=over.slice(0,-1)
    for(const s of old){
      db.prepare("UPDATE events SET source=?,row=json_set(row,'$.source',?) WHERE source=?").run(app.id,app.id,s.id)
      db.prepare('INSERT INTO gaps VALUES(?,?) ON CONFLICT(source) DO UPDATE SET dropped=dropped+excluded.dropped').run(app.id,s.dropped)
      app.dropped+=s.dropped
      forget(s)
    }
    if(old.length) for(const res of listeners.get(owner)||[]) send(res,snapshot(owner))
    const id=crypto.randomUUID(),shared=investigation(owner)
    db.prepare('INSERT INTO sources VALUES(?,?,?,?)').run(id,owner,JSON.stringify(cfg),null)
    const source=attach(owner,id,cfg)
    // A new authority takes over when the shared one has no execution left to give.
    execute(source,shared?.full?undefined:shared).emit('Registered',claims)
    return source
  }
  async function command(owner,input,reply,local,syncing,actor={}){
    if(!input || typeof input!=='object') return reply(400)
    const principal=actor?.principal||undefined
    // Local models and commands, and what the account of the host can read, belong to the machine of a developer.
    if(deployed&&(['models','machine','connect','contexts'].includes(input.action)||input.config?.route?.local===true||
      ['k8s','aws'].includes(input.config?.type))) return reply(400)
    const machineScope=principal?owner+':'+principal:owner
    if(input.action==='models'){
      try{return reply(200,await localModels())}catch{return reply(503)}
    }
    if(input.action==='contexts'){
      try{return reply(200,await contexts())}catch{return reply(503)}
    }
    if(input.action==='machine'){
      const [m,k]=await Promise.all([
        machine(machineScope).catch(()=>({servers:[],issues:['MCP configuration']})),
        contexts().catch(error=>{
          console.error('Could not list the Kubernetes contexts:',error)
          return {contexts:{},kinds:[],issue:'Kubernetes client'}
        }),
      ])
      return reply(200,{servers:m.servers,issues:m.issues,...k})
    }
    if(['history','activity'].includes(input.action)){
      const found=input.action==='history'?log.search(owner,input):log.count(owner,input)
      return found?reply(200,found):reply(400)
    }
    if(input.action==='sample'){
      // The owner's own two commands, sent for them. The agent still has to ask, and only the owner approves.
      const add=config=>command(owner,{action:'add',config},(status,data)=>({status,...data}),local,syncing,actor)
      const url=internal+samplePath,find=()=>forOwner(owner).find(s=>s.cfg.url===url)
      if(!find()){
        const {status}=await add({type:'mcp',name:'Sample orders',url})
        if(status!==201) return reply(status)
      }
      const tool=find()
      if(tool?.problem){
        clearTimeout(tool.timer)
        start(tool)
      }
      for(let i=0;i<50&&tool?.state!=='Synced';i++) await delay(100)
      if(tool?.state!=='Synced'||!active(tool)) return reply(503)
      let n=1
      while(forOwner(owner).some(s=>s.cfg.name==='Sample agent '+n)) n++
      const {status,id,credential}=await add({type:'gateway',name:'Sample agent '+n,route:{local:false,discover:[tool.id]}})
      if(status!==201) return reply(status)
      const {gateway}=sources.get(id)
      // The key goes to this process only. Removing the agent or closing the host stops the process.
      const child=sources.get(id).child=sampleAgent(internal,credential)
      for(const event of ['error','exit']) child.on(event,()=>gateway.finish('Unavailable'))
      return reply(201,{id})
    }
    if(input.action==='add'||input.action==='connect'){
      const connecting=input.action==='connect'
      const parsed=(connecting?selection:config).safeParse(input.config)
      if(!parsed.success) return reply(400)
      let cfg=parsed.data,entry
      if(connecting){
        try{entry=(await machine(machineScope)).select(cfg.id,cfg.version)}catch{return reply(503)}
        if(!entry) return reply(422)
        const {app,transport,address}=entry.review
        cfg={type:'mcp',name:cfg.name,verified:cfg.verified,machine:cfg.id,address:[app,transport,address].join(' · ')}
      }
      if(deployed&&['mcp','a2a'].includes(cfg.type)&&!exposed(cfg.url)&&cfg.url!==internal+samplePath) return reply(400)
      let launch=false
      if(cfg.type==='gateway'){
        const {route}=cfg
        delete cfg.route
        if('local' in route){
          cfg.dynamic=true
          cfg.discover=route.discover
          launch=route.local
          if(launch){
            let selected
            try{selected=await selectModel(route.modelId)}catch{return reply(503)}
            if(!selected) return reply(422)
            cfg.model=selected.name
            cfg.modelId=selected.id
          }
        }else{
          const src=sources.get(route.server)
          if(!src || src.owner!==owner || src.cfg.type!=='mcp'||src.state!=='Synced'||src.cfg.verified||
            !src.records.some(r=>r.name===route.tool && r.detail==='Read-only hint')) return reply(400)
          Object.assign(cfg,{revision:src.revision,url:src.provider||src.cfg.url,address:src.cfg.address,server:src.id,connection:src.cfg.name,
            fields:route.fields,tool:route.tool,input:route.input,
            digest:src.records.find(r=>r.name===route.tool).digest})
        }
      }
      if(cfg.type==='k8s'){
        let choices
        try{choices=await contexts()}catch{return reply(503)}
        if(!Object.hasOwn(choices.contexts,cfg.context)||!choices.kinds.includes(cfg.kind)) return reply(400)
      }
      // A run belongs to its app, which has a limit of its own.
      const owned=forOwner(owner).filter(s=>!s.cfg.app)
      const prior=entry&&owned.find(s=>s.cfg.machine===cfg.machine)
      if(prior?!['Paused','Failed','Stale'].includes(prior.state):owned.length>=16||[...sources.values()].filter(s=>!s.cfg.app).length>=64) return reply(409)
      if(owned.some(s=>s!==prior&&s.cfg.name===cfg.name)) return reply(409)
      const shared=investigation(owner)
      if(cfg.type==='gateway'&&shared?.full) return reply(409)
      const id=prior?.id||crypto.randomUUID()
      const token=['platform','agent'].includes(cfg.type)?key():cfg.type==='app'?appKey():null
      if(prior){
        stop(prior)
        db.prepare('UPDATE sources SET cfg=? WHERE id=?').run(JSON.stringify(cfg),id)
      }else db.prepare('INSERT INTO sources VALUES(?,?,?,?)').run(id,owner,JSON.stringify(cfg),token?digest(token):null)
      const source=attach(owner,id,cfg,entry)
      if(cfg.type==='gateway'){
        const gateway=execute(source,shared,local,syncing)
        const credential=launch?undefined:gateway.issue()
        if(launch) gateway.launch(input.config.route.task.trim())
        else gateway.emit('Registered')
        return reply(201,{id,credential})
      }
      note(owner,'Connection added',source,principal)
      publish(owner,id)
      return reply(201,{id,token})
    }
    const s=sources.get(input.id)
    if(!s||s.owner!==owner) return reply(404)
    if(['decision','reveal'].includes(input.action)&&(!s.gateway||input.execution!==s.gateway.execution)) return reply(409)
    if(input.action==='reveal') return reply(200,s.gateway.reveal())
    if(input.action==='decision'){
      if(actor?.verified&&['approve','deny'].includes(input.decision)&&typeof input.request!=='string') return reply(400)
      if(input.decision==='end'){
        const ended=await s.gateway.end(input.assignment,principal)
        return ended?reply(ended.outcome==='unconfirmed'?503:200,ended):reply(409)
      }
      if(input.decision==='delegate'){
        const {recipients,grants,reads,seconds}=input,asked=terms.safeParse({recipients,grants,reads,seconds})
        if(!asked.success) return reply(400)
        const allowed=await s.gateway.delegate(input.assignment,asked.data,principal)
        return allowed?reply(200,allowed):reply(409)
      }
      const app=sources.get(s.cfg.app),every=input.standing!==undefined
      if(every&&(input.decision!=='approve'||!app||!lasting.has(input.standing))) return reply(400)
      const asked=every&&s.gateway.requested(input.request)
      const others=()=>(app.cfg.allow||[]).filter(a=>a.key!==route(asked.rule)&&Date.now()<a.until)
      if(every&&(!asked||others().length>=24)) return reply(409)
      let scope
      if(input.decision==='approve' && s.gateway.requested(input.request)?.rule.remote){
        const parsed=external.safeParse(input.scope)
        if(!parsed.success) return reply(400)
        scope=parsed.data
      }
      const done=await s.gateway.decide(input.decision,input.request,scope,principal)
      if(!done) return reply(409)
      if(every&&active(app)){
        const {rule,target}=asked,{source,connection,provider,tool,digest,input:given,projection}=rule
        allow(app,[...others(),{id:crypto.randomUUID(),key:route(rule),source,connection,provider,tool,digest,target,input:given,fields:projection,until:Date.now()+input.standing*1000,by:principal}])
        note(owner,'Approved for every process',app,principal,{tool,target:connection})
        publish(owner,app.id)
        for(const run of runs(app)) run.gateway?.standby()
      }
      return reply(done.outcome==='unconfirmed'?503:200,done===true?{}:done)
    }
    if(input.action==='rotate' && !['k8s','gateway'].includes(s.cfg.type)){
      const token=s.cfg.type==='app'?appKey():key()
      db.prepare('UPDATE sources SET token=? WHERE id=?').run(digest(token),s.id)
      note(owner,'Key replaced',s,principal)
      // The old key opened these runs.
      const ended=await Promise.all(runs(s).filter(r=>r.gateway?.over===false).map(r=>r.gateway.finish('Revoked',principal)))
      return reply(200,{id:s.id,token,...(ended.includes(false)&&{outcome:'unconfirmed'})})
    }
    if(input.action==='withdraw'&&s.cfg.type==='app'){
      // No process gets the read from now on, and those that have it lose it, also what they can pass on of it. Without a name this is all of them.
      const over=(s.cfg.allow||[]).filter(a=>input.rule===undefined||a.id===input.rule)
      if(input.rule!==undefined&&!over.length) return reply(409)
      restrict(owner,(a,app)=>app!==s||!over.includes(a),principal)
      const ended=await Promise.all(runs(s).filter(r=>r.gateway&&!r.gateway.closed).flatMap(({gateway})=>[...gateway.grants.values()]
        .filter(g=>(g.assignment||g.recipients)&&over.some(a=>a.key===route(g.rule))).map(g=>gateway.retire(g,undefined,principal))))
      if(ended.includes('unconfirmed')){
        publish(owner,s.id)
        return reply(503,{outcome:'unconfirmed'})
      }
    }else if(input.action==='retry' && s.problem && !s.cfg.machine){
      stop(s)
      const next=attach(owner,s.id,s.cfg)
      next.records=s.records
      next.updated=s.updated
    }else if(input.action==='remove'){
      note(owner,'Connection removed',s,principal)
      restrict(owner,a=>a.source!==s.id,principal)
      const ended=[]
      // An execution stays listed until its end is known, so that the disconnect of a source still finds it and waits too.
      if(s.gateway?.over===false) ended.push(await s.gateway.finish('Revoked',principal))
      // Before the wait below, so that no other command finds the source or opens it again while the engine answers.
      sources.delete(s.id)
      stop(s)
      // The key of an app is gone now, so no run is added to these.
      const own=runs(s)
      ended.push(...await Promise.all(own.filter(r=>r.gateway?.over===false).map(r=>r.gateway.finish('Revoked',principal))))
      own.forEach(forget)
      ended.push(...await Promise.all(forOwner(owner).map(child=>child.gateway?.lose(s.id))))
      db.exec('BEGIN')
      try{
        db.prepare('DELETE FROM sources WHERE id=?').run(s.id)
        for(const table of ['events','gaps']) db.prepare(`DELETE FROM ${table} WHERE source=?`).run(s.id)
        db.exec('COMMIT')
      }catch(e){db.exec('ROLLBACK');throw e}
      if(ended.includes(false)){
        publish(owner,s.id)
        return reply(503,{outcome:'unconfirmed'})
      }
    }else return reply(400)
    publish(owner,s.id)
    return reply(200,{})
  }
  function ingest(req,res,reply){
    const auth=req.headers.authorization
    if(req.method!=='POST'||!/^Bearer [0-9a-f]{64}$/.test(auth)) return reply(401)
    const hash=digest(auth.slice(7))
    const lookup=()=>sources.get(db.prepare('SELECT id FROM sources WHERE token=?').get(hash)?.id)
    if(!lookup()) return reply(403)
    return receive(req,res,rows=>{
      const s=lookup()
      if(!s) return false
      if(rows.length){
        s.lastTrace=Date.now()
        if(!managed.has(s.cfg.type)) s.state='Traces received'
        publish(s.owner,s.id,rows)
      }
      return true
    })
  }
  async function mcp(req,res,reply){
    if(req.headers.origin && req.headers.origin!==origin) return reply(403)
    const [,key,kind]=req.headers.authorization?.match(/^Bearer (ea_(mcp|app)_[0-9a-f]{64})$/)??[]
    if(!key) return reply(401)
    const holder=()=>kind==='mcp'?[...sources.values()].find(s=>s.gateway?.matches(key)):
      sources.get(db.prepare('SELECT id FROM sources WHERE token=?').get(digest(key))?.id)
    let source=holder()
    if(!source) return reply(403)
    let body
    if(req.method==='POST'){
      let text=''
      req.setEncoding('utf8')
      for await(const chunk of req){
        text+=chunk
        if(text.length>32768) return reply(413)
      }
      try{body=JSON.parse(text)}catch{return reply(400)}
      if(!body||Array.isArray(body)) return reply(400)
    }
    // The owner can end the key while the body arrives.
    if(source!==holder()||!active(source)) return reply(403)
    if(kind==='app'){
      const app=source,session=req.headers['mcp-session-id']
      if(body?.method==='initialize'&&!session){
        // Only a process of the same workspace has a name here.
        const claims=about(body.params,id=>forOwner(app.owner).find(s=>s.gateway?.execution===id)?.cfg.name)
        if(!claims) return reply(400)
        source=run(app,claims)
        if(!source) return reply(429)
        // The process passes this on to one that it starts, which then names it as its parent. It opens nothing.
        res.setHeader('Jitaa-Process',source.gateway.execution)
        await source.gateway.http(req,res,body,reply)
        if(!source.gateway.transport?.sessionId) source.gateway.finish('Ended')
        return
      }
      source=session&&runs(app).find(s=>s.gateway?.transport?.sessionId===session)
      if(!source) return reply(403)
    }
    return source.gateway.http(req,res,body,reply)
  }
  return {stream,command,ingest,mcp,snapshot,
    login(req){
      const cookie=req.headers.cookie?.match(/(?:^|; )ea_feed=([a-f0-9]{64})(?:;|$)/)?.[1]||key()
      return {owner:digest(cookie),cookie:'ea_feed='+cookie+'; Path=/ops; HttpOnly; SameSite=Strict; Max-Age=2592000'}
    },
    close(){
      for(const set of listeners.values()) for(const res of set) res.end()
      for(const s of sources.values()) stop(s)
      sources.clear()
      db.close()
    }}
}
