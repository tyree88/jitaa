import {createServer} from 'node:http'
import {once} from 'node:events'
import {setTimeout as delay} from 'node:timers/promises'
import {StreamableHTTPServerTransport} from '@modelcontextprotocol/sdk/server/streamableHttp.js'
import {StreamableHTTPClientTransport} from '@modelcontextprotocol/sdk/client/streamableHttp.js'
import {mkdtemp,readFile,rm,writeFile} from 'node:fs/promises'
import {fileURLToPath} from 'node:url'
import {tmpdir} from 'node:os'
import {delimiter,join} from 'node:path'
import {binding,feeds,revision} from '../runtime/feeds.mjs'

import test from 'node:test'
import assert from 'node:assert/strict'
import {randomUUID} from 'node:crypto'
import {Client} from '@modelcontextprotocol/sdk/client/index.js'
import {McpServer} from '@modelcontextprotocol/sdk/server/mcp.js'
import {InMemoryTransport} from '@modelcontextprotocol/sdk/inMemory.js'
import {Gateway} from '../runtime/gateway.mjs'

function worker(t,feeds){
  const gateway=new Gateway({name:'Reader',dynamic:true},()=>{},()=>feeds)
  t.after(()=>gateway.dispose())
  gateway.state='Connected'
  return gateway
}
const call=(g,name,args={})=>g.call({name,arguments:args},{signal:new AbortController().signal})
async function approved(g,name,args,scope){
  const result=call(g,name,args)
  const request=g.view().request
  if(request) assert.ok(await g.decide('approve',request,scope))
  return result
}
async function provider(t,id){
  const server=new McpServer({name:'Controlled',version:'1'})
  const client=new Client({name:'Connected directory',version:'1'})
  const state={calls:0}
  server.registerTool('status',{annotations:{readOnlyHint:true}},async()=>{
    state.calls++
    state.entered?.resolve()
    await state.wait
    return {content:[],structuredContent:{count:state.calls,private:'withheld'}}
  })
  const [a,b]=InMemoryTransport.createLinkedPair()
  await Promise.all([server.connect(a),client.connect(b)])
  t.after(async()=>{await client.close();await server.close()})
  const feed={type:'mcp',id,name:id,address:'local command',url:randomUUID(),client,revision:randomUUID(),
    items:[{name:'status',detail:'Read-only hint',digest:'v1'}]}
  return {feed,state,scope:{server:id,tool:'status',input:{},fields:['count'],trusted:true}}
}
const tools=g=>g.tools().filter(x=>x.title==='status').map(x=>x.name)

test('one machine session cannot serve two executions even after the first ends',async t=>{
  const {feed,state,scope}=await provider(t,'one')
  const a=worker(t,[feed]),b=worker(t,[feed])
  const [first]=tools(a),[second]=tools(b)
  assert.deepEqual((await approved(a,first,{},scope)).structuredContent,{count:1})
  assert.equal((await approved(b,second,{},scope)).isError,true)
  await a.finish('Ended')
  assert.equal((await call(b,second)).isError,true)
  assert.equal(state.calls,1)
})

test('same-name tools stay separate and changing a binding withholds a pending answer',async t=>{
  const a=await provider(t,'left'),b=await provider(t,'right')
  const g=worker(t,[a.feed,b.feed])
  const [left,right]=tools(g)
  assert.notEqual(left,right)
  a.state.entered=Promise.withResolvers()
  const barrier=Promise.withResolvers()
  a.state.wait=barrier.promise
  const result=approved(g,left,{},a.scope)
  try{
    await Promise.race([a.state.entered.promise,result.then(()=>assert.fail('no provider call'))])
    a.feed.revision=randomUUID()
  }finally{barrier.resolve()}
  assert.equal((await result).isError,true)
  assert.equal((await call(g,left)).isError,true)
  assert.equal(a.state.calls,1)
  assert.deepEqual((await approved(g,right,{},b.scope)).structuredContent,{count:1})
  assert.equal(g.released,1)
})

