import {test} from 'node:test'
import assert from 'node:assert/strict'
import {createServer} from 'node:http'
import {once} from 'node:events'
import {setTimeout as delay} from 'node:timers/promises'
import {feeds} from '../runtime/feeds.mjs'
import {listWorkloads} from '../runtime/research.mjs'

test('real Python SDK and Qwen use the private kind MCP server and lose access mid-watch',
  {skip:!process.env.PLAY_GATEWAY,timeout:90000},async t=>{
  const server=createServer((req,res)=>hub.mcp(req,res,status=>{res.writeHead(status);res.end()}))
  server.listen(0,'127.0.0.1')
  await once(server,'listening')
  const origin='http://127.0.0.1:'+server.address().port
  const hub=feeds(':memory:',origin)
  t.after(()=>{hub.close();server.closeAllConnections();server.close()})
  const catalog=await listWorkloads()
  const target=catalog.items.find(t=>t.kind==='Deployment'&&t.name==='ea-checkout'&&t.namespace==='default')
  assert.ok(target,'Leave the local lab checkout deployment unhealthy for this test')
  const command=input=>hub.command('owner',input,(status,body)=>({status,...body}),()=>catalog)
  const {models}=await command({action:'models'})
  const selected=models.find(m=>m.name==='Qwen3 4B Instruct 2507')
  assert.ok(selected)
  const {id}=await command({action:'add',config:{name:'Readiness',type:'gateway',route:{task:"Monitor the readiness of deployment ea-checkout in default",local:true,modelId:selected.id}}})
  const snapshot=()=>hub.snapshot('owner')
  const events=()=>snapshot().events
  async function wait(predicate){
    for(let i=0;i<1000;i++){
      if(predicate()) return
      if(snapshot().sources[0].gateway.closed) break
      await delay(50)
    }
    throw Error(JSON.stringify(events().map(e=>[e.operation,e.tool])))
  }
  const execution=snapshot().sources[0].gateway.execution
  const decide=decision=>command({id,execution,action:'decision',decision,request:snapshot().sources[0].gateway.request})
  await wait(()=>snapshot().sources[0].state==='Needs approval')
  assert.ok(!events().some(e=>e.operation==='Invoked'))
  assert.equal(snapshot().sources[0].gateway.model,selected.name)
  assert.ok(events().every(e=>e.model===selected.name && e.modelId===selected.id))
  assert.equal((await decide('approve')).status,200)
  const first=events().find(e=>e.operation==='Approved').call
  await wait(()=>snapshot().sources[0].state==='Needs approval')
  assert.equal(snapshot().sources[0].gateway.requestedTool,'watch_deployment')
  // A repeated approval is accepted and approves nothing else.
  assert.equal((await command({id,execution,request:first,action:'decision',decision:'approve'})).status,200)
  assert.equal(snapshot().sources[0].state,'Needs approval')
  assert.equal((await decide('approve')).status,200)
  await wait(()=>events().some(e=>e.operation==='Invoked'&&e.tool==='watch_deployment'))
  assert.equal(snapshot().sources[0].gateway.sample,'0 / 1 ready')
  assert.equal((await decide('revoke')).status,200)
  for(let i=0;i<50&&!events().some(e=>e.operation==='Withheld');i++) await delay(30)
  assert.ok(events().some(e=>e.operation==='Withheld'&&e.tool==='watch_deployment'))
  assert.ok(!events().some(e=>e.operation==='Released'&&e.tool==='watch_deployment'))
  assert.equal(snapshot().sources[0].state,'Revoked')
  const samples=events().filter(e=>e.measurement)
  assert.equal(samples.length,1)
  const [sample]=samples
  assert.equal(sample.operation,'Released')
  assert.equal(sample.uid,target.uid)
  assert.equal(sample.measurement,'0 / 1 ready')
  assert.deepEqual(events().filter(e=>e.call===sample.call).reverse().map(e=>e.operation),
    ['Requested','Waiting for approval','Approving','Approved','Invoked','Provider answered','Released'])
})

test('live discovery releases identities only, and a second UID needs a distinct owner decision',
  {skip:!process.env.PLAY_GATEWAY,timeout:30000},async t=>{
  const {Client}=await import('@modelcontextprotocol/sdk/client/index.js')
  const {StreamableHTTPClientTransport}=await import('@modelcontextprotocol/sdk/client/streamableHttp.js')
  const server=createServer((req,res)=>hub.mcp(req,res,status=>{res.writeHead(status);res.end()}))
  server.listen(0,'127.0.0.1')
  await once(server,'listening')
  const origin='http://127.0.0.1:'+server.address().port
  const hub=feeds(':memory:',origin)
  const client=new Client({name:'Task agent',version:'1'})
  t.after(async()=>{await client.close();hub.close();server.closeAllConnections();server.close()})
  const catalog=await listWorkloads()
  const command=input=>hub.command('owner',input,(status,data)=>({status,...data}),()=>catalog)
  const {id,credential}=await command({action:'add',config:{name:'Discovery',type:'gateway',route:{local:false,discover:['lab']}}})
  await client.connect(new StreamableHTTPClientTransport(new URL(origin+'/ops/mcp'),{requestInit:{
    headers:{authorization:'Bearer '+credential}}}))
  const view=()=>hub.snapshot('owner').sources[0].gateway
  const decide=(decision,request)=>command({action:'decision',id,execution:view().execution,decision,request})
  const read=uid=>client.callTool({name:'deployment_readiness',arguments:{uid}})
  const discover=()=>client.callTool({name:'discover_workloads',arguments:{kind:'Deployment'}})
  const [known]=(await listWorkloads('Deployment')).items
  assert.equal((await read(known.uid)).isError,true)
  const {workloads}=(await discover()).structuredContent
  assert.ok(workloads.length>=2)
  for(const item of workloads) assert.deepEqual(Object.keys(item).sort(),['cluster','connection','kind','name','namespace','source','uid'])
  assert.equal((await read('absent')).isError,true)
  assert.equal((await client.callTool({name:'deployment_readiness',arguments:{uid:known.uid,namespace:known.namespace}})).isError,true)
  assert.equal((await client.callTool({name:'pod_restarts',arguments:{uid:known.uid}})).isError,true)
  assert.equal(view().invoked,0)
  assert.deepEqual(view().grants,[])
  const pending=async uid=>{
    for(let n=0;n<100;n++){
      const record=view()
      if(record.state==='Needs approval'&&record.uid===uid) return record.request
      await delay(20)
    }
    throw Error('Missing decision for '+uid)
  }
  const [a,b]=workloads
  const first=read(a.uid)
  const request=await pending(a.uid)
  const second=read(b.uid)
  assert.equal((await decide('approve')).status,409)
  assert.equal((await decide('approve',request)).status,200)
  assert.ok((await first).structuredContent)
  const next=await pending(b.uid)
  assert.notEqual(next,request)
  assert.equal((await decide('approve',request)).status,200)
  assert.equal((await decide('deny',request)).status,409)
  assert.equal(view().request,next)
  assert.equal(view().invoked,1)
  assert.ok((await read(a.uid)).structuredContent)
  assert.equal(view().request,next)
  assert.equal((await decide('revoke')).status,200)
  assert.equal((await second).isError,true)
  assert.equal((await discover()).isError,true)
  assert.equal((await read(a.uid)).isError,true)
  assert.equal(view().invoked,2)
  assert.equal(view().released,2)
})

