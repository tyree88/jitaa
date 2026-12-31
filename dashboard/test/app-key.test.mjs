// An app that connects again and again with one key, and a tool that asks for an access token.
import {test} from 'node:test'
import assert from 'node:assert/strict'
import {createServer} from 'node:http'
import {once} from 'node:events'
import {randomBytes} from 'node:crypto'
import {Client} from '@modelcontextprotocol/sdk/client/index.js'
import {StreamableHTTPClientTransport} from '@modelcontextprotocol/sdk/client/streamableHttp.js'
import {feeds} from '../server/feeds.mjs'
import {sampleTool} from '../server/sample.mjs'
import {until} from './until.mjs'

test('an app keeps its key, the owner approves each run, and the end of the key ends every run',async t=>{
  const secret=randomBytes(16).toString('hex'),refused=[]
  let hub
  const server=createServer((req,res)=>{
    const reply=(status,data)=>{res.writeHead(status);res.end(data&&JSON.stringify(data))}
    if(req.url==='/ops/mcp') return hub.mcp(req,res,reply)
    if(req.headers.authorization!=='Bearer '+secret){refused.push(req.url);return reply(401)}
    return sampleTool(req,res,reply)
  }).listen(0,'127.0.0.1')
  await once(server,'listening')
  const origin='http://127.0.0.1:'+server.address().port
  hub=feeds(':memory:',origin)
  const clients=[]
  t.after(async()=>{
    await Promise.all(clients.map(c=>c.close().catch(()=>{})))
    hub.close();server.closeAllConnections();server.close()
  })
  const send=(input,owner='a')=>hub.command(owner,input,(status,data)=>({status,...data}))
  const sources=()=>hub.snapshot('a').sources
  const source=id=>sources().find(s=>s.id===id)
  const runs=app=>sources().filter(s=>s.app===app)
  const connect=async key=>{
    const client=new Client({name:'shop',version:'1'})
    const transport=new StreamableHTTPClientTransport(new URL(origin+'/ops/mcp'),{requestInit:{headers:{Authorization:'Bearer '+key}}})
    await client.connect(transport)
    clients.push(client)
    return client
  }
  const read=async client=>client.callTool({name:(await client.listTools()).tools.find(t=>/order_status/.test(t.name+t.title)).name,arguments:{}})
  const approve=async run=>{
    await until('request',()=>source(run).state==='Needs approval')
    const {execution,request,remote:{server,tool}}=source(run).gateway
    return send({action:'decision',decision:'approve',id:run,execution,request,scope:{server,tool,input:{},fields:['status'],trusted:true}})
  }

  // Without the right token there is no tool, and nobody gets the token back.
  const wrong=await send({action:'add',config:{type:'mcp',name:'Closed',url:origin+'/closed'}})
  await until('refusal',()=>source(wrong.id).problem)
  assert.ok(refused.includes('/closed'))
  const tool=await send({action:'add',config:{type:'mcp',name:'Orders',url:origin+'/orders',token:secret}})
  await until('tools',()=>source(tool.id).state==='Synced')

  const {status,id:app,token:key}=await send({action:'add',config:{type:'app',name:'Shop',discover:[tool.id]}})
  assert.equal(status,201)
  assert.match(key,/^ea_app_[0-9a-f]{64}$/)
  const one=await connect(key),two=await connect(key)
  const [a,b]=runs(app).map(s=>s.id)
  assert.deepEqual(runs(app).map(s=>s.name),['Shop · process 1','Shop · process 2'])

  // The approval of one run gives the other nothing.
  const first=read(one)
  assert.equal((await approve(a)).status,200)
  assert.deepEqual((await first).structuredContent,{status:'packed'})
  const second=read(two)
  await until('own request',()=>source(b).state==='Needs approval')
  assert.equal(source(b).gateway.grants.length,0)

  // The end of one run leaves the key and the other run.
  const end=id=>send({action:'decision',decision:'revoke',id,execution:source(id).gateway.execution})
  assert.equal((await end(a)).status,200)
  await assert.rejects(read(one))
  assert.equal((await approve(b)).status,200)
  assert.deepEqual((await second).structuredContent,{status:'packed'})
  assert.ok(!JSON.stringify([hub.snapshot('a')]).includes(secret))
  assert.ok(!JSON.stringify([hub.snapshot('a')]).includes(key))

  // Another app cannot take over a session.
  const other=await send({action:'add',config:{type:'app',name:'Other',discover:[tool.id]}})
  const taken=await fetch(origin+'/ops/mcp',{method:'POST',body:JSON.stringify({jsonrpc:'2.0',id:9,method:'tools/list'}),headers:{
    Authorization:'Bearer '+other.token,'Content-Type':'application/json',Accept:'application/json, text/event-stream','mcp-session-id':two.transport.sessionId}})
  assert.equal(taken.status,403)

  await connect(key)

  // A new key ends what the old one opened.
  const {token:fresh}=await send({action:'rotate',id:app})
  assert.ok(runs(app).every(s=>s.gateway.closed))
  await assert.rejects(connect(key))
  await assert.rejects(read(two))
  const three=await connect(fresh)
  assert.equal(runs(app).length,2) // The last one that ended, and this one.
  const history=()=>hub.snapshot('a').events.filter(e=>e.actor.startsWith('Shop'))
  assert.deepEqual(history().filter(e=>e.operation==='Released').map(e=>[e.source,e.actor]),[[app,'Shop · process 2'],[app,'Shop · process 1']])

  // One app cannot open more and more.
  for(let i=0;i<99;i++) await connect(fresh)
  await assert.rejects(connect(fresh),e=>e.code===429||/429/.test(e.message))

  assert.equal((await send({action:'remove',id:app},'b')).status,404)
  assert.equal((await send({action:'remove',id:app})).status,200)
  await assert.rejects(read(three))
  await assert.rejects(connect(fresh))
  assert.deepEqual(runs(app),[])
  assert.deepEqual(history(),[])
})