test('overlapping watches require a source and a fresh listing cannot redirect a grant',async t=>{
  const job={kind:'Job',name:'batch',uid:'same',namespace:'shop'}
  const feeds=['east','west'].map(id=>({type:'k8s',id,name:id,cluster:'lab',context:id,items:[{...job}]}))
  const g=worker(t,feeds),seen=[]
  g.clients.set('k8s',{client:{async close(){},async callTool({arguments:target}){
    seen.push(target.context)
    return {structuredContent:{count:1,desired:1}}
  }}})
  const list=()=>call(g,'discover_workloads',{kind:'Job'})
  await list()
  assert.equal((await call(g,'job_completions',{uid:'same'})).isError,true)
  const args={uid:'same',source:'west'}
  assert.equal((await approved(g,'job_completions',args)).structuredContent.count,1)
  feeds[1].context='replacement'
  await list()
  assert.equal((await call(g,'job_completions',args)).isError,true)
  assert.deepEqual(seen,['west'])
})

test('a read hint cannot grant access and changed tool or transport stops calls',async t=>{
  const {feed,state,scope}=await provider(t,'catalog')
  const g=worker(t,[feed])
  const [name]=tools(g)
  const result=call(g,name)
  const request=g.view().request
  assert.equal(await g.decide('approve',request,{...scope,trusted:false}),false)
  assert.equal(state.calls,0)
  assert.ok(await g.decide('approve',request,scope))
  assert.deepEqual((await result).structuredContent,{count:1})
  feed.address='other command'
  assert.equal((await call(g,name)).isError,true)
  feed.address='local command'
  feed.items[0].digest='v2'
  assert.equal((await call(g,name)).isError,true)
  assert.equal(state.calls,1)
})

test('a changed binding cannot deliver a held workload response or use a replacement UID',async t=>{
  const job={kind:'Job',name:'batch',uid:'original',namespace:'shop'}
  const feed={type:'k8s',id:'east',name:'east',context:'east',cluster:'lab',items:[job]}
  const g=worker(t,[feed]),entered=Promise.withResolvers(),barrier=Promise.withResolvers()
  let calls=0
  g.clients.set('k8s',{client:{async close(){},async callTool(){
    calls++
    entered.resolve()
    await barrier.promise
    return {structuredContent:{count:1,desired:1}}
  }}})
  await call(g,'discover_workloads',{kind:'Job'})
  const args={uid:job.uid,source:feed.id}
  const result=approved(g,'job_completions',args)
  try{
    await Promise.race([entered.promise,result.then(()=>assert.fail('no provider call'))])
    feed.context='west'
  }finally{barrier.resolve()}
  assert.equal((await result).isError,true)
  assert.equal(g.released,0)
  feed.context='east'
  feed.items=[{...job,uid:'replacement'}]
  assert.equal((await call(g,'job_completions',args)).isError,true)
  assert.equal(calls,1)
})

