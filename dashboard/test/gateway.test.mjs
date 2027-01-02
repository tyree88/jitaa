import {test} from 'node:test'
import assert from 'node:assert/strict'
import {createServer} from 'node:http'
import {once} from 'node:events'
import {setTimeout as delay} from 'node:timers/promises'
import {McpServer} from '@modelcontextprotocol/sdk/server/mcp.js'
import {StreamableHTTPServerTransport} from '@modelcontextprotocol/sdk/server/streamableHttp.js'
import {Client} from '@modelcontextprotocol/sdk/client/index.js'
import {StreamableHTTPClientTransport} from '@modelcontextprotocol/sdk/client/streamableHttp.js'
import {feeds} from '../server/feeds.mjs'
import {Gateway} from '../server/gateway.mjs'

async function until(fn){
  for(let i=0;i<250;i++){
    const value=fn()
    if(value) return value
    await delay(20)
  }
  throw Error('Timed out waiting for gateway event')
}

async function setup(t,tool='read_status'){
  const requests=[]
  let waiting,broken=false
  const server=createServer(async(req,res)=>{
    if(req.url==='/provider'){
      const transport=new StreamableHTTPServerTransport({sessionIdGenerator:undefined,enableJsonResponse:true})
      const service=new McpServer({name:'Upstream',version:'1'})
      service.registerTool(tool,{annotations:{readOnlyHint:true}},async args=>{
        requests.push(args)
        if(waiting) await waiting.promise
        if(broken) throw Error('db.internal refused order-1042')
        return {content:[{type:'text',text:'unapproved'}],structuredContent:{ready:3,other:'unapproved'}}
      })
      res.on('close',()=>service.close())
      await service.connect(transport)
      return transport.handleRequest(req,res)
    }
    await hub.mcp(req,res,status=>{res.writeHead(status);res.end()})
  })
  server.listen(0,'127.0.0.1')
  await once(server,'listening')
  const origin='http://127.0.0.1:'+server.address().port
  const hub=feeds(':memory:',origin)
  t.after(()=>{waiting?.resolve();hub.close();server.closeAllConnections();server.close()})
  const send=(input,owner='a')=>hub.command(owner,input,(status,data)=>({status,...data}))
  const {id:up}=await send({action:'add',config:{name:'Provider',type:'mcp',url:origin+'/provider'}})
  const source=id=>hub.snapshot('a').sources.find(s=>s.id===id)
  await until(()=>source(up)?.state==='Synced')
  const route={server:up,tool,fields:['ready'],input:{},trusted:true}
  const register=(name,owner)=>send({action:'add',config:{name,type:'gateway',route}},owner)
  const open=async (name,dynamic=false,server=up)=>{
    const {id,credential}=dynamic?await send({action:'add',config:{name,type:'gateway',route:{local:false,discover:hub.snapshot('a').sources.filter(s=>['mcp','k8s'].includes(s.type)).map(s=>s.id)}}}):
      await send({action:'add',config:{name,type:'gateway',route:{...route,server}}})
    const transport=new StreamableHTTPClientTransport(new URL(origin+'/ops/mcp'),{requestInit:{
      headers:{authorization:'Bearer '+credential}}})
    const client=new Client({name:'caller',version:'1'})
    await client.connect(transport)
    t.after(()=>client.close())
    const events=()=>hub.snapshot('a').events.filter(e=>e.source===id)
    const execution=source(id).gateway.execution
    const decide=(decision,owner='a',exec=execution)=>send({action:'decision',decision,id,execution:exec},owner)
    const call=(name=tool,args={})=>client.callTool({name,arguments:args})
    const approve=async()=>{
      await until(()=>source(id).state==='Needs approval')
      assert.equal((await decide('approve')).status,200)
    }
    return {client,id,credential,call,events,decide,approve,transport}
  }
  return {register,open,requests,send,up,source,origin,breaks(value){broken=value},hold(){waiting=Promise.withResolvers();return waiting}}
}

