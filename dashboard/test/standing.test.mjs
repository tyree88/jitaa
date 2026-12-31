// A read that the owner approves for every process of an app: who gets it, for how long, and what ends it.
import {test} from 'node:test'
import assert from 'node:assert/strict'
import {createServer} from 'node:http'
import {once} from 'node:events'
import {randomUUID} from 'node:crypto'
import {mkdtempSync,rmSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {McpServer} from '@modelcontextprotocol/sdk/server/mcp.js'
import {Client} from '@modelcontextprotocol/sdk/client/index.js'
import {StreamableHTTPClientTransport} from '@modelcontextprotocol/sdk/client/streamableHttp.js'
import {StreamableHTTPServerTransport} from '@modelcontextprotocol/sdk/server/streamableHttp.js'
import {z} from 'zod'
import {feeds} from '../server/feeds.mjs'
import {until} from './until.mjs'

async function setup(t,file,names=['order_status','stock']){
  let hub,calls=0,text='Status',held
  const server=createServer(async(req,res)=>{
    const reply=(status,data)=>{res.writeHead(status);res.end(data&&JSON.stringify(data))}
    if(req.url==='/ops/mcp') return hub.mcp(req,res,reply)
    const mcp=new McpServer({name:'Orders',version:'1'})
    for(const name of names) mcp.registerTool(name,{description:text,annotations:{readOnlyHint:true},inputSchema:{order:z.string().optional()},outputSchema:{status:z.string(),email:z.string()}},
      async input=>{calls++;await held;return {structuredContent:{status:input.order==='1042'?'shipped':'packed',email:'x@example.com'},content:[]}})
    const transport=new StreamableHTTPServerTransport({sessionIdGenerator:undefined,enableJsonResponse:true})
    res.on('close',()=>mcp.close())
    await mcp.connect(transport)
    return transport.handleRequest(req,res)
  }).listen(0,'127.0.0.1')
  await once(server,'listening')
  const origin='http://127.0.0.1:'+server.address().port,clients=[]
  hub=feeds(file,origin)
  const send=(input,owner='a',actor)=>hub.command(owner,input,(status,data)=>({status,...data}),undefined,undefined,actor)
  const sources=()=>hub.snapshot('a').sources,source=id=>sources().find(s=>s.id===id)
  t.after(async()=>{
    await Promise.all(clients.map(c=>c.close().catch(()=>{})))
    hub.close();server.closeAllConnections();server.close()
  })
  return {send,sources,source,
    get calls(){return calls},
    change(value){text=value},
    hold(){const {promise,resolve}=Promise.withResolvers();held=promise;return ()=>{held=undefined;resolve()}},
    restart(){hub.close();hub=feeds(file,origin)},
    async tool(){
      const {id}=await send({action:'add',config:{type:'mcp',name:'Orders',url:origin+'/orders'}})
      await until('tools',()=>source(id).state==='Synced')
      return id
    },
    app:(name,discover)=>send({action:'add',config:{type:'app',name,discover}}),
    async connect(app,key){
      const client=new Client({name:'shop',version:'1'}),before=new Set(sources().map(s=>s.id))
      await client.connect(new StreamableHTTPClientTransport(new URL(origin+'/ops/mcp'),{requestInit:{headers:{Authorization:'Bearer '+key}}}))
      clients.push(client)
      const {id}=sources().find(s=>s.app===app&&!before.has(s.id)),list=async()=>new Map((await client.listTools()).tools.map(t=>[t.title,t.name]))
      let names=await list()
      return {id,client,relist:async()=>{names=await list()},view:()=>source(id),read:async(tool='order_status')=>(await client.callTool({name:names.get(tool),arguments:{}})).structuredContent}
    },
    async approve(run,more={},actor){
      await until('request',()=>source(run.id).state==='Needs approval')
      const {execution,request,remote:{server,tool}}=source(run.id).gateway
      return send({action:'decision',decision:'approve',id:run.id,execution,request,scope:{server,tool,input:{},fields:['status'],trusted:true},...more},'a',actor)
    }}
}
const packed={status:'packed'}

test('an approval for every process answers those that wait and those that connect later, until the owner stops it',async t=>{
  const s=await setup(t,':memory:'),tool=await s.tool()
  const {id:app,token:key}=await s.app('Shop',[tool]),{id:other,token:second}=await s.app('Other',[tool])
  const [one,two]=[await s.connect(app,key),await s.connect(app,key)],reads=[one.read(),two.read()]

  // Only the listed times, only with an approval, and only for an app.
  for(const standing of [0,-1,60,1e9,'3600',null]) assert.equal((await s.approve(one,{standing})).status,400)
  assert.equal((await s.approve(one,{decision:'deny',standing:3600})).status,400)
  assert.equal((await s.approve(one,{standing:3600},{principal:'ada'})).status,200)
  assert.deepEqual(await Promise.all(reads),[packed,packed])
  const [rule]=s.source(app).allow
  assert.deepEqual([rule.tool,rule.fields,rule.by,rule.until>Date.now()+3500e3],['order_status',['status'],'ada',true])
  assert.ok(!('input' in rule)&&!('key' in rule))

  // A new process gets the same fields as an assignment of its own. Another tool and another app still ask.
  const three=await s.connect(app,key)
  assert.deepEqual(await three.read(),packed)
  assert.equal(new Set([one,two,three].map(p=>p.view().gateway.grants[0].assignment)).size,3)
  const stock=three.read('stock'),foreign=await s.connect(other,second),asks=foreign.read()
  await until('own requests',()=>three.view().state==='Needs approval'&&foreign.view().state==='Needs approval')
  const waiting=three.view().gateway
  await s.send({action:'decision',decision:'deny',id:three.id,execution:waiting.execution,request:waiting.request})
  assert.equal(await stock,undefined)

  // More than 20 calls go on, also several at a time, and no call is lost at the change to the next assignment.
  for(let i=0;i<15;i++) assert.deepEqual(await Promise.all([one.read(),one.read(),one.read()]),[packed,packed,packed])
  await until('one read left',()=>one.view().gateway.grants.length===1)

  // The owner cuts one process. It stays cut, and the others go on.
  const [grant]=two.view().gateway.grants
  await s.send({action:'decision',decision:'end',id:two.id,execution:two.view().gateway.execution,assignment:grant.assignment})
  assert.equal(await two.read(),undefined)
  assert.deepEqual(await one.read(),packed)

  assert.equal((await s.send({action:'withdraw',id:app},'b')).status,404)
  assert.equal((await s.send({action:'withdraw',id:tool})).status,400)
  for(const gone of ['',randomUUID()]) assert.equal((await s.send({action:'withdraw',id:app,rule:gone})).status,409)
  assert.equal((await s.send({action:'withdraw',id:app,rule:rule.id},'a',{principal:'grace'})).status,200)
  assert.deepEqual(s.source(app).allow,[])
  const calls=s.calls
  for(const process of [one,two,three]) assert.equal(await process.read(),undefined)
  const four=await s.connect(app,key),again=four.read()
  await until('a new request',()=>four.view().state==='Needs approval')
  assert.equal(s.calls,calls)
  const {rows}=await s.send({action:'history',query:'every process'})
  assert.deepEqual(rows.map(r=>[r.operation,r.actor,r.tool,r.principal]),[['Stopped for every process','Shop','order_status','grace'],['Approved for every process','Shop','order_status','ada']])
  assert.equal((await s.approve(four)).status,200)
  assert.equal((await s.approve(foreign)).status,200)
  assert.deepEqual([await again,await asks],[packed,packed])
})

test('an approval for every process stays over a restart and ends with a changed tool or the end of its connection',async t=>{
  const dir=mkdtempSync(join(tmpdir(),'standing-'))
  t.after(()=>rmSync(dir,{recursive:true}))
  const s=await setup(t,join(dir,'feeds.sqlite')),tool=await s.tool(),{id:app,token:key}=await s.app('Shop',[tool])
  const allow=async process=>{
    const read=process.read()
    assert.equal((await s.approve(process,{standing:86400})).status,200)
    assert.deepEqual(await read,packed)
  }
  await allow(await s.connect(app,key))
  s.restart()
  await until('tools',()=>s.source(tool).state==='Synced')
  assert.deepEqual(await (await s.connect(app,key)).read(),packed)

  // The definition changed while the host was down. The old one does not bring the approval back.
  s.change('Another tool')
  s.restart()
  await until('the end',()=>s.source(tool).state==='Synced')
  assert.deepEqual(s.source(app).allow,[])
  s.change('Status')
  s.restart()
  await until('tools',()=>s.source(tool).state==='Synced')
  const process=await s.connect(app,key)
  await allow(process)
  assert.equal(s.source(app).allow.length,1)
  assert.equal((await s.send({action:'remove',id:tool})).status,200)
  assert.deepEqual(s.source(app).allow,[])
  assert.equal(await process.read(),undefined)
})

test('the owner lets a process ask again for a read that is over, and the process cannot do that itself',async t=>{
  const s=await setup(t,':memory:'),tool=await s.tool(),{id:app,token:key}=await s.app('Shop',[tool]),process=await s.connect(app,key)
  const decide=(decision,more)=>s.send({action:'decision',decision,id:process.id,execution:process.view().gateway.execution,...more})
  let read=process.read()
  await until('request',()=>process.view().state==='Needs approval')
  const {request}=process.view().gateway
  assert.equal((await decide('reopen',{request})).status,409) // It still waits.
  assert.equal((await decide('deny',{request})).status,200)
  assert.equal(await read,undefined)
  assert.equal(await process.read(),undefined)
  assert.equal(process.view().state,'Connected')
  assert.equal((await decide('reopen',{request})).status,200)
  assert.equal((await decide('reopen',{request})).status,409)
  read=process.read()
  assert.equal((await s.approve(process)).status,200)
  assert.deepEqual(await read,packed)
  const [grant]=process.view().gateway.grants
  assert.equal((await decide('reopen',{request:grant.request})).status,409) // It is in use.
  await decide('end',{assignment:grant.assignment})
  assert.equal(await process.read(),undefined)
  assert.equal((await decide('reopen',{request:grant.request})).status,200)
  read=process.read()
  assert.equal((await s.approve(process)).status,200)
  assert.deepEqual(await read,packed)
})

test('a process that has its own approval with other inputs or fields asks the owner, and never changes to the one for every process',async t=>{
  const s=await setup(t,':memory:'),tool=await s.tool(),{id:app,token:key}=await s.app('Shop',[tool])
  const scope=(order,...fields)=>({scope:{server:tool,tool:'order_status',input:{order},fields,trusted:true}}),shipped={status:'shipped'}
  const decide=(p,decision,more)=>s.send({action:'decision',decision,id:p.id,execution:p.view().gateway.execution,...more})
  const own=async(...what)=>{
    const p=await s.connect(app,key),read=p.read()
    assert.equal((await s.approve(p,scope(...what))).status,200)
    return {p,first:await read}
  }
  // These two come before the approval for every process, which otherwise answers a new process.
  const {p:ben,first}=await own('1043','status'),{p:more}=await own('1042','status','email')
  assert.deepEqual(first,packed)
  const ana=await s.connect(app,key),read=ana.read()
  assert.equal((await s.approve(ana,{...scope('1042','status'),standing:3600})).status,200)
  assert.deepEqual(await read,shipped)

  // Its own 20 calls go on with its own order. Then it asks, and no call goes to the tool before the answer.
  for(let i=0;i<19;i++) assert.deepEqual(await ben.read(),packed)
  let calls=s.calls,next=ben.read()
  await until('a request',()=>ben.view().state==='Needs approval')
  assert.equal(s.calls,calls)
  assert.equal((await s.approve(ben,scope('1043','status'))).status,200)
  assert.deepEqual(await next,packed)

  // Other fields count as well.
  for(let i=0;i<19;i++) await more.read()
  next=more.read()
  await until('a request for other fields',()=>more.view().state==='Needs approval')
  assert.equal((await decide(more,'deny',{request:more.view().gateway.request})).status,200)
  assert.equal(await next,undefined)
  assert.equal(await more.read(),undefined)

  // Also after an end, when the owner lets it ask again. A new approval for every process does not answer it either.
  const [grant]=ben.view().gateway.grants
  assert.equal((await decide(ben,'end',{assignment:grant.assignment})).status,200)
  assert.equal((await decide(ben,'reopen',{request:grant.request})).status,200)
  calls=s.calls;next=ben.read()
  await until('a request after the end',()=>ben.view().state==='Needs approval')
  assert.equal(s.calls,calls)
  // The owner can give it the same as every process. From then on it goes on by itself.
  assert.equal((await s.approve(ben,scope('1042','status'))).status,200)
  assert.deepEqual(await next,shipped)
  for(let i=0;i<25;i++) assert.deepEqual(await ben.read(),shipped)
  assert.deepEqual(await (await s.connect(app,key)).read(),shipped)
})

test('a process keeps asking the owner for other inputs, also when the definition of the tool changed or its read came by delegation',async t=>{
  // The gateway lists the tools every 60 seconds. The test does it at once.
  const original=globalThis.setTimeout
  let refresh
  t.mock.method(globalThis,'setTimeout',(fn,ms,...args)=>{
    if(ms===60000&&fn.name==='refreshFeed') refresh=fn
    return original(fn,ms,...args)
  })
  const s=await setup(t,':memory:'),tool=await s.tool(),{id:app,token:key}=await s.app('Shop',[tool])
  const scope=order=>({scope:{server:tool,tool:'order_status',input:{order},fields:['status'],trusted:true}})
  const ben=await s.connect(app,key),processes=[ben],read=ben.read()
  assert.equal((await s.approve(ben,scope('1043'))).status,200)
  assert.deepEqual(await read,packed)
  if(process.env.EPHEMERAL_ENGINE==='rust'){ // Only this engine has delegation.
    const helper=await s.connect(app,key),worker=helper.view().gateway.execution,{execution,grants:[{assignment}]}=ben.view().gateway
    const {assignment:allowance}=await s.send({action:'decision',decision:'delegate',id:ben.id,execution,assignment,recipients:[worker],grants:1,reads:3,seconds:60})
    assert.ok(!(await ben.client.callTool({name:'delegate_read',arguments:{allowance,worker,reads:3,seconds:30}})).isError)
    assert.deepEqual(await helper.read(),packed)
    processes.push(helper)
  }
  s.change('Another text')
  await refresh()
  const ana=await s.connect(app,key),first=ana.read()
  assert.equal((await s.approve(ana,{...scope('1042'),standing:3600})).status,200)
  assert.deepEqual(await first,{status:'shipped'})
  const calls=s.calls
  for(const p of processes){
    await p.relist()
    const next=p.read()
    await until('a request',()=>p.view().state==='Needs approval')
    assert.equal(s.calls,calls)
    assert.equal((await s.send({action:'decision',decision:'deny',id:p.id,execution:p.view().gateway.execution,request:p.view().gateway.request})).status,200)
    assert.equal(await next,undefined)
  }
})

test('an end that comes while a read changes to its next assignment holds, until the owner lets the process ask again',async t=>{
  const s=await setup(t,':memory:'),tool=await s.tool(),{id:app,token:key}=await s.app('Shop',[tool])
  const decide=(p,decision,more)=>s.send({action:'decision',decision,id:p.id,execution:p.view().gateway.execution,...more})
  // A process that used its 20 calls and calls again, while the request for another tool waits for the owner.
  async function between(){
    const p=await s.connect(app,key),first=p.read()
    if(!s.source(app).allow?.length) assert.equal((await s.approve(p,{standing:3600})).status,200)
    assert.deepEqual(await first,packed)
    for(let i=0;i<19;i++) await p.read()
    const [grant]=p.view().gateway.grants,other=p.read('stock')
    await until('the other request',()=>p.view().state==='Needs approval')
    const next=p.read()
    await until('the next call',()=>p.view().gateway.inFlight===2)
    return {p,grant,next,deny:async()=>{
      assert.equal((await decide(p,'deny',{request:p.view().gateway.request})).status,200)
      assert.equal(await other,undefined)
    }}
  }
  // Without an end it goes on.
  const goes=await between()
  await goes.deny()
  assert.deepEqual(await goes.next,packed)

  // An older page names the assignment that this read had before. The end still ends the read.
  assert.equal((await decide(goes.p,'end',{assignment:goes.grant.assignment})).status,200)
  let calls=s.calls
  assert.equal(await goes.p.read(),undefined)
  assert.equal(s.calls,calls)

  const cut=await between()
  calls=s.calls
  assert.equal((await decide(cut.p,'end',{assignment:cut.grant.assignment})).outcome,'cancelled')
  await cut.deny()
  assert.deepEqual([await cut.next,await cut.p.read(),s.calls],[undefined,undefined,calls])
  assert.equal((await decide(cut.p,'reopen',{request:cut.grant.request})).status,200)
  assert.deepEqual(await cut.p.read(),packed)

  // While the engine still decides on the next assignment.
  const race=await between()
  await race.deny()
  await race.next
  for(let i=0;i<19;i++) await race.p.read()
  const [last]=race.p.view().gateway.grants,late=race.p.read()
  // Every turn, because the engine answers in a few milliseconds.
  for(const end=Date.now()+20000;race.p.view().state!=='Approving';await new Promise(setImmediate)) assert.ok(Date.now()<end,'no approval began')
  assert.equal((await decide(race.p,'end',{assignment:last.assignment})).outcome,'cancelled')
  await late
  calls=s.calls
  assert.deepEqual([await race.p.read(),race.p.view().gateway.grants.length,s.calls],[undefined,0,calls])

  // The assignment before still has a call open, so the page lists both. The end of the older one ends the read.
  const both=await s.connect(app,key)
  for(let i=0;i<19;i++) await both.read()
  const release=s.hold(),open=both.read()
  await until('the open call',()=>both.view().gateway.inFlight===1)
  const newer=both.read()
  await until('two assignments',()=>both.view().gateway.grants.length===2)
  assert.equal((await decide(both,'end',{assignment:both.view().gateway.grants[0].assignment})).outcome,'cancelled')
  release()
  calls=s.calls
  assert.deepEqual([await open,await newer,await both.read(),both.view().gateway.grants.length,s.calls],[undefined,undefined,undefined,0,calls])

  const over=await between()
  calls=s.calls
  assert.equal((await decide(over.p,'revoke')).status,200)
  assert.equal(await over.next.catch(()=>undefined),undefined)
  assert.equal(s.calls,calls)

  const stopped=await between()
  calls=s.calls
  assert.equal((await s.send({action:'withdraw',id:app})).status,200)
  await stopped.deny()
  assert.deepEqual([await stopped.next,await stopped.p.read(),s.calls],[undefined,undefined,calls])
})

test('a process with all its 24 places in use keeps the read that the owner approved for every process',async t=>{
  const names=['order_status',...Array.from({length:23},(_,i)=>'extra_'+i)],s=await setup(t,':memory:',names)
  const tool=await s.tool(),{id:app,token:key}=await s.app('Shop',[tool]),p=await s.connect(app,key)
  for(const name of names){
    const read=p.read(name)
    assert.equal((await s.approve(p,name==='order_status'?{standing:3600}:{})).status,200)
    assert.deepEqual(await read,packed)
  }
  for(let i=0;i<45;i++) assert.deepEqual(await p.read(),packed)
})

test('a stop also ends what a process was allowed to pass on',{skip:process.env.EPHEMERAL_ENGINE!=='rust'&&'Only the Rust engine has delegation.'},async t=>{
  const s=await setup(t,':memory:'),tool=await s.tool(),{id:app,token:key}=await s.app('Shop',[tool])
  const [from,to]=[await s.connect(app,key),await s.connect(app,key)],read=from.read(),worker=to.view().gateway.execution
  assert.equal((await s.approve(from,{standing:3600})).status,200)
  assert.deepEqual(await read,packed)
  const {execution,grants:[{assignment}]}=from.view().gateway
  const allowed=await s.send({action:'decision',decision:'delegate',id:from.id,execution,assignment,recipients:[worker],grants:2,reads:3,seconds:60})
  assert.equal(allowed.status,200)
  const pass=()=>from.client.callTool({name:'delegate_read',arguments:{allowance:allowed.assignment,worker,reads:3,seconds:30}}).then(r=>!r.isError,()=>false)
  assert.equal(await pass(),true)
  assert.deepEqual(await to.read(),packed)
  assert.equal((await s.send({action:'withdraw',id:app})).status,200)
  const calls=s.calls
  assert.deepEqual([await pass(),await to.read(),from.view().gateway.allowances,s.calls],[false,undefined,[],calls])
})