test('refresh retires the changed tool only, even when its old definition returns',{timeout:12000},async t=>{
  let refresh,version=1
  const timer=globalThis.setTimeout
  t.mock.method(globalThis,'setTimeout',(fn,ms,...args)=>{
    if(ms===60000 && fn.name==='refreshFeed') refresh=fn
    return timer(fn,ms,...args)
  })
  const calls=[]
  const server=createServer(async(req,res)=>{
    if(req.url!=='/provider') return hub.mcp(req,res,status=>{res.writeHead(status);res.end()})
    const transport=new StreamableHTTPServerTransport({sessionIdGenerator:undefined,enableJsonResponse:true})
    const service=new McpServer({name:'Directory',version:'1'})
    for(const tool of ['stable','changing']){
      const description=tool==='stable'?'stable':'version '+version
      service.registerTool(tool,{description,annotations:{readOnlyHint:true}},async()=>{
        calls.push(tool)
        return {content:[],structuredContent:{ready:true}}
      })
    }
    res.on('close',()=>service.close())
    await service.connect(transport)
    await transport.handleRequest(req,res)
  }).listen(0,'127.0.0.1')
  await once(server,'listening')
  const origin='http://127.0.0.1:'+server.address().port
  const hub=feeds(':memory:',origin)
  t.after(()=>{hub.close();server.closeAllConnections();server.close()})
  const send=input=>hub.command('owner',input,(status,data)=>({status,...data}))
  const source=id=>hub.snapshot('owner').sources.find(s=>s.id===id)
  async function until(fn){
    for(let i=0;i<200;i++){if(fn()) return;await delay(10)}
    assert.fail('timed out waiting for feed')
  }
  const {id}=await send({action:'add',config:{name:'Directory',type:'mcp',url:origin+'/provider'}})
  await until(()=>source(id)?.state==='Synced')
  async function open(tool){
    const route={server:id,tool,fields:['ready'],input:{},trusted:true}
    const reg=await send({action:'add',config:{name:tool,type:'gateway',route}})
    const c=new Client({name:tool,version:'1'})
    await c.connect(new StreamableHTTPClientTransport(new URL(origin+'/ops/mcp'),{requestInit:{
      headers:{authorization:'Bearer '+reg.credential}}}))
    t.after(()=>c.close())
    const read=()=>c.callTool({name:tool,arguments:{}})
    const first=read()
    await until(()=>source(reg.id).state==='Needs approval')
    const execution=source(reg.id).gateway.execution
    assert.equal((await send({action:'decision',decision:'approve',execution,id:reg.id})).status,200)
    assert.equal((await first).structuredContent.ready,true)
    return read
  }
  const stable=await open('stable'),changed=await open('changing')
  for(version of [2,1]){
    const before=source(id).updated
    const sync=refresh
    refresh=undefined
    await sync()
    await until(()=>source(id).updated!==before)
    assert.equal((await changed()).isError,true)
    assert.equal((await stable()).structuredContent.ready,true)
  }
  assert.deepEqual(calls,['stable','changing','stable','stable'])
})

for(const dynamic of [false,true]) test((dynamic?'a dynamic':'a fixed')+' HTTP tool still asks for its first approval after a failed listing, and only once',{timeout:20000},async t=>{
  let refresh,down=false
  const timer=globalThis.setTimeout
  t.mock.method(globalThis,'setTimeout',(fn,ms,...args)=>{
    if(ms===60000 && fn.name==='refreshFeed') refresh=fn
    return timer(fn,ms,...args)
  })
  const calls=[]
  const server=createServer(async(req,res)=>{
    if(req.url!=='/provider') return hub.mcp(req,res,status=>{res.writeHead(status);res.end()})
    if(down){res.writeHead(500);return res.end()}
    const transport=new StreamableHTTPServerTransport({sessionIdGenerator:undefined,enableJsonResponse:true})
    const service=new McpServer({name:'Directory',version:'1'})
    service.registerTool('stable',{description:'stable',annotations:{readOnlyHint:true}},async()=>{
      calls.push('stable')
      return {content:[],structuredContent:{ready:true,private:'withheld'}}
    })
    res.on('close',()=>service.close())
    await service.connect(transport)
    await transport.handleRequest(req,res)
  }).listen(0,'127.0.0.1')
  await once(server,'listening')
  const origin='http://127.0.0.1:'+server.address().port
  const hub=feeds(':memory:',origin)
  t.after(()=>{hub.close();server.closeAllConnections();server.close()})
  const send=input=>hub.command('owner',input,(status,data)=>({status,...data}))
  const source=id=>hub.snapshot('owner').sources.find(s=>s.id===id)
  async function until(fn){
    for(let i=0;i<500;i++){if(fn()) return;await delay(10)}
    assert.fail('timed out waiting for feed')
  }
  async function failAndRecover(id){
    down=true
    refresh()
    await until(()=>source(id).state==='Stale')
    down=false
    await send({action:'retry',id})
    await until(()=>source(id).state==='Synced')
  }
  const {id}=await send({action:'add',config:{name:'Directory',type:'mcp',url:origin+'/provider'}})
  await until(()=>source(id)?.state==='Synced')
  const scope={server:id,tool:'stable',fields:['ready'],input:{},trusted:true}
  const route=dynamic?{local:false,discover:[id]}:scope
  const reg=await send({action:'add',config:{name:'Reader',type:'gateway',route}})
  const c=new Client({name:'Reader',version:'1'})
  await c.connect(new StreamableHTTPClientTransport(new URL(origin+'/ops/mcp'),{requestInit:{
    headers:{authorization:'Bearer '+reg.credential}}}))
  t.after(()=>c.close())
  const name=dynamic?(await c.listTools()).tools.find(x=>x.title==='stable').name:'stable'
  await failAndRecover(id)
  const read=()=>c.callTool({name,arguments:{}})
  const first=read()
  await until(()=>source(reg.id).state==='Needs approval')
  const execution=source(reg.id).gateway.execution
  assert.equal((await send({action:'decision',decision:'approve',execution,id:reg.id,request:source(reg.id).gateway.request,scope})).status,200)
  assert.deepEqual((await first).structuredContent,{ready:true})
  assert.deepEqual((await read()).structuredContent,{ready:true})
  await failAndRecover(id)
  assert.equal((await read()).isError,true)
  assert.deepEqual(calls,['stable','stable'])
})