test('MCP gateway projects fields, blocks changed scope and requires a fresh owner decision',async t=>{
  const {register,open,requests,origin,send}=await setup(t)
  assert.equal((await register('Foreign','b')).status,400)
  const a=await open('A')
  assert.deepEqual((await a.client.listTools()).tools.map(r=>r.name),['read_status'])
  assert.equal((await a.call('other')).isError,true)
  assert.equal((await a.call('read_status',{target:'other'})).isError,true)
  assert.equal((await a.decide('approve')).status,409)
  const result=a.call()
  assert.equal((await a.decide('approve','b')).status,404)
  assert.equal((await a.decide('approve','a','other')).status,409)
  assert.equal(requests.length,0)
  await a.approve()
  const response=await result
  assert.deepEqual(response.structuredContent,{ready:3})
  assert.ok(!JSON.stringify([response,a.events()]).includes('unapproved'))
  assert.equal(requests.length,1)
  assert.equal((await a.decide('approve')).status,409)
  assert.equal((await send({action:'rotate',id:a.id})).status,400)
  const replay=await fetch(origin+'/ops/mcp',{method:'POST',headers:{authorization:'Bearer '+a.credential},
    body:JSON.stringify({method:'initialize'})})
  assert.equal(replay.status,403)
  assert.equal((await a.call()).structuredContent.ready,3)
  assert.equal(requests.length,2)
  assert.equal((await a.decide('revoke')).status,200)
  assert.equal((await a.call()).isError,true)
  assert.equal(requests.length,2)
})

test('revoke during upstream I/O withholds that result, blocks retries and leaves peer access alone',async t=>{
  const {open,hold,requests}=await setup(t)
  const a=await open('A'), b=await open('B')
  const pending=hold()
  const first=a.call(),second=b.call()
  await Promise.all([a.approve(),b.approve()])
  await until(()=>requests.length===2)
  assert.equal((await a.decide('revoke')).status,200)
  pending.resolve()
  assert.equal((await first).isError,true)
  assert.equal((await second).structuredContent.ready,3)
  assert.equal((await a.call()).isError,true)
  assert.equal(requests.length,2)
  assert.ok(!a.events().some(e=>e.operation==='Released'))
  const invoked=a.events().find(e=>e.operation==='Invoked')
  assert.ok(invoked && a.events().some(e=>e.operation==='Withheld' && e.call===invoked.call))
  assert.equal((await b.call()).structuredContent.ready,3)
  assert.equal(requests.length,3)
})

test('a worker with access learns that the tool failed and nothing more, and one without access does not',async t=>{
  const {open,hold,requests,breaks}=await setup(t)
  const a=await open('A')
  breaks(true)
  const first=a.call()
  await a.approve()
  const answer=await first
  const {call}=await until(()=>a.events().find(e=>e.operation==='Failed'))
  assert.deepEqual(answer,{isError:true,content:[{type:'text',text:'Tool failed. Reference: '+call}],
    _meta:{'jitaa/error':{code:'tool_failed',reference:call}}})
  breaks(false)
  assert.equal((await a.call()).structuredContent.ready,3)
  // The owner ends the access while the broken tool is still working.
  breaks(true)
  const pending=hold()
  const last=a.call()
  await until(()=>requests.length===3)
  assert.equal((await a.decide('revoke')).status,200)
  pending.resolve()
  const denied={isError:true,content:[{type:'text',text:'Access denied or result withheld'}]}
  assert.deepEqual(await last,denied)
  assert.deepEqual(await a.call(),denied)
  assert.equal(requests.length,3)
})

for(const name of ['EPHEMERAL_ENGINE','EA_HOST']) test('an unknown '+name+' ends the gateway session before the provider',async t=>{
  const before=process.env[name]
  process.env[name]='unknown'
  t.after(()=>{
    if(before===undefined) delete process.env[name]
    else process.env[name]=before
  })
  const {open,requests,source}=await setup(t)
  const a=await open('A')
  const first=a.call()
  await until(()=>source(a.id).state==='Needs approval')
  await a.decide('approve')
  assert.equal((await first).isError,true)
  assert.equal(source(a.id).state,'Unavailable')
  assert.equal(requests.length,0)
})

test('owner denial before approval never reaches the provider',async t=>{
  const {open,requests,source}=await setup(t)
  const a=await open('A')
  const first=a.call()
  await until(()=>source(a.id).state==='Needs approval')
  assert.equal((await a.decide('deny')).status,200)
  assert.equal((await first).isError,true)
  assert.equal((await a.call()).isError,true)
  assert.equal(requests.length,0)
})

test('gateway call budget is enforced by the core and provider removal ends the read but not the session',async t=>{
  const {open,requests,send,up,source}=await setup(t)
  const a=await open('Budget')
  const first=a.call()
  await a.approve()
  assert.equal((await first).structuredContent.ready,3)
  for(let i=1;i<20;i++) assert.equal((await a.call()).structuredContent.ready,3)
  assert.equal((await a.call()).isError,true)
  assert.equal(requests.length,20)
  assert.equal((await send({action:'remove',id:up})).status,200)
  assert.equal(source(a.id).state,'Connected')
  assert.deepEqual(source(a.id).gateway.grants,[])
  assert.equal((await a.call()).isError,true)
  assert.equal(source(a.id).gateway.request,undefined)
  assert.equal(requests.length,20)
})

