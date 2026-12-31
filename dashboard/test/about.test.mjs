// What a process says about itself: it is shown and recorded as said, it stays as it was, and it opens nothing.
import {test} from 'node:test'
import assert from 'node:assert/strict'
import {createServer} from 'node:http'
import {once} from 'node:events'
import {spawn} from 'node:child_process'
import {createInterface} from 'node:readline'
import {fileURLToPath} from 'node:url'
import {about} from '../server/about.mjs'
import {feeds} from '../server/feeds.mjs'
import {sampleTool} from '../server/sample.mjs'
import {until} from './until.mjs'

test('only short and visible claims are taken, and a client without any still connects',()=>{
  const said=jitaa=>about({clientInfo:{name:'shop',version:'2'},_meta:{jitaa}},()=>'Shop · process 1')
  assert.deepEqual(about({},()=>{}),{})
  assert.deepEqual(about({clientInfo:{name:'a'.repeat(500)}},()=>{}),{})
  assert.deepEqual(said({user:' ana ',purpose:'Refund 1042'}),{client:'shop 2',user:'ana',purpose:'Refund 1042'})
  const parent=crypto.randomUUID()
  assert.deepEqual(said({parent}),{client:'shop 2',parent,parentName:'Shop · process 1'})
  for(const bad of [{user:''},{user:7},{user:'a'.repeat(81)},{user:'ana\nben'},{user:'ana\u202eben'},{user:'a\u200bna'},{purpose:'a'.repeat(201)},
    {parent:'process 1'},{role:'owner'},'ana',null]) assert.equal(said(bad),undefined,JSON.stringify(bad))
})

test('one agent works for several users, and the end of one user leaves the others',async t=>{
  let hub
  const server=createServer((req,res)=>{
    const reply=(status,data)=>{res.writeHead(status);res.end(data&&JSON.stringify(data))}
    return req.url==='/ops/mcp'?hub.mcp(req,res,reply):sampleTool(req,res,reply)
  }).listen(0,'127.0.0.1')
  await once(server,'listening')
  const origin='http://127.0.0.1:'+server.address().port,children=[]
  hub=feeds(':memory:',origin)
  t.after(()=>{children.forEach(c=>c.kill());hub.close();server.closeAllConnections();server.close()})
  const send=(input,owner='a')=>hub.command(owner,input,(status,data)=>({status,...data}))
  const source=id=>hub.snapshot('a').sources.find(s=>s.id===id)
  const tool=await send({action:'add',config:{type:'mcp',name:'Orders',url:origin+'/orders'}})
  await until('tools',()=>source(tool.id).state==='Synced')
  const app=await send({action:'add',config:{type:'app',name:'Shop',discover:[tool.id]}})
  const seen=await send({action:'add',config:{type:'mcp',name:'Orders',url:origin+'/orders'}},'b')
  await until('tools',()=>hub.snapshot('b').sources[0].state==='Synced')
  const other=await send({action:'add',config:{type:'app',name:'Other',discover:[seen.id]}},'b')

  // A process with the Python client. It says its number, and then reads each time we ask.
  const start=async(claims,token=app.token)=>{
    const child=spawn('python3',['-B','-u','-c',`
import json, sys
from jitaa_client import Agent
with Agent(**json.loads(sys.argv[1])) as agent:
    tool = next(t["name"] for t in agent.list_tools() if "order_status" in t["name"] + t.get("title", ""))
    print(agent.process)
    for _ in sys.stdin:
        try:
            print(json.dumps(agent.call_tool(tool)))
        except Exception as error:
            print(type(error).__name__)
`,JSON.stringify(claims)],{stdio:['pipe','pipe','inherit'],env:{PATH:process.env.PATH,PYTHONPATH:fileURLToPath(new URL('../../sdk/python',import.meta.url)),EA_MCP_GATEWAY:origin+'/ops/mcp',EA_MCP_KEY:token}})
    children.push(child)
    const lines=createInterface({input:child.stdout})[Symbol.asyncIterator]()
    const said=(await lines.next()).value
    return {process:said,on:()=>hub.snapshot('a').sources.find(s=>s.gateway?.execution===said),
      read:async()=>{child.stdin.write('\n');return (await lines.next()).value}}
  }
  const one=await start({name:'shop',version:'2',user:'ana',purpose:'Refund 1042'})
  const two=await start({user:'ana',parent:one.process}),three=await start({user:'ben'})
  assert.deepEqual(one.on().about,{client:'shop 2',user:'ana',purpose:'Refund 1042'})
  assert.deepEqual(two.on().about,{client:'ea-python 0.1.0',user:'ana',parent:one.process,parentName:'Shop · process 1'})
  // Another workspace learns nothing about a process that it names.
  await start({parent:one.process},other.token)
  assert.equal(hub.snapshot('b').sources.find(s=>s.app).about.parentName,undefined)

  // A claim opens nothing: the same user still needs an approval in each process.
  const approve=async p=>{
    await until('request',()=>p.on().state==='Needs approval')
    const {execution,request,remote:{server,tool}}=p.on().gateway
    return send({action:'decision',decision:'approve',id:p.on().id,execution,request,scope:{server,tool,input:{},fields:['status'],trusted:true}})
  }
  for(const p of [one,two,three]){
    const answer=p.read()
    assert.equal((await approve(p)).status,200)
    assert.equal(await answer,'{"status": "packed"}')
  }
  for(const {id,gateway} of hub.snapshot('a').sources.filter(s=>s.about?.user==='ana'))
    assert.equal((await send({action:'decision',decision:'revoke',id,execution:gateway.execution})).status,200)
  assert.deepEqual([await one.read(),await two.read(),await three.read()],['PermissionError','PermissionError','{"status": "packed"}'])

  const found=async query=>(await send({action:'history',query})).rows
  assert.ok((await found('ana released')).length===2&&(await found('ana')).every(r=>r.user==='ana'))
  assert.deepEqual((await found('1042')).map(r=>[r.operation,r.actor]),[['Registered','Shop · process 1']])

  // The processes that one started stay with it in the history.
  assert.deepEqual((await found(one.process+' registered')).filter(r=>r.parent===one.process).map(r=>r.execution),[two.process])

  const refused=await fetch(origin+'/ops/mcp',{method:'POST',headers:{Authorization:'Bearer '+app.token,'Content-Type':'application/json',Accept:'application/json, text/event-stream'},
    body:JSON.stringify({jsonrpc:'2.0',id:1,method:'initialize',params:{protocolVersion:'2025-11-25',capabilities:{},clientInfo:{name:'x',version:'1'},_meta:{jitaa:{user:'ana\nben'}}}})})
  assert.equal(refused.status,400)
  assert.equal(hub.snapshot('a').sources.filter(s=>s.app).length,3)
})