// The effect on discovery, dispatch and release needs real servers: PLAY_K3S in gateway-live.test.mjs.
test('a kubeconfig that changes under the same context name has another binding',async t=>{
  const dir=await mkdtemp(join(tmpdir(),'ea-binding-')),previous=process.env.KUBECONFIG
  t.after(async()=>{if(previous===undefined) delete process.env.KUBECONFIG
    else process.env.KUBECONFIG=previous
    await rm(dir,{recursive:true})})
  const files=['one','two'].map(name=>join(dir,name))
  process.env.KUBECONFIG=files.join(delimiter)
  await writeFile(files[0],'server: east')
  const before=binding('host/first'),approved=revision('host/first')
  assert.equal(revision('host/first'),approved)
  assert.equal(binding('host/first'),before)
  await writeFile(files[1],'server: west')
  assert.notEqual(binding('host/first'),before)
  assert.notEqual(revision('host/first'),approved)
  await rm(files[1])
  assert.equal(binding('host/first'),before)
  assert.notEqual(revision('host/first'),approved)
  await writeFile(files[0],'server: west')
  assert.notEqual(binding('host/first'),before)
})

for(const [change,apply] of [
  ['nothing',undefined],
  ['tool definition',feed=>{feed.items=[{...feed.items[0],digest:'v2'}]}],
  ['transport',feed=>{feed.address='other command'}],
  // The owner cannot edit an approval, so this changes the gateway's own record. The engine has the approved fields.
  ['allowed fields',(feed,g)=>{for(const p of g.grants.values()) p.rule={...p.rule,projection:['count','private']}}],
]) test('a held tool answer after a change of '+change,async t=>{
  const {feed,state,scope}=await provider(t,'catalog'),barrier=Promise.withResolvers()
  const g=worker(t,[feed]),[name]=tools(g)
  state.entered=Promise.withResolvers()
  state.wait=barrier.promise
  const result=approved(g,name,{},scope)
  try{
    await Promise.race([state.entered.promise,result.then(()=>assert.fail('no provider call'))])
    apply?.(feed,g)
  }finally{barrier.resolve()}
  if(!apply){
    assert.deepEqual((await result).structuredContent,{count:1})
    assert.deepEqual((await call(g,name)).structuredContent,{count:2})
    return
  }
  assert.equal((await result).isError,true)
  assert.equal((await call(g,name)).isError,true)
  assert.deepEqual([g.released,state.calls],[0,1])
})

