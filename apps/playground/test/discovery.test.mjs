// Worker discovery (#205 / OPS04): a worker finds only the connections that the owner named for it. Hidden, unknown and
// stale entries look the same to it, and a listing gives no read. A Python SDK process and a plain MCP client ask through
// the real gateway. Two MCP servers on loopback count their calls. The workload listing holds made-up names, in the place
// where the host keeps what it read from the local cluster.
import {test} from 'node:test'
import assert from 'node:assert/strict'
import {createServer} from 'node:http'
import {spawn} from 'node:child_process'
import {randomUUID} from 'node:crypto'
import {once} from 'node:events'
import {createInterface} from 'node:readline'
import {setTimeout as delay} from 'node:timers/promises'
import {fileURLToPath} from 'node:url'
import {McpServer} from '@modelcontextprotocol/sdk/server/mcp.js'
import {StreamableHTTPServerTransport} from '@modelcontextprotocol/sdk/server/streamableHttp.js'
import {Client} from '@modelcontextprotocol/sdk/client/index.js'
import {StreamableHTTPClientTransport} from '@modelcontextprotocol/sdk/client/streamableHttp.js'
import {feeds} from '../runtime/feeds.mjs'

const sdk=fileURLToPath(new URL('../../../sdk/python',import.meta.url))
const python=`
import json, sys
from ephemeral_agents import Agent
with Agent() as agent:
    for line in sys.stdin:
        name, args = json.loads(line)
        try:
            print(json.dumps({"ok": agent.call_tool(name, args) if name else agent.list_tools()}), flush=True)
        except Exception as error:
            print(json.dumps({"error": type(error).__name__ + ": " + str(error)}), flush=True)
`
async function until(what,fn){
  for(const end=Date.now()+10000;Date.now()<end;await delay(10)) if(await fn()) return
  throw Error('Timed out: '+what)
}
const workload=(name,kind='Deployment')=>({uid:randomUUID(),kind,name,namespace:'shop'})

async function setup(t){
  const calls={read_orders:0,read_docs:0}
  const server=createServer(async(req,res)=>{
    const tool={'/orders':'read_orders','/docs':'read_docs'}[req.url]
    if(!tool) return hub.mcp(req,res,status=>{res.writeHead(status);res.end()})
    const service=new McpServer({name:'Provider',version:'1'})
    service.registerTool(tool,{annotations:{readOnlyHint:true}},()=>{
      calls[tool]++
      return {content:[],structuredContent:{status:'ready'}}
    })
    const transport=new StreamableHTTPServerTransport({sessionIdGenerator:undefined,enableJsonResponse:true})
    res.on('close',()=>service.close())
    await service.connect(transport)
    await transport.handleRequest(req,res)
  }).listen(0,'127.0.0.1')
  await once(server,'listening')
  const origin='http://127.0.0.1:'+server.address().port,hub=feeds(':memory:',origin)
  t.after(()=>{hub.close();server.closeAllConnections();server.close()})
  const catalog={context:'lab-cluster',observedAt:Date.now(),items:[workload('checkout'),workload('billing'),workload('nightly','Job')]}
  const send=(input,owner='a')=>hub.command(owner,input,(status,data)=>({status,...data}),()=>catalog)
  const sources=()=>hub.snapshot('a').sources,source=id=>sources().find(s=>s.id===id)
  async function connect(name,path){
    const {id}=await send({action:'add',config:{name,type:'mcp',url:origin+path}})
    await until(name,()=>source(id).state==='Synced')
    return id
  }
  const orders=await connect('Orders','/orders'),docs=await connect('Docs','/docs')
  async function register(name,discover){
    const {id,credential,status}=await send({action:'add',config:{name,type:'gateway',route:{local:false,...(discover&&{discover})}}})
    assert.equal(status,201)
    return {id,credential,execution:source(id).gateway.execution,
      events:()=>hub.snapshot('a').events.filter(e=>e.source===id)}
  }
  // Both give what the worker saw, as text.
  async function plain(name,discover){
    const {credential,...agent}=await register(name,discover)
    const client=new Client({name:'plain',version:'1'})
    t.after(()=>client.close())
    await client.connect(new StreamableHTTPClientTransport(new URL(origin+'/ops/mcp'),{requestInit:{headers:{authorization:'Bearer '+credential}}}))
    return {...agent,list:async()=>JSON.stringify(await client.listTools()),
      call:async(name,args={})=>JSON.stringify(await client.callTool({name,arguments:args}))}
  }
  async function process_(name,discover){
    const {credential,...agent}=await register(name,discover)
    const child=spawn('python3',['-B','-u','-c',python],{stdio:['pipe','pipe','inherit'],
      env:{PATH:process.env.PATH,PYTHONPATH:sdk,EA_MCP_GATEWAY:origin+'/ops/mcp',EA_MCP_KEY:credential}})
    t.after(()=>child.kill())
    const lines=createInterface({input:child.stdout})[Symbol.asyncIterator]()
    const ask=async(...row)=>{child.stdin.write(JSON.stringify(row)+'\n');return (await lines.next()).value}
    return {...agent,list:()=>ask(null,{}),call:(name,args={})=>ask(name,args)}
  }
  return {calls,catalog,send,source,orders,docs,plain,process:process_}
}
const names=text=>[...text.matchAll(/"name": ?"([^"]+)"/g)].map(m=>m[1])
const mcp=text=>names(text).filter(name=>name.startsWith('mcp_'))