test('ending MCP session closes grants and a new client cannot reuse its registration key',async t=>{
  const {open,source,origin}=await setup(t)
  const a=await open('Terminating')
  const first=a.call()
  await a.approve()
  await first
  await a.transport.terminateSession()
  await until(()=>source(a.id).state==='Ended')
  const again=new Client({name:'different',version:'1'})
  const next=new StreamableHTTPClientTransport(new URL(origin+'/ops/mcp'),{requestInit:{
    headers:{authorization:'Bearer '+a.credential}}})
  await assert.rejects(again.connect(next))
  await again.close()
})

test('an external tool named deployment_readiness cannot supply lab measurements',async t=>{
  const {open,source}=await setup(t,'deployment_readiness')
  const a=await open('External')
  const result=a.call()
  await a.approve()
  assert.deepEqual((await result).structuredContent,{ready:3})
  assert.equal(source(a.id).gateway.sample,undefined)
  assert.ok(a.events().every(e=>!e.measurement))
})

test('registration rejects unknown models and external clients cannot claim local model identity',async t=>{
  const hub=feeds()
  t.after(()=>hub.close())
  const task='Check workload readiness'
  const add=route=>hub.command('owner',{action:'add',config:{name:'Agent',type:'gateway',route}},
    status=>status)
  assert.equal(await add({task,local:true}),400)
  assert.equal(await add({task,local:true,modelId:'0'.repeat(64)}),422)
  assert.equal(await add({task,local:true,modelId:'/a/file.gguf'}),400)
  assert.equal(await add({local:false,modelId:'0'.repeat(64)}),400)
  assert.equal(await add({local:false,uid:'untrusted'}),400)
  assert.deepEqual(hub.snapshot('owner'),{sources:[],events:[],decisions:[]})
  assert.equal(await add({local:false}),201)
  assert.deepEqual(hub.snapshot('owner').sources[0].gateway.scope,[])
})

test('dynamic MCP discovery uses owner listings, binds each server and withholds on disconnect',async t=>{
  const {open,send,requests,source,up,origin,hold}=await setup(t)
  const add=name=>({action:'add',config:{type:'mcp',name,url:origin+'/provider'}})
  const {id:other}=await send(add('Second'))
  await send(add('Foreign'),'b')
  await until(()=>source(other)?.state==='Synced')
  const a=await open('Agent',true)
  const {tools}=await a.client.listTools()
  const reads=tools.filter(t=>t.title==='read_status')
  assert.deepEqual(reads.map(t=>t.annotations.title),['Provider','Second'])
  assert.notEqual(reads[0].name,reads[1].name)
  assert.deepEqual((await a.call('discover_workloads',{kind:'Deployment'})).structuredContent.workloads,[])
  assert.equal((await a.call('read_status')).isError,true)
  assert.equal((await a.call(reads[0].name,{a:'ignored'})).isError,true)
  const initial=a.call(reads[0].name)
  const gateway=()=>source(a.id).gateway
  await until(()=>gateway().request)
  assert.equal(requests.length,0)
  const approve=(server,trusted=true)=>send({id:a.id,execution:gateway().execution,request:gateway().request,
    action:'decision',decision:'approve',scope:{server,tool:'read_status',input:{},fields:['ready'],trusted}})
  assert.equal((await approve(other)).status,409)
  assert.equal((await approve(up,false)).status,400)
  assert.equal(requests.length,0)
  assert.equal((await approve(up)).status,200)
  assert.deepEqual((await initial).structuredContent,{ready:3})
  assert.deepEqual((await a.call(reads[0].name)).structuredContent,{ready:3})
  const block=hold()
  const waiting=a.call(reads[1].name)
  await until(()=>gateway().request)
  assert.equal(gateway().remote.server,other)
  assert.equal(requests.length,2)
  assert.equal((await approve(other)).status,200)
  await until(()=>requests.length===3)
  await send({action:'remove',id:other})
  block.resolve()
  assert.equal((await waiting).isError,true)
  // Only the source that went loses its read.
  assert.equal(gateway().state,'Active')
  assert.equal((await a.call(reads[1].name)).isError,true)
  assert.deepEqual((await a.call(reads[0].name)).structuredContent,{ready:3})
  assert.equal(requests.length,4)
  assert.ok(a.events().some(e=>e.operation==='Withheld'&&e.connection===other))
  assert.ok(!JSON.stringify(a.events()).includes('unapproved'))
})

