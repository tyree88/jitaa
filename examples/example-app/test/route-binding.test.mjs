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
