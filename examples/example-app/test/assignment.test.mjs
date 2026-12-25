// One approved request is one bounded assignment (#207), and one private process holds all of them.
//
// The owner uses the HTTP routes of the dashboard. One worker is a Python process on the real SDK, the other is a
// plain MCP client, and each test runs with both in either role. The provider is a real MCP server on loopback that
// counts the calls it receives. It is a TEST INSTRUMENT with made-up data.
import {test} from 'node:test'
import assert from 'node:assert/strict'
import {createServer} from 'node:http'
import {execFileSync,spawn} from 'node:child_process'
import {randomUUID} from 'node:crypto'
import {once} from 'node:events'
import {mkdtempSync,readFileSync,rmSync,writeFileSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {delimiter,join} from 'node:path'
import {createInterface} from 'node:readline'
import {setTimeout as delay} from 'node:timers/promises'
import {fileURLToPath} from 'node:url'
import {isDeepStrictEqual} from 'node:util'
import {Server} from '@modelcontextprotocol/sdk/server/index.js'
import {StreamableHTTPServerTransport} from '@modelcontextprotocol/sdk/server/streamableHttp.js'
import {CallToolRequestSchema,ListToolsRequestSchema} from '@modelcontextprotocol/sdk/types.js'
import {Client} from '@modelcontextprotocol/sdk/client/index.js'
import {StreamableHTTPClientTransport} from '@modelcontextprotocol/sdk/client/streamableHttp.js'
import {playground} from '../runtime/api.mjs'

const sdk=fileURLToPath(new URL('../../../sdk/python',import.meta.url))
const root=fileURLToPath(new URL('../../..',import.meta.url))
const script=fileURLToPath(new URL('../runtime/gateway_authority.py',import.meta.url))
const python=execFileSync('python3',['-c','import sys; print(sys.executable)'],{encoding:'utf8'}).trim()

// The unchanged gateway_authority.py on a clock that the test sets. The engine reads time.monotonic for every decision.
const clocked=`
import os, runpy, sys, time
script, clock = sys.argv[1:]

def monotonic():
    with open(clock) as file:
        return float(file.read())

time.monotonic = monotonic
sys.argv[:] = [script]
sys.path[0] = os.path.dirname(script)
runpy.run_path(script, run_name="__main__")
`

// One thread for each call, because an Agent waits for its reply.
const worker=`
import json, sys, threading
from ephemeral_agents import Agent

def ask(agent, line):
    call, name, args = json.loads(line)
    try:
        value = agent.call_tool(name, args) if name else agent.list_tools()
    except PermissionError:
        value = None
    sys.stdout.write(json.dumps([call, value]) + "\\n")
    sys.stdout.flush()

with Agent() as agent:
    calls = []
    for line in sys.stdin:
        calls.append(threading.Thread(target=ask, args=(agent, line)))
        calls[-1].start()
    for call in calls:
        call.join()
`

async function until(what,fn){
  for(const end=Date.now()+20000;Date.now()<end;await delay(10)){
    const value=await fn()
    if(value) return value
  }
  throw Error('Timed out: '+what)
}

// Wait for a state, then compare what is there, so that a failure shows the state and not only a timeout.
async function settles(read,expected){
  await until('a state',()=>isDeepStrictEqual(read(),expected)).catch(()=>{})
  assert.deepEqual(read(),expected)
}

async function listen(t,handle){
  const server=createServer(handle)
  server.listen(0,'127.0.0.1')
  await once(server,'listening')
  t.after(()=>{server.closeAllConnections();server.close()})
  return 'http://127.0.0.1:'+server.address().port
}

const clients={
  async 'Python SDK'(t,endpoint,credential){
    const child=spawn(python,['-B','-u','-c',worker],{stdio:['pipe','pipe','inherit'],
      env:{...process.env,PYTHONPATH:sdk,EA_MCP_GATEWAY:endpoint,EA_MCP_KEY:credential}})
    t.after(()=>child.exitCode??child.signalCode??(child.kill(),once(child,'exit')))
    const waiting=new Map()
    createInterface({input:child.stdout}).on('line',line=>{
      const [call,value]=JSON.parse(line)
      waiting.get(call)(value)
    })
    const ask=(name,args)=>new Promise(resolve=>{
      const call=randomUUID()
      waiting.set(call,resolve)
      child.stdin.write(JSON.stringify([call,name,args])+'\n')
    })
    return {list:()=>ask(null,{}),call:ask}
  },
  async 'plain MCP client'(t,endpoint,credential){
    const client=new Client({name:'plain',version:'1'})
    await client.connect(new StreamableHTTPClientTransport(new URL(endpoint),{requestInit:{
      headers:{authorization:'Bearer '+credential}}}))
    t.after(()=>client.close())
    return {list:async()=>(await client.listTools()).tools,
      async call(name,args){
        const reply=await client.callTool({name,arguments:args})
        return reply.isError?null:reply.structuredContent
      }}
  },
}

async function setup(t){
  const dir=mkdtempSync(join(tmpdir(),'assignment-'))
  const path=name=>join(dir,name)
  const before=process.env.PATH
  const tick=now=>writeFileSync(path('clock'),String(now))
  tick(1000)
  writeFileSync(path('starts'),'')
  writeFileSync(path('clocked.py'),clocked)
  // The gateway starts "python3 -B -u gateway_authority.py". Nothing else in these tests starts python3 by name.
  writeFileSync(path('python3'),`#!/bin/sh\necho $$ >>"${path('starts')}"\nexec "${python}" -B -u "${path('clocked.py')}" "$3" "${path('clock')}"\n`,{mode:0o700})
  process.env.PATH=dir+delimiter+before
  t.after(()=>{process.env.PATH=before;rmSync(dir,{recursive:true})})
  const authorities=()=>readFileSync(path('starts'),'utf8').split('\n').filter(Boolean).map(Number)

  const calls={alpha:0,beta:0,change:0}
  let held
  const upstream=await listen(t,async(req,res)=>{
    const service=new Server({name:'Counting test server',version:'1'},{capabilities:{tools:{}}})
    service.setRequestHandler(ListToolsRequestSchema,()=>({tools:Object.keys(calls).map(name=>({name,
      annotations:{readOnlyHint:name!=='change'},inputSchema:{type:'object',properties:{}}}))}))
    service.setRequestHandler(CallToolRequestSchema,async({params:{name}})=>{
      calls[name]++
      await held?.promise
      return {structuredContent:{status:name+' ready',detail:'more',private:'withheld'},content:[]}
    })
    const transport=new StreamableHTTPServerTransport({sessionIdGenerator:undefined,enableJsonResponse:true})
    res.on('close',()=>service.close())
    await service.connect(transport)
    await transport.handleRequest(req,res)
  })
  let app
  const origin=await listen(t,(req,res)=>app.handle(req,res).catch(()=>{
    if(!res.headersSent) res.writeHead(500)
    res.end()
  }))
  app=playground(origin,undefined,'/ops',path('events'))
  t.after(async()=>{held?.resolve();await app.close()})

  async function login(){
    let cookie=''
    const post=(route,body={})=>fetch(origin+'/ops/'+route,{method:'POST',
      headers:{cookie,origin,'content-type':'application/json'},body:JSON.stringify(body)})
    cookie=(await post('session')).headers.getSetCookie().map(c=>c.split(';')[0]).join('; ')
    const command=async body=>{
      const res=await post('feeds',body)
      return {status:res.status,...await res.json()}
    }
    let sources=[]
    const stream=await fetch(origin+'/ops/feeds',{headers:{cookie}})
    ;(async()=>{
      let rest=''
      for await(const chunk of stream.body.pipeThrough(new TextDecoderStream())){
        const parts=(rest+chunk).split('\n\n')
        rest=parts.pop()
        for(const part of parts) if(part.startsWith('data: ')) sources=JSON.parse(part.slice(6)).sources
      }
    })().catch(()=>{}) // The stream ends with the gateway. Any wait on it then runs out.
    const source=id=>sources.find(s=>s.id===id)
    async function connect(name){
      const {id,status}=await command({action:'add',config:{name,type:'mcp',url:upstream+'/mcp'}})
      assert.equal(status,201)
      await until('the listing of '+name,()=>source(id)?.state==='Synced')
      return id
    }
    async function agent(name,kind,route={local:false}){
      const {id,credential,status}=await command({action:'add',config:{name,type:'gateway',route}})
      assert.equal(status,201)
      const client=await clients[kind](t,origin+'/ops/mcp',credential)
      const names=new Map((await client.list()).map(tool=>[[tool.annotations.title,tool.title].join('/'),tool.name]))
      await until(name+' to connect',()=>source(id).state==='Connected')
      const {execution}=source(id).gateway
      const view=()=>source(id).gateway
      return {id,execution,view,names,
        // A tool of the source named Provider, unless the route says otherwise.
        call:(route,args={})=>client.call(names.get(route.includes('/')?route:'Provider/'+route)??route,args),
        async pending(tool){
          await settles(()=>[view().state,view().requestedTool],['Needs approval',tool])
          return view().request
        },
        decide:(decision,request,scope)=>command({action:'decision',decision,id,execution,request,scope})}
    }
    return {command,connect,agent}
  }
  return {calls,login,tick,authorities,
    hold(){held=Promise.withResolvers();return ()=>{held.resolve();held=undefined}}}
}

const scope=(server,tool,fields=['status'],input={})=>({server,tool,fields,input,trusted:true})
const ready=tool=>({status:tool+' ready'})

for(const [first,second] of [['Python SDK','plain MCP client'],['plain MCP client','Python SDK']]){
  const run=(name,fn)=>test(name+' · '+first+' and '+second,{timeout:60000},fn)

  run('a repeated approval is the same assignment, with its first budget and deadline',async t=>{
    const {calls,login,tick,authorities}=await setup(t)
    const owner=await login(),other=await login()
    const server=await owner.connect('Provider')
    const [a,b]=[await owner.agent('A',first),await owner.agent('B',second)]
    // Nothing here has a read-only hint or a listing, so nothing can be approved.
    for(const tool of ['change','unlisted']) assert.equal(await a.call(tool),null)
    assert.equal(a.view().state,'Connected')

    const read=a.call('alpha')
    const request=await a.pending('alpha')
    const decision={action:'decision',decision:'approve',id:a.id,execution:a.execution,request,scope:scope(server,'alpha')}
    assert.equal((await other.command(decision)).status,404)                       // Wrong owner
    assert.equal((await b.decide('approve',request,scope(server,'alpha'))).status,409) // Wrong worker
    assert.equal((await owner.command({...decision,execution:b.execution})).status,409)
    for(const stale of [randomUUID(),undefined]) assert.equal((await a.decide('approve',stale,scope(server,'alpha'))).status,409)
    assert.equal((await a.decide('approve',request,scope(server,'beta'))).status,409) // Another tool than it asked for
    assert.deepEqual(calls,{alpha:0,beta:0,change:0})
    assert.deepEqual(authorities(),[])

    // Delivered twice at once, and again later.
    const [granted,again]=await Promise.all([owner.command(decision),owner.command(decision)])
    assert.deepEqual([granted.status,again.status],[200,200])
    assert.deepEqual(again,granted)
    assert.match(granted.assignment,/^[0-9a-f]{24}$/)
    assert.deepEqual(await read,ready('alpha'))
    for(let n=1;n<10;n++) assert.deepEqual(await a.call('alpha'),ready('alpha')) // No other approval
    assert.equal(calls.alpha,10)

    tick(1200)
    assert.deepEqual(await owner.command(decision),granted)
    for(const [fields,input] of [[['status','detail'],{}],[['status'],{region:'north'}]]){
      assert.equal((await a.decide('approve',request,scope(server,'alpha',fields,input))).status,409)
    }
    const grants=await until('one grant',()=>a.view().grants.length&&a.view().grants)
    assert.deepEqual(grants.map(({assignment,request,tool,source,connection,input,fields,reads,deadline})=>
      ({assignment,request,tool,source,connection,input,fields,reads,deadline})),
      [{assignment:granted.assignment,request,tool:'alpha',source:server,connection:'Provider',input:{},fields:['status'],
        reads:20,deadline:granted.deadline}])
    // The repeat gave no new budget: 20 calls in all.
    for(let n=10;n<20;n++) assert.deepEqual(await a.call('alpha'),ready('alpha'))
    assert.equal(await a.call('alpha'),null)
    assert.deepEqual(calls,{alpha:20,beta:0,change:0})
    assert.equal(b.view().state,'Connected')
    assert.equal(authorities().length,1)
  })

  run('two simultaneous requests get two assignments, and each new scope prompts alone',async t=>{
    const {calls,login,authorities}=await setup(t)
    const owner=await login()
    const server=await owner.connect('Provider'),same=await owner.connect('Same tools')
    const [a,b]=[await owner.agent('A',first),await owner.agent('B',second)]
    const assignments=[]
    const approve=async(who,tool,source=server)=>{
      const request=await who.pending(tool)
      const {status,assignment}=await who.decide('approve',request,scope(source,tool))
      assert.equal(status,200)
      assignments.push(assignment)
    }
    // Two executions ask at once. The owner sees both, and the approval of A gives B nothing.
    const [forA,forB]=[a.call('alpha'),b.call('alpha')]
    await Promise.all([a.pending('alpha'),b.pending('alpha')])
    await approve(a,'alpha')
    assert.deepEqual(await forA,ready('alpha'))
    assert.deepEqual(calls,{alpha:1,beta:0,change:0})
    assert.equal(b.view().state,'Needs approval')
    await approve(b,'alpha')
    assert.deepEqual(await forB,ready('alpha'))
    // One execution asks twice at once: the same tool of another source, and another tool.
    const two=[a.call('Same tools/alpha'),a.call('beta')]
    for(let n=0;n<2;n++){
      await until('a prompt',()=>a.view().request)
      const {requestedTool:tool,remote}=a.view()
      assert.deepEqual([calls.alpha,calls.beta],n&&tool==='beta'?[3,0]:n?[2,1]:[2,0])
      await approve(a,tool,remote.server)
      assert.deepEqual(await two[tool==='beta'?1:0],ready(tool))
    }
    assert.deepEqual(calls,{alpha:3,beta:1,change:0})
    assert.equal(new Set(assignments).size,4)
    assert.deepEqual(a.view().grants.map(g=>g.source).sort(),[server,server,same].sort())
    // Another projection of an approved tool, on a fixed route, is another request too.
    const c=await owner.agent('C',first,scope(server,'alpha',['status','detail']))
    const wider=c.call('alpha')
    const request=await c.pending('alpha')
    assert.equal(calls.alpha,3)
    assert.equal((await c.decide('approve',request)).status,200)
    assert.deepEqual(await wider,{status:'alpha ready',detail:'more'})
    assert.deepEqual(await a.call('alpha'),ready('alpha'))
    assert.equal(calls.alpha,5)
    assert.equal(authorities().length,1) // For three executions and five assignments
  })

  run('a denied request ends alone',async t=>{
    const {calls,login}=await setup(t)
    const owner=await login()
    const server=await owner.connect('Provider'),same=await owner.connect('Same tools')
    const [a,b]=[await owner.agent('A',first),await owner.agent('B',second)]
    for(const who of [a,b]){
      const read=who.call('alpha')
      assert.equal((await who.decide('approve',await who.pending('alpha'),scope(server,'alpha'))).status,200)
      assert.deepEqual(await read,ready('alpha'))
    }
    // A sibling waits behind the prompt that the owner denies.
    const denied=a.call('beta')
    const request=await a.pending('beta')
    const sibling=a.call('Same tools/alpha')
    await settles(()=>a.view().inFlight,2)
    assert.equal((await a.decide('deny',request)).status,200)
    assert.equal(await denied,null)
    await until('the decision',()=>a.view().request!==request)
    assert.equal(a.view().closed,false)
    assert.equal((await a.decide('approve',await a.pending('alpha'),scope(same,'alpha'))).status,200)
    assert.deepEqual(await sibling,ready('alpha'))
    assert.deepEqual(calls,{alpha:3,beta:0,change:0})
    // The denial stands: no approval of it, and no second prompt for the same read.
    assert.equal((await a.decide('approve',request,scope(server,'beta'))).status,409)
    assert.equal(await a.call('beta'),null)
    assert.equal(a.view().state,'Active')
    for(const who of [a,b]) assert.deepEqual(await who.call('alpha'),ready('alpha'))
    assert.deepEqual(calls,{alpha:5,beta:0,change:0})
    assert.deepEqual(a.view().grants.map(g=>[g.tool,g.source]),[['alpha',server],['alpha',same]])
    // An execution that was only refused a source does not end with it.
    const c=await owner.agent('C',first)
    const refused=c.call('Same tools/alpha')
    assert.equal((await c.decide('deny',await c.pending('alpha'))).status,200)
    assert.equal(await refused,null)
    assert.equal((await owner.command({action:'remove',id:same})).status,200)
    await settles(()=>[a,b,c].map(who=>who.view().state),['Revoked','Active','Connected'])
  })

  run('each assignment ends at its own deadline, at the call and at the release',async t=>{
    const {calls,login,tick,hold}=await setup(t)
    const owner=await login()
    const server=await owner.connect('Provider')
    const a=await owner.agent('A',first)
    const approve=async tool=>{
      const read=a.call(tool)
      const request=await a.pending(tool)
      const granted=await a.decide('approve',request,scope(server,tool))
      assert.equal(granted.status,200)
      assert.deepEqual(await read,ready(tool))
      return {request,...granted}
    }
    const alpha=await approve('alpha') // At 1000, for 300 seconds
    tick(1100)
    const beta=await approve('beta')
    assert.ok(beta.deadline>alpha.deadline)
    // The execution lasts as long as its last assignment.
    assert.equal(await until('the deadline of beta',()=>a.view().deadline),beta.deadline)
    tick(1299.999)
    assert.deepEqual(await a.call('alpha'),ready('alpha'))
    const {status,assignment,deadline}=await a.decide('approve',alpha.request,scope(server,'alpha'))
    assert.deepEqual([status,assignment,deadline],[200,alpha.assignment,alpha.deadline])
    assert.deepEqual(calls,{alpha:2,beta:1,change:0})
    // The provider has the call when the deadline comes. It ran once, and nothing is released.
    const open=hold()
    const late=a.call('alpha')
    await until('the held call',()=>calls.alpha===3)
    tick(1300)
    open()
    assert.equal(await late,null)
    assert.equal(await a.call('alpha'),null)
    assert.equal((await a.decide('approve',alpha.request,scope(server,'alpha'))).assignment,alpha.assignment)
    assert.equal(await a.call('alpha'),null) // The repeat restored nothing.
    assert.deepEqual(await a.call('beta'),ready('beta'))
    tick(1400)
    assert.equal(await a.call('beta'),null)
    assert.deepEqual(calls,{alpha:3,beta:2,change:0})
  })

  // The engine's clock stops while a Mac sleeps, and the gateway's clock goes on. Here it stays at 1000.
  run('an assignment ends at its deadline although the clock of the engine stood still',async t=>{
    const {calls,login,hold}=await setup(t)
    const now=performance.now.bind(performance)
    let slept=0
    t.mock.method(performance,'now',()=>now()+slept)
    const owner=await login()
    const server=await owner.connect('Provider')
    const a=await owner.agent('A',first)
    const approve=async tool=>{
      const read=a.call(tool)
      assert.equal((await a.decide('approve',await a.pending(tool),scope(server,tool))).status,200)
      assert.deepEqual(await read,ready(tool))
    }
    await approve('alpha')
    slept=200000
    await approve('beta')
    assert.deepEqual(await a.call('alpha'),ready('alpha'))
    const open=hold()
    const late=a.call('alpha')
    await until('the held call',()=>calls.alpha===3)
    slept=300000
    open()
    assert.equal(await late,null)
    assert.equal(await a.call('alpha'),null)
    assert.deepEqual(await a.call('beta'),ready('beta'))
    assert.deepEqual(calls,{alpha:3,beta:2,change:0})
  })

  run('a refused command stops nobody, and the loss of the authority stops everybody',async t=>{
    const {calls,login,authorities}=await setup(t)
    const owner=await login(),other=await login()
    const server=await owner.connect('Provider'),foreign=await other.connect('Provider')
    const [a,b]=[await owner.agent('A',first),await owner.agent('B',second)]
    const c=await other.agent('C',second)
    const approve=async(who,source,tool='alpha')=>{
      const read=who.call(tool)
      assert.equal((await who.decide('approve',await who.pending(tool),scope(source,tool))).status,200)
      assert.deepEqual(await read,ready(tool))
    }
    await approve(a,server)
    await approve(c,foreign)
    // No engine can name an input with half a surrogate pair, so it refuses this approval.
    const read=b.call('alpha')
    const request=await b.pending('alpha')
    assert.equal((await b.decide('approve',request,scope(server,'alpha',['status'],{region:'\ud800'}))).status,409)
    assert.deepEqual(await a.call('alpha'),ready('alpha'))
    assert.equal((await b.decide('approve',request,scope(server,'alpha'))).status,200)
    assert.deepEqual(await read,ready('alpha'))
    assert.deepEqual(calls,{alpha:4,beta:0,change:0})
    // One process for this owner, and one for the other owner.
    assert.equal(authorities().length,2)
    process.kill(authorities()[0],'SIGKILL')
    await settles(()=>[a,b].map(who=>who.view().state),['Unavailable','Unavailable'])
    for(const who of [a,b]) assert.equal(await who.call('alpha'),null)
    assert.equal((await b.decide('approve',request,scope(server,'alpha'))).status,409)
    assert.deepEqual(calls,{alpha:4,beta:0,change:0})
    assert.deepEqual(await c.call('alpha'),ready('alpha'))
    // A new execution starts with a new authority and none of the old access.
    const d=await owner.agent('D',first)
    await approve(d,server)
    assert.equal(authorities().length,3)
    assert.deepEqual(calls,{alpha:6,beta:0,change:0})
  })
}

test('an investigation has 256 executions, and a new one starts once all have ended',{timeout:60000},async t=>{
  const {login}=await setup(t)
  const owner=await login()
  const add=()=>owner.command({action:'add',config:{name:'Agent '+randomUUID(),type:'gateway',route:{local:false}}})
  const remove=async({id})=>assert.equal((await owner.command({action:'remove',id})).status,200)
  const open=await add()
  for(let n=1;n<256;n++){
    const next=await add()
    assert.equal(next.status,201,'Execution '+(n+1))
    await remove(next)
  }
  assert.equal((await add()).status,409)
  await remove(open)
  assert.equal((await add()).status,201)
})

test('the authority itself refuses another worker, another scope, an unknown reference and a spent grant',async t=>{
  const child=spawn(python,['-B','-u',script],{stdio:['pipe','pipe','inherit'],env:{...process.env,PYTHONPATH:root}})
  t.after(()=>child.kill())
  const lines=createInterface({input:child.stdout})[Symbol.asyncIterator]()
  const say=data=>child.stdin.write(JSON.stringify(data)+'\n')
  async function ask(data){
    say({id:'x',...data})
    const {id,...reply}=JSON.parse((await lines.next()).value)
    assert.equal(id,'x')
    return reply
  }
  say({workers:['a','b']})
  const route={tool:'alpha',provider:'p',input:{},projection:['status']}
  const approval={phase:'approve',worker:'a',request:'r1',route}
  const granted=await ask(approval)
  assert.deepEqual(Object.keys(granted).sort(),['assignment','ok','reads','seconds']) // No handle
  assert.deepEqual([granted.ok,granted.reads,granted.seconds],[true,20,300])
  assert.deepEqual(await ask(approval),granted)
  const {assignment}=granted
  const use={phase:'invoke',worker:'a',assignment,route,call:'c1'}
  const refused=[
    {...approval,worker:'b'},{...approval,worker:'c',request:'r2'},{...approval,route:{...route,projection:['status','detail']}},
    {...use,worker:'b'},{...use,worker:'c'},{...use,assignment:'0'.repeat(24)},
    ...[{tool:'beta'},{provider:'q'},{input:{region:'north'}},{projection:['detail']}].map(part=>({...use,route:{...route,...part}})),
    {...use,phase:'write'}]
  for(const command of refused) assert.deepEqual(await ask(command),{ok:false},JSON.stringify(command))
  // None of those spent a read.
  for(let n=0;n<20;n++) for(const phase of ['invoke','release']) assert.deepEqual(await ask({...use,phase,call:'n'+n}),{ok:true})
  assert.deepEqual(await ask({...use,call:'n20'}),{ok:false})
  // Ending one worker leaves the other its grant.
  const sibling=await ask({...approval,worker:'b',request:'r3'})
  assert.deepEqual(await ask({phase:'close',worker:'a',outcome:'cancelled'}),{ok:true})
  assert.deepEqual(await ask(approval),granted)
  assert.deepEqual(await ask({...use,call:'n21'}),{ok:false})
  assert.deepEqual(await ask({...use,worker:'b',assignment:sibling.assignment,call:'s1'}),{ok:true})
})
