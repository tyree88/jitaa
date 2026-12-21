import {test} from 'node:test'
import assert from 'node:assert/strict'
import {mkdtempSync,rmSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {Readable} from 'node:stream'
import {gzipSync} from 'node:zlib'
import {feeds} from '../runtime/feeds.mjs'
import {dashboardURL} from '../runtime/sources.mjs'
import {paths} from '../app/operations/network.mjs'

const run=(hub,input,owner='a')=>hub.command(owner,input,(status,result)=>({status,...result}))
const span={
  startTimeUnixNano:'1800000000000000000',endTimeUnixNano:'1800000000012500000',
  traceId:'1'.repeat(32),spanId:'1'.repeat(16),parentSpanId:'2'.repeat(16),
  attributes:[['gen_ai.tool.name','list_workloads'],['gen_ai.operation.name','execute_tool'],
    ['gen_ai.agent.name','Reader'],['gen_ai.input.messages','sensitive']]
      .map(([key,stringValue])=>({key,value:{stringValue}})),
  name:'sensitive',status:{code:2,message:'sensitive'},
}
async function push(hub,token,spans=[span]){
  const req=Readable.from([gzipSync(JSON.stringify({resourceSpans:[{scopeSpans:[{spans}]}]}))])
  req.headers={'content-type':'application/json','content-encoding':'gzip',authorization:'Bearer '+token}
  req.method='POST'
  const res={writeHead(status){this.status=status},end(){return this.status}}
  return (await hub.ingest(req,res,status=>status)) ?? res.status
}

test('source keys are write-only, scoped, durable and invalidated on rotation and disconnect',async t=>{
  const folder=mkdtempSync(join(tmpdir(),'ea-feeds-'))
  const db=join(folder,'feed.sqlite')
  let hub=feeds(db)
  t.after(()=>{hub.close();rmSync(folder,{recursive:true})})
  const {id,token}=await run(hub,{action:'add',config:{type:'agent',name:'Local reader'}})
  assert.equal(await push(hub,token),200)
  assert.equal(await push(hub,token),200)
  assert.equal(await push(hub,token,[{...span,spanId:'invalid'}]),400)
  const snapshot=hub.snapshot('a')
  assert.equal(snapshot.events.length,1)
  assert.equal(snapshot.events[0].duration,12.5)
  assert.equal(snapshot.events[0].result,'Error')
  assert.equal(snapshot.events[0].operation,'execute_tool')
  assert.equal(snapshot.events[0].parent,span.parentSpanId)
  assert.doesNotMatch(JSON.stringify(snapshot),/sensitive/)
  assert.ok(!JSON.stringify(snapshot).includes(token))
  assert.deepEqual(hub.snapshot('b'),{sources:[],events:[]})
  assert.equal((await run(hub,{action:'rotate',id},'b')).status,404)
  assert.equal((await run(hub,{action:'remove',id},'b')).status,404)
  hub.close()
  hub=feeds(db)
  assert.equal(hub.snapshot('a').events.length,1)
  assert.equal(await push(hub,token),200)
  const next=await run(hub,{action:'rotate',id})
  assert.equal(await push(hub,token),403)
  assert.equal(await push(hub,next.token),200)
  await run(hub,{action:'remove',id})
  assert.equal(await push(hub,next.token),403)
  assert.deepEqual(hub.snapshot('a'),{sources:[],events:[]})
})

test('a batch retains at most 300 events, keyed separately by source, trace and span',async t=>{
  const hub=feeds()
  t.after(()=>hub.close())
  const add=name=>run(hub,{action:'add',config:{type:'platform',name}})
  const a=await add('one'),b=await add('two')
  await push(hub,a.token,Array.from({length:320},(_,i)=>({...span,spanId:(i+1).toString(16).padStart(16,'0')})))
  await push(hub,a.token)
  await push(hub,b.token)
  const {events}=hub.snapshot('a')
  assert.equal(events.length,300)
  assert.equal(events[0].spanId,events[1].spanId)
  assert.equal(paths(events).length,2)
  assert.equal(paths([{source:'a',actor:'pod',uid:'old'},{source:'a',actor:'pod',uid:'new'}])[0].edges.size,2)
})

test('reject userinfo, private endpoints and untrusted kubeconfig paths',async t=>{
  const hub=feeds()
  t.after(()=>hub.close())
  for(const url of ['https://host/?credential=foo','http://private','https://10.1.0.11','https://[::1]','https://a:b@example.org/'])
    assert.throws(()=>dashboardURL(url))
  for(const config of [{type:'k8s',name:'kube',context:'lab',kind:'Deployment',namespace:'../other'},
    {type:'k8s',name:'kube',context:'lab',kind:'Pod',namespace:'default',path:'not allowed'},
    {type:'agent',name:'demo',token:'custom'}]) assert.equal((await run(hub,{action:'add',config})).status,400)
})

test('same-named trace actors on different pods keep separate paths and outcomes',()=>{
  const row={kind:'Trace',source:'otlp',actor:'Monitor',operation:'read',target:'checkout',podUid:'first',result:'OK'}
  const groups=paths([row,{...row,podUid:'second'},{...row,result:'Error'}])
  assert.equal(groups.length,2)
  assert.equal(groups[0].edges.size,2)
})