test('dashboard namespace watches and host contexts stay separate even with identical UIDs',
  {skip:!process.env.PLAY_GATEWAY,timeout:30000},async t=>{
  // Use the existing lab under two context selectors, without provisioning a cluster.
  const {fileURLToPath}=await import('node:url')
  const previous=process.env.KUBECONFIG
  process.env.KUBECONFIG=fileURLToPath(new URL('../../../.scratch/operations/kubeconfig',import.meta.url))
  t.after(()=>{if(previous===undefined) delete process.env.KUBECONFIG
    else process.env.KUBECONFIG=previous})
  const {Client}=await import('@modelcontextprotocol/sdk/client/index.js')
  const {StreamableHTTPClientTransport}=await import('@modelcontextprotocol/sdk/client/streamableHttp.js')
  const server=createServer((req,res)=>hub.mcp(req,res,status=>{res.writeHead(status);res.end()}))
  server.listen(0,'127.0.0.1')
  await once(server,'listening')
  const origin='http://127.0.0.1:'+server.address().port
  const hub=feeds(':memory:',origin)
  const client=new Client({name:'Feed agent',version:'1'})
  t.after(async()=>{await client.close();hub.close();server.closeAllConnections();server.close()})
  const command=input=>hub.command('owner',input,(status,data)=>({status,...data}))
  const source=id=>hub.snapshot('owner').sources.find(s=>s.id===id)
  const {contexts}=await command({action:'contexts'})
  const watch=async(name,context)=>{
    const {id,status}=await command({action:'add',config:{type:'k8s',context,name,kind:'Deployment',namespace:'default'}})
    assert.equal(status,201)
    for(let i=0;i<200&&!source(id)?.records;i++) await delay(25)
    assert.ok(source(id).records.length)
    return id
  }
  const first=await watch('Lab feed','lab')
  const second=await watch('Host feed','host/'+contexts.lab)
  const alternate=await watch('Alternate lab feed','lab')
  const {id,credential}=await command({action:'add',config:{name:'Reader',type:'gateway',route:{local:false,discover:['lab',first,second,alternate]}}})
  await client.connect(new StreamableHTTPClientTransport(new URL(origin+'/ops/mcp'),{requestInit:{
    headers:{authorization:'Bearer '+credential}}}))
  const discover=kind=>client.callTool({name:'discover_workloads',arguments:{kind}})
  assert.deepEqual((await discover('Pod')).structuredContent.workloads,[])
  const {workloads}=(await discover('Deployment')).structuredContent
  assert.ok(workloads.every(t=>t.namespace==='default'))
  const {uid}=workloads[0]
  assert.deepEqual(workloads.filter(t=>t.uid===uid).map(t=>t.source),[first,second,alternate])
  const directory=(await client.listTools()).tools.find(t=>t.name==='discover_workloads')
  const group=id=>directory._meta.connections.find(c=>c.id===id).contextGroup
  assert.equal(group(first),group(alternate))
  assert.notEqual(group(first),group(second))
  const read=source=>client.callTool({name:'deployment_readiness',arguments:{uid,source}})
  assert.equal((await read()).isError,true)
  const pending=read(second)
  const view=()=>source(id).gateway
  for(let i=0;i<100&&!view().request;i++) await delay(20)
  assert.equal(view().connection,'Host feed')
  assert.equal(view().invoked,0)
  const approve=request=>command({action:'decision',id,execution:view().execution,request,decision:'approve'})
  const original=view().request
  assert.equal((await approve(original)).status,200)
  assert.ok((await pending).structuredContent)
  const another=read(first)
  for(let i=0;i<100&&!view().request;i++) await delay(20)
  assert.equal((await approve(original)).status,200)
  assert.equal(view().state,'Needs approval')
  assert.equal(view().connection,'Lab feed')
  assert.equal(view().invoked,1)
  await command({action:'remove',id:first})
  assert.equal((await another).isError,true)
  assert.equal(view().state,'Active')
  assert.deepEqual(view().grants.map(g=>g.source),[second])
})