test('changed allowed fields stop the next call before the provider',async t=>{
  const {feed,state,scope}=await provider(t,'catalog'),g=worker(t,[feed]),[name]=tools(g)
  assert.deepEqual((await approved(g,name,{},scope)).structuredContent,{count:1})
  for(const p of g.grants.values()) p.rule={...p.rule,projection:['count','private']}
  assert.equal((await call(g,name)).isError,true)
  assert.equal(state.calls,1)
})

test('a replaced workload UID withholds a held answer',async t=>{
  const job={kind:'Job',name:'batch',uid:'original',namespace:'shop'}
  const feed={type:'k8s',id:'east',name:'east',context:'east',cluster:'lab',items:[job]}
  const g=worker(t,[feed]),entered=Promise.withResolvers(),barrier=Promise.withResolvers()
  let calls=0
  g.clients.set('k8s',{client:{async close(){},async callTool(){
    calls++
    entered.resolve()
    await barrier.promise
    return {structuredContent:{count:1,desired:1}}
  }}})
  await call(g,'discover_workloads',{kind:'Job'})
  const args={uid:job.uid,source:feed.id},result=approved(g,'job_completions',args)
  try{
    await Promise.race([entered.promise,result.then(()=>assert.fail('no provider call'))])
    feed.items=[{...job,uid:'replacement'}]
  }finally{barrier.resolve()}
  assert.equal((await result).isError,true)
  assert.equal((await call(g,'job_completions',args)).isError,true)
  assert.deepEqual([g.released,calls],[0,1])
})

test('two executions never share the session of a stateful HTTP server, and a reconnect revives no approval',{timeout:20000},async t=>{
  let refresh,down=false
  const timer=globalThis.setTimeout
  t.mock.method(globalThis,'setTimeout',(fn,ms,...args)=>{
    if(ms===60000 && fn.name==='refreshFeed') refresh=fn
    return timer(fn,ms,...args)
  })
  // Each session has its own ID and its own count of reads.
  const sessions=new Map(),reads=[]
  const server=createServer(async(req,res)=>{
    if(req.url!=='/provider') return hub.mcp(req,res,status=>{res.writeHead(status);res.end()})
    if(down){res.writeHead(500);return res.end()}
    const id=req.headers['mcp-session-id']
    if(id&&!sessions.has(id)){res.writeHead(404);return res.end()}
    if(id) return sessions.get(id).handleRequest(req,res)
    let count=0
    const transport=new StreamableHTTPServerTransport({sessionIdGenerator:randomUUID,enableJsonResponse:true,
      onsessioninitialized:session=>{sessions.set(session,transport)}})
    const service=new McpServer({name:'Counter',version:'1'})
    service.registerTool('visits',{annotations:{readOnlyHint:true}},async({sessionId})=>{
      reads.push(sessionId)
      return {content:[],structuredContent:{session:sessionId,count:++count}}
    })
    await service.connect(transport)
    await transport.handleRequest(req,res)
  }).listen(0,'127.0.0.1')
  await once(server,'listening')
  const origin='http://127.0.0.1:'+server.address().port
  const hub=feeds(':memory:',origin)
  t.after(()=>{hub.close();server.closeAllConnections();server.close()})
  const send=input=>hub.command('owner',input,(status,data)=>({status,...data}))
  const source=id=>hub.snapshot('owner').sources.find(s=>s.id===id)
  async function until(fn){
    for(let i=0;i<500;i++){if(fn()) return;await delay(10)}
    assert.fail('timed out')
  }
  const {id}=await send({action:'add',config:{name:'Counter',type:'mcp',url:origin+'/provider'}})
  await until(()=>source(id)?.state==='Synced')
  const route={server:id,tool:'visits',fields:['session','count'],input:{},trusted:true}
  async function open(name){
    const reg=await send({action:'add',config:{name,type:'gateway',route}})
    const c=new Client({name,version:'1'})
    await c.connect(new StreamableHTTPClientTransport(new URL(origin+'/ops/mcp'),{requestInit:{
      headers:{authorization:'Bearer '+reg.credential}}}))
    t.after(()=>c.close())
    const read=()=>c.callTool({name:'visits',arguments:{}})
    const first=read()
    await until(()=>source(reg.id).state==='Needs approval')
    const {execution}=source(reg.id).gateway
    assert.equal((await send({action:'decision',decision:'approve',execution,id:reg.id})).status,200)
    return {read,first:(await first).structuredContent}
  }
  const a=await open('A')
  assert.deepEqual((await a.read()).structuredContent,{session:a.first.session,count:2})
  const b=await open('B')
  assert.notEqual(b.first.session,a.first.session)
  assert.deepEqual([a.first.count,b.first.count],[1,1])
  assert.deepEqual((await a.read()).structuredContent,{session:a.first.session,count:3})
  assert.deepEqual((await b.read()).structuredContent,{session:b.first.session,count:2})
  // The source fails and lists again. The server keeps both sessions, so a revived approval would get an answer.
  down=true
  refresh()
  await until(()=>source(id).state==='Stale')
  down=false
  refresh() // Without the owner's Retry, which makes a new source.
  await until(()=>source(id).state==='Synced')
  const before=reads.length
  for(const who of [a,b]) assert.equal((await who.read()).isError,true)
  assert.equal(reads.length,before)
  // A new execution needs its own approval and starts with a new session.
  const c=await open('C')
  assert.equal(c.first.count,1)
  assert.ok(![a.first.session,b.first.session].includes(c.first.session))
})