for(const [first,second] of [['process','plain'],['plain','process']])
test('two workers find only what the owner named for each, and a hidden entry looks like an unknown one · '+first+' and '+second,async t=>{
  const all=await setup(t),{calls,catalog,orders,docs}=all
  const a=await all[first]('A',[orders,'lab']),b=await all[second]('B',[docs]),none=await all[second]('None')
  const [seenA,seenB,seenNone]=[await a.list(),await b.list(),await none.list()]
  const has=(text,...words)=>words.map(word=>text.includes(word))
  assert.deepEqual(has(seenA,'read_orders','Orders','lab-cluster','deployment_readiness','read_docs','Docs',docs),[true,true,true,true,false,false,false])
  assert.deepEqual(has(seenB,'read_docs','Docs','read_orders','Orders',orders,'lab-cluster','deployment_readiness','job_completions'),[true,true,...Array(6).fill(false)])
  // Without a permission there is one empty question and no hint of what else exists.
  assert.deepEqual(names(seenNone),['discover_workloads'])
  assert.deepEqual(has(seenNone,'Orders','Docs',orders,docs,'lab-cluster','read_'),Array(6).fill(false))

  // The same listing of workloads, asked by each.
  const found=(worker,kind='Deployment')=>worker.call('discover_workloads',{kind})
  const [ofA,ofB,ofNone]=[await found(a),await found(b),await found(none)]
  assert.deepEqual(has(ofA,'checkout','billing','nightly'),[true,true,false])
  assert.equal(ofB,ofNone)
  assert.deepEqual(has(ofB,'checkout','billing','lab','cluster'),Array(4).fill(false))

  // A real name that is hidden and a name that does not exist get the same reply.
  const {uid}=catalog.items[0]
  assert.equal(await b.call(mcp(seenA)[0]),await b.call('mcp_'+'0'.repeat(20)))
  assert.equal(await b.call('deployment_readiness',{uid}),await b.call('deployment_readiness',{uid:randomUUID()}))
  assert.equal(await b.call('deployment_readiness',{uid,source:'lab'}),await b.call('deployment_readiness',{uid,source:randomUUID()}))
  assert.equal(await a.call(mcp(seenB)[0]),await a.call('mcp_'+'0'.repeat(20)))

  // A stale listing looks like none.
  catalog.observedAt=Date.now()-60000
  assert.equal(await a.call('discover_workloads',{kind:'StatefulSet'}),await a.call('discover_workloads',{kind:'Deployment'}))
  assert.deepEqual(has(await a.list(),'lab-cluster','deployment_readiness','read_orders'),[false,false,true])

  // The owner sees each discovery. Nobody asked for a read, and no provider was called.
  assert.ok(a.events().some(e=>e.operation==='Discovered'&&e.connection==='lab'&&e.count===2))
  assert.deepEqual(b.events().filter(e=>e.operation==='Discovered').map(e=>e.connection).filter(id=>id!==docs),[])
  for(const worker of [a,b,none]) assert.deepEqual(worker.events().filter(e=>['Waiting for approval','Approved','Invoked','Released'].includes(e.operation)),[])
  assert.deepEqual(calls,{read_orders:0,read_docs:0})
})

test('a worker proposes one workload that nobody selected before, and learns its identity only',async t=>{
  const {plain,source,send,catalog}=await setup(t)
  const a=await plain('A',['lab'])
  await a.list()
  const {structuredContent:{workloads}}=JSON.parse(await a.call('discover_workloads',{kind:'Deployment'}))
  assert.deepEqual(workloads.map(w=>Object.keys(w).sort()),Array(2).fill(['cluster','connection','kind','name','namespace','source','uid']))
  const {uid}=workloads.find(w=>w.name==='checkout')
  const pending=a.call('deployment_readiness',{uid})
  await until('the request',()=>source(a.id).state==='Needs approval')
  const {request,requestedTool,target,grants}=source(a.id).gateway
  assert.deepEqual([uid,requestedTool,target,grants],[catalog.items[0].uid,'deployment_readiness','shop/checkout',[]])
  assert.equal((await send({action:'decision',decision:'deny',id:a.id,execution:a.execution,request})).status,200)
  assert.equal(JSON.parse(await pending).isError,true)
  assert.deepEqual(a.events().filter(e=>['Approved','Invoked','Released'].includes(e.operation)),[])
})

test('the owner names connections by ID, and a name of another workspace shows nothing',async t=>{
  const {send,plain,orders}=await setup(t)
  const add=(discover,owner)=>send({action:'add',config:{name:'X'+randomUUID(),type:'gateway',route:{local:false,discover}}},owner)
  for(const wrong of ['all',['*'],[null],[orders,'other'],Array(18).fill(orders)]) assert.equal((await add(wrong)).status,400)
  assert.equal((await add([orders],'b')).status,201)
  const blind=await plain('Blind',[randomUUID()]),none=await plain('None')
  assert.equal(await blind.list(),await none.list())
})
