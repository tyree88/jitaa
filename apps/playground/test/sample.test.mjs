import {test} from 'node:test'
import assert from 'node:assert/strict'
import {createServer} from 'node:http'
import {once} from 'node:events'
import {feeds} from '../runtime/feeds.mjs'
import {samplePath,sampleTool} from '../runtime/sample.mjs'
import {until} from './until.mjs'

test('sample agents wait for their owner, and the end of one leaves the other reading',async t=>{
  let hub
  const server=createServer((req,res)=>{
    const reply=status=>{res.writeHead(status);res.end()}
    return req.url===samplePath?sampleTool(req,res,reply):hub.mcp(req,res,reply)
  }).listen(0,'127.0.0.1')
  await once(server,'listening')
  hub=feeds(':memory:','http://127.0.0.1:'+server.address().port)
  t.after(()=>{hub.close();server.closeAllConnections();server.close()})
  const send=(input,owner='a')=>hub.command(owner,input,(status,data)=>({status,...data}))
  const source=id=>hub.snapshot('a').sources.find(s=>s.id===id)
  const count=(id,operation)=>hub.snapshot('a').events.filter(e=>e.source===id&&e.operation===operation).length
  const waiting=id=>until('request of '+source(id).name,()=>source(id).state==='Needs approval')
  const approve=(id,owner)=>{
    const {execution,request,remote:{server,tool}}=source(id).gateway
    return send({action:'decision',decision:'approve',id,execution,request,
      scope:{server,tool,input:{},fields:['status'],trusted:true}},owner)
  }

  const added=[await send({action:'sample'}),await send({action:'sample'})]
  for(const reply of added) assert.deepEqual(Object.keys(reply),['status','id']) // The key stays on the host.
  const [a,b]=added.map(reply=>reply.id)
  assert.deepEqual(hub.snapshot('a').sources.map(s=>s.name),['Sample orders','Sample agent 1','Sample agent 2'])
  assert.deepEqual(hub.snapshot('b').sources,[])
  await Promise.all([waiting(a),waiting(b)])
  assert.equal(count(a,'Invoked')+count(b,'Invoked'),0)
  assert.equal((await approve(a,'b')).status,404)
  for(const id of [a,b]) assert.equal((await approve(id)).status,200)
  await until('first reads',()=>count(a,'Released')&&count(b,'Released'))
  assert.equal(hub.snapshot('a').events.find(e=>e.operation==='Released').fields,'status')

  const {execution,grants:[{assignment}]}=source(a).gateway
  assert.equal((await send({action:'decision',decision:'end',id:a,execution,assignment})).status,200)
  const before={a:count(a,'Invoked'),b:count(b,'Released')}
  await until('reads after the end',()=>count(a,'Blocked')&&count(b,'Released')>before.b)
  assert.equal(count(a,'Invoked'),before.a)
})