test('a local server that is connected again revives no approval',{timeout:20000},async t=>{
  const home=await mkdtemp(join(tmpdir(),'ea-local-')),log=join(home,'log'),previous=process.env.HOME
  process.env.HOME=home
  await writeFile(join(home,'.claude.json'),JSON.stringify({mcpServers:{Local:{command:process.execPath,
    args:[fileURLToPath(new URL('machine-fixture.mjs',import.meta.url))],env:{TEST_LOG:log}}}}))
  const server=createServer((req,res)=>hub.mcp(req,res,status=>{res.writeHead(status);res.end()})).listen(0,'127.0.0.1')
  await once(server,'listening')
  const origin='http://127.0.0.1:'+server.address().port,hub=feeds(':memory:',origin),c=new Client({name:'Reader',version:'1'})
  t.after(async()=>{await c.close();hub.close();server.closeAllConnections();server.close();process.env.HOME=previous;await rm(home,{recursive:true})})
  const send=input=>hub.command('owner',input,(status,data)=>({status,...data}))
  const source=name=>hub.snapshot('owner').sources.find(s=>s.name===name)
  const until=async(name,state)=>{for(let i=0;source(name)?.state!==state;i++){assert.ok(i<500,state);await delay(10)}}
  const [{id,version}]=(await send({action:'machine'})).servers
  const connect=()=>send({action:'connect',config:{name:'Local',id,version,confirmed:true}}).then(()=>until('Local','Synced'))
  await connect()
  const reg=await send({action:'add',config:{name:'Reader',type:'gateway',route:{server:source('Local').id,tool:'read_status',fields:['ready'],input:{},trusted:true}}})
  await c.connect(new StreamableHTTPClientTransport(new URL(origin+'/ops/mcp'),{requestInit:{headers:{authorization:'Bearer '+reg.credential}}}))
  const read=()=>c.callTool({name:'read_status',arguments:{}}),first=read()
  await until('Reader','Needs approval')
  await send({action:'decision',decision:'approve',id:reg.id,execution:source('Reader').gateway.execution})
  assert.deepEqual((await first).structuredContent,{ready:3})
  process.kill(Number(await readFile(log+'.pid','utf8')))
  await until('Local','Stale')
  await connect()
  assert.equal((await read()).isError,true)
  assert.deepEqual([source('Reader').gateway.released,await readFile(log,'utf8')],[1,'started\ncalled\nstarted\n'])
})