test('local agent selects the connected MCP listing from a task and waits for owner fields',
  {skip:!process.env.PLAY_GATEWAY,timeout:35000},async t=>{
  const {send,source,up,requests}=await setup(t)
  const {planner:modelId}=await send({action:'models'})
  const {id,status}=await send({action:'add',config:{name:'Local',type:'gateway',
    route:{local:true,discover:[up],modelId,task:'Use the read_status tool from the Provider MCP server to check readiness.'}}})
  assert.equal(status,201)
  for(let n=0;n<500&&!source(id).gateway.request&&!source(id).gateway.closed;n++) await delay(40)
  const g=source(id).gateway
  assert.equal(g.requestedTool,'read_status',JSON.stringify(g))
  assert.equal(requests.length,0)
  const scope={server:up,tool:'read_status',input:{},fields:['ready'],trusted:true}
  assert.equal((await send({id,action:'decision',decision:'approve',request:g.request,execution:g.execution,scope})).status,200)
  await until(()=>source(id).gateway.closed)
  assert.equal(requests.length,1)
  assert.equal(source(id).gateway.released,1)
  await until(()=>source(id).state==='Ended')
  assert.deepEqual([g.supervised,g.problem],[true,undefined])
})

test('same-host fixed tool approvals and graph events retain the selected source',async t=>{
  const {open,send,origin,source,up}=await setup(t)
  const {id:second}=await send({action:'add',config:{type:'mcp',name:'Alternate',url:origin+'/provider'}})
  await until(()=>source(second)?.state==='Synced')
  for(const [server,name] of [[up,'Provider'],[second,'Alternate']]){
    const agent=await open('Reader '+name,false,server)
    const pending=agent.call()
    const view=()=>source(agent.id).gateway
    await until(()=>view().request)
    assert.equal(view().connection,name)
    await agent.approve()
    assert.deepEqual((await pending).structuredContent,{ready:3})
    assert.equal(view().grants[0].connection,name)
    for(const operation of ['Requested','Approved','Invoked','Released']){
      const row=agent.events().find(r=>r.operation===operation)
      assert.equal(row.connection,server)
      assert.equal(row.target,name)
    }
  }
})

test('a Job without a fixed completion target still releases its approved count',async t=>{
  const job={kind:'Job',name:'batch',namespace:'default',uid:'job-id'}
  const feed={id:'watch',name:'Watched jobs',type:'k8s',cluster:'local',context:'lab',items:[job]}
  const gateway=new Gateway({name:'Reader',dynamic:true},()=>{},()=>[feed])
  t.after(()=>gateway.dispose())
  gateway.state='Connected'
  gateway.connect=async()=>({callTool:async()=>({structuredContent:{count:3,desired:null,other:'private'}})})
  const call=(name,args)=>gateway.call({name,arguments:args},{signal:new AbortController().signal})
  await call('discover_workloads',{kind:'Job'})
  const read=call('job_completions',{source:feed.id,uid:job.uid})
  await until(()=>gateway.view().request)
  assert.ok(await gateway.decide('approve',gateway.view().request))
  assert.deepEqual((await read).structuredContent,{count:3,desired:null})
  assert.equal(gateway.view().sample,'3 succeeded · no fixed completion target')
})

test('all Kubernetes feeds of an execution share one client, and the loss of one feed does not close it',async t=>{
  const job=uid=>({kind:'Job',name:uid,namespace:'default',uid})
  let watches=['one','two'].map(id=>({id,name:id,type:'k8s',cluster:'local',context:'lab',items:[job(id)]}))
  const gateway=new Gateway({name:'Reader',dynamic:true},()=>{},()=>watches)
  t.after(()=>gateway.dispose())
  gateway.state='Connected'
  // Stands for the private kubectl process, so that the test sees who closes it.
  const held=Promise.withResolvers(),seen=[]
  gateway.clients.set('k8s',{client:{async close(){seen.push('closed')},async callTool({arguments:{uid}},_,{signal}){
    seen.push(uid)
    await Promise.race([held.promise,once(signal,'abort').then(()=>{throw Error('Aborted')})])
    return {structuredContent:{count:1,desired:1}}
  }}})
  const call=(name,args)=>gateway.call({name,arguments:args},{signal:new AbortController().signal})
  await call('discover_workloads',{kind:'Job'})
  const reads=[]
  for(const uid of ['one','two']){
    reads.push(call('job_completions',{source:uid,uid}))
    await until(()=>gateway.view().request)
    assert.ok(await gateway.decide('approve',gateway.view().request))
  }
  await until(()=>seen.length===2)
  watches=watches.slice(1)
  assert.equal(await gateway.lose('one'),true)
  assert.equal((await reads[0]).isError,true)
  held.resolve()
  assert.deepEqual((await reads[1]).structuredContent,{count:1,desired:1})
  assert.deepEqual(seen,['one','two'])
})
