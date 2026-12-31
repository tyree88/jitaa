import {test} from 'node:test'
import assert from 'node:assert/strict'
import {mkdtempSync,rmSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {Readable} from 'node:stream'
import {gzipSync} from 'node:zlib'
import {feeds} from '../server/feeds.mjs'
import {dashboardURL} from '../server/sources.mjs'
import {activity,calls,evidence,merge,paths,reach,record,selected} from '../features/live-graph/network.mjs'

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
  assert.deepEqual(hub.snapshot('b'),{sources:[],events:[],decisions:[]})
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
  assert.deepEqual(hub.snapshot('a'),{sources:[],events:[],decisions:[]})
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
  const gaps=()=>hub.snapshot('a').sources.map(s=>s.dropped)
  assert.deepEqual(gaps(),[22,0]) // 322 rows arrived.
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

test('a dropped row stays visible as a gap after a restart, and no later row takes the place of a removed one',async t=>{
  const folder=mkdtempSync(join(tmpdir(),'ea-gap-')),db=join(folder,'feed.sqlite')
  let hub=feeds(db)
  t.after(()=>{hub.close();rmSync(folder,{recursive:true})})
  const add=name=>run(hub,{action:'add',config:{type:'platform',name}})
  const a=await add('one'),b=await add('two')
  const batch=(from,count)=>Array.from({length:count},(_,i)=>({...span,spanId:(from+i).toString(16).padStart(16,'0')}))
  await push(hub,a.token,batch(1,290))
  await push(hub,b.token,batch(1,15))
  const gaps=()=>hub.snapshot('a').sources.map(s=>[s.name,s.dropped])
  assert.deepEqual(gaps(),[['one',5],['two',0]])
  hub.close()
  hub=feeds(db)
  assert.deepEqual(gaps(),[['one',5],['two',0]])
  await push(hub,a.token,batch(1000,1))
  assert.deepEqual(gaps(),[['one',6],['two',0]])
  await push(hub,b.token,batch(1000,1))
  const top=hub.snapshot('a').events[0].seq
  await run(hub,{action:'remove',id:b.id})
  await push(hub,a.token,batch(2000,1))
  assert.ok(hub.snapshot('a').events[0].seq>top)
  const {id}=await run(hub,{action:'add',config:{type:'gateway',name:'Reader',route:{local:false}}})
  const reader=feeds=>record({feeds,rows:feeds.events}).sources.find(s=>s.id===id)
  const live=()=>({...merge({events:[],decisions:[]},hub.snapshot('a')),state:'Connected'})
  assert.deepEqual(reader(live()).dropped,{events:0,decisions:0})
  hub.close()
  hub=feeds(db)
  // The engine's records of that execution went with the host, and the page must not say that there were none.
  assert.deepEqual([reader(live()).state.live,reader(live()).dropped],['Ended',{events:0,decisions:'unknown'}])
})

test('rows that arrive twice, late or with the call ID of another source keep every count right',()=>{
  const sources=['one','two'].map(id=>({id,name:id,type:'gateway',state:'Active',dropped:0,decisions:{dropped:0,since:0},
    gateway:{execution:id+' execution',grants:[]}}))
  const step=(source,seq,operation,more)=>({source,seq,at:seq,received:seq,kind:'Gateway',actor:source,target:'Provider',
    execution:source+' execution',call:'same call',operation,...more})
  const engine=(source,seq,operation)=>step(source,seq,operation,{kind:'Engine',result:'approved',assignment:source+' assignment'})
  const events=[step('one',1,'Requested'),step('two',2,'Requested'),step('one',4,'Invoked'),step('one',5,'Provider answered'),
    step('one',7,'Released'),step('two',8,'Blocked')]
  const decisions=[engine('one',3,'invoke'),engine('one',6,'release')]
  const read=(...messages)=>messages.reduce((feeds,m)=>merge(feeds,{sources,...m}),{events:[],decisions:[]})
  const whole=read({events:events.toReversed(),decisions:decisions.toReversed()})
  const once=rows=>rows.flatMap(row=>row.kind==='Engine'?{delta:[],decisions:[row]}:{delta:[row],decisions:[]})
  const all=[...events,...decisions]
  for(const order of [all,all.toReversed(),[...all,...all],[...all,...all.toReversed()]]) assert.deepEqual(read(...once(order)),whole)
  const view=feeds=>[...feeds.events,...feeds.decisions]
  const {calls:found}=record({feeds:{...whole,state:'Connected'},rows:view(whole)})
  assert.deepEqual(found.map(c=>[c.source,c.outcome,c.receipt,c.incomplete,c.phases.map(p=>p.seq)]),
    [['one','Released','unknown',false,[1,3,4,5,6,7]],['two','Blocked',undefined,false,[2,8]]])
  assert.deepEqual(calls([...view(whole),...view(whole)].reverse()),found)
  assert.deepEqual(paths(view(whole)).map(p=>[p.row.source,...[...p.edges.values()].map(e=>e.count)]).sort(),
    [['one',1,1,1,1,1,1],['two',1,1]])
  // A filter chooses the calls and does not cut their history.
  const visible=whole.events.filter(row=>row.operation==='Blocked')
  const part=record({feeds:{...whole,state:'Connected'},rows:view(whole),visible})
  assert.deepEqual([part.filtered,part.rows.length,part.calls.map(c=>[c.source,c.phases.length])],[true,1,[['two',2]]])
  // Without its first row a call is shown as incomplete, and one without an outcome is not a success.
  assert.deepEqual(calls(view(whole).filter(row=>![1,7].includes(row.seq))).map(c=>[c.outcome,c.incomplete]),[['Blocked',false],['unknown',true]])
})

test('a selection of a connection brings the records of the engine, and no report of a trace joins it',()=>{
  const row=(seq,kind,source,operation,more)=>({seq,kind,source,actor:source,operation,...more})
  const rows=[
    row(1,'Gateway','reader','Requested',{call:'a',connection:'mcp'}),
    row(2,'Engine','reader','approve',{assignment:'A'}),
    row(3,'Gateway','reader','Approved',{call:'a',connection:'mcp',assignment:'A'}),
    row(4,'Engine','reader','invoke',{call:'a',assignment:'A'}),
    row(5,'Gateway','reader','Released',{call:'a',connection:'mcp',assignment:'A'}),
    row(6,'Gateway','reader','Invoked',{call:'b',connection:'other',assignment:'B'}),
    row(7,'Engine','reader','invoke',{call:'b',assignment:'B'}),
    row(8,'Trace','app','reported',{call:'a',assignment:'A'}),
    row(9,'Kubernetes','cluster','Watched',{}),
    row(10,'Engine','second','end',{assignment:'C'}),
    row(11,'Gateway','reader','Requested',{call:'c',connection:'other'}),
  ].reverse()
  const pick=(selection,sources)=>selected(rows,selection,sources).map(r=>r.seq).sort((a,b)=>a-b)
  assert.deepEqual(pick({}),[1,2,3,4,5,6,7,8,9,10,11])
  assert.deepEqual(pick({source:'reader'}),[1,2,3,4,5,6,7,11])
  assert.deepEqual(pick({source:'mcp'}),[1,2,3,4,5])
  // An assignment that is live counts when the row that names its connection is gone.
  assert.deepEqual(pick({source:'mcp'},[{id:'second',gateway:{grants:[{source:'mcp',assignment:'C'}]}}]),[1,2,3,4,5,10])
  assert.deepEqual(pick({source:'mcp',call:'a'}),[1,2,3,4,5])
  assert.deepEqual(pick({call:'c'}),[11])
  assert.deepEqual(pick({source:'gone'}),[])
  const {open,last}=activity(rows,'reader')
  assert.deepEqual([open.map(r=>r.seq),last.seq],[[11,6],5])
})

test('each type of connection says what it can show and stop, and missing evidence stays unknown',()=>{
  assert.deepEqual(Object.fromEntries(Object.entries(reach).map(([type,r])=>[type,r.label])),{gateway:'Mediated',app:'Mediated · App key',k8s:'Mediated reads',
    mcp:'Mediated reads',a2a:'Directory only',aws:'Directory only · Proved with a fixture only',agent:'Reported only',platform:'Reported only'})
  // Only a mediated route has something to stop, and it says that a direct call goes on.
  for(const [type,{label,control}] of Object.entries(reach)){
    assert.equal(/A direct call .* is not affected/.test(control),label.startsWith('Mediated'),type)
    assert.equal(/^Nothing /.test(control),!label.startsWith('Mediated'),type)
  }
  const at=Date.UTC(2030,0,1,12),time='12:00:00.000 UTC',none='No reports received, activity unknown'
  for(const [source,said] of [
    [{type:'mcp',state:'Synced',updated:at},['Last data '+time,none]],
    [{type:'a2a',state:'Stale',updated:at},['Stale listing, last read '+time,none]],
    [{type:'k8s',state:'Connecting',updated:at},['Stale listing, last read '+time]], // A retry keeps the old records.
    [{type:'aws',state:'Failed'},['Listing failed',none]],
    [{type:'mcp',state:'Paused',lastTrace:at},['No current listing','Last report '+time]],
    [{type:'agent',state:'Awaiting traces'},[none]],
    [{type:'platform',state:'Traces received',lastTrace:at},['Last report '+time]],
    [{type:'gateway',state:'Active'},[]],
    [{type:'app',state:'Ready'},[]],
  ]) assert.deepEqual(evidence(source),said)
})

test('with many sources, changes that come together reach the page as one message with every row',async t=>{
  const hub=feeds()
  t.after(()=>hub.close())
  const {token}=await run(hub,{action:'add',config:{type:'agent',name:'Local reader'}})
  for(let i=0;i<24;i++) await run(hub,{action:'add',config:{type:'agent',name:'Other '+i}},i<12?'b':'c')
  const sent=[]
  let close
  hub.stream('a',{writeHead(){},flushHeaders(){},writableLength:0,write:text=>sent.push(text),once(_,done){close=done},end(){}})
  t.after(()=>close())
  for(let i=1;i<6;i++) await push(hub,token,[{...span,spanId:String(i).repeat(16)}])
  await new Promise(done=>setTimeout(done,150))
  const [first,...later]=sent.map(text=>JSON.parse(text.slice(6)))
  assert.equal(later.length,1)
  assert.equal(new Set(later[0].delta.map(row=>row.seq)).size,5)
  assert.equal(merge(first,later[0]).events.length,first.events.length+5)
})
