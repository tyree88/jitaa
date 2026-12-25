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
import {appendFileSync,mkdtempSync,readFileSync,rmSync,writeFileSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {delimiter,join} from 'node:path'
import {createInterface} from 'node:readline'
import {setTimeout as delay} from 'node:timers/promises'
import {fileURLToPath} from 'node:url'
import {isDeepStrictEqual} from 'node:util'
import {Server} from '@modelcontextprotocol/sdk/server/index.js'
import {StreamableHTTPServerTransport} from '@modelcontextprotocol/sdk/server/streamableHttp.js'
import {CallToolRequestSchema,CancelledNotificationSchema,ListToolsRequestSchema} from '@modelcontextprotocol/sdk/types.js'
import {Client} from '@modelcontextprotocol/sdk/client/index.js'
import {StreamableHTTPClientTransport} from '@modelcontextprotocol/sdk/client/streamableHttp.js'
import {playground} from '../runtime/api.mjs'

const sdk=fileURLToPath(new URL('../../../sdk/python',import.meta.url))
const root=fileURLToPath(new URL('../../..',import.meta.url))
const script=fileURLToPath(new URL('../runtime/gateway_authority.py',import.meta.url))
const python=execFileSync('python3',['-c','import sys; print(sys.executable)'],{encoding:'utf8'}).trim()

// The unchanged gateway_authority.py on a clock that the test sets. The engine reads time.monotonic for every decision.
// A profiler copies each audit record to the trace as the deciding engine writes it, as in reference.test.mjs. While the
// file "mute" is there, the answer to an end waits: the engine has decided it and the gateway does not know.
const clocked=`
import builtins, json, os, runpy, sys, time
script, folder = sys.argv[1:]
trace = os.open(folder + "/trace", os.O_WRONLY | os.O_APPEND)
say = print

def monotonic():
    with open(folder + "/clock") as file:
        return float(file.read())

def answer(text, **options):
    while '"outcome"' in text and os.path.exists(folder + "/mute"):
        time.sleep(0.005)
    say(text, **options)

def watch(frame, event, _):
    code = frame.f_code
    if event == "call" and (os.path.basename(code.co_filename), code.co_name) in (
            ("_rust_authority.py", "_write"), ("authorization.py", "_logged")):
        row = frame.f_locals["event"]
        os.write(trace, (json.dumps(["engine", row["phase"], row["reason"], row["request_id"], row["assignment"]]) + "\\n").encode())

time.monotonic = monotonic
builtins.print = answer
sys.argv[:] = [script]
sys.path[0] = os.path.dirname(script)
sys.setprofile(watch)
runpy.run_path(script, run_name="__main__")
`

// One thread for each call, because an Agent waits for its reply.
const worker=`
import json, sys, threading
from ephemeral_agents import Agent

def ask(agent, line):
    call, name, args = json.loads(line)
    try:
        value = agent.call_tool(name, args) if name else [agent.list_tools(), agent._session]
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
    return {list:()=>ask(null,{}),call:ask,close(){child.stdin.end();return once(child,'exit')}}
  },
  async 'plain MCP client'(t,endpoint,credential){
    const client=new Client({name:'plain',version:'1'})
    const transport=new StreamableHTTPClientTransport(new URL(endpoint),{requestInit:{
      headers:{authorization:'Bearer '+credential}}})
    await client.connect(transport)
    t.after(()=>client.close())
    return {list:async()=>[(await client.listTools()).tools,transport.sessionId],close:()=>transport.terminateSession(),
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
  for(const name of ['starts','trace','stderr']) writeFileSync(path(name),'')
  writeFileSync(path('clocked.py'),clocked)
  // The gateway starts "python3 -B -u gateway_authority.py". Nothing else in these tests starts python3 by name.
  writeFileSync(path('python3'),`#!/bin/sh\necho $$ >>"${path('starts')}"\nexec "${python}" -B -u "${path('clocked.py')}" "$3" "${dir}" 2>>"${path('stderr')}"\n`,{mode:0o700})
  process.env.PATH=dir+delimiter+before
  t.after(()=>{process.env.PATH=before;rmSync(dir,{recursive:true})})
  const authorities=()=>readFileSync(path('starts'),'utf8').split('\n').filter(Boolean).map(Number)

  // One file for the engine, the provider, the workers and the owner, so its order is the order in which they wrote.
  // The owner writes an event when it arrives on the event stream, which can be later than what it caused.
  const note=(...row)=>appendFileSync(path('trace'),JSON.stringify(row)+'\n')
  const trace=(...start)=>readFileSync(path('trace'),'utf8').split('\n').filter(Boolean).map(line=>JSON.parse(line))
    .filter(row=>start.every((value,n)=>row[n]===value))

  const calls={alpha:0,beta:0,change:0}
  let held,places=0,door,cancelled=0
  const upstream=await listen(t,async(req,res)=>{
    if(door){
      door.waiting++
      await door.promise
    }
    const service=new Server({name:'Counting test server',version:'1'},{capabilities:{tools:{}}})
    service.setRequestHandler(ListToolsRequestSchema,()=>({tools:Object.keys(calls).map(name=>({name,
      annotations:{readOnlyHint:name!=='change'},inputSchema:{type:'object',properties:{}}}))}))
    service.setRequestHandler(CallToolRequestSchema,async({params:{name}})=>{
      const number=++calls[name],barrier=places-->0?held:undefined
      note('provider','called',name,number)
      await barrier?.promise
      note('provider','answered',name,number)
      return {structuredContent:{status:barrier?.status??name+' ready',detail:'more',private:sentinel},content:[]}
    })
    service.setNotificationHandler(CancelledNotificationSchema,()=>{cancelled++})
    const transport=new StreamableHTTPServerTransport({sessionIdGenerator:undefined,enableJsonResponse:true})
    res.on('close',()=>service.close())
    await service.connect(transport)
    await transport.handleRequest(req,res)
  })
  let app,sent=''
  const origin=await listen(t,(req,res)=>{
    // Every byte that leaves the gateway, to a worker or to an owner.
    for(const name of ['write','end']){
      const send=res[name]
      res[name]=function(chunk,...rest){
        if(typeof chunk==='string'||chunk instanceof Uint8Array) sent+=Buffer.from(chunk)
        return send.call(this,chunk,...rest)
      }
    }
    return app.handle(req,res).catch(()=>{
      if(!res.headersSent) res.writeHead(500)
      res.end()
    })
  })
  app=playground(origin,undefined,'/ops',path('events'))
  t.after(async()=>{held?.resolve();door?.resolve();await app.close()})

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
    const events=[]
    const stream=await fetch(origin+'/ops/feeds',{headers:{cookie}})
    ;(async()=>{
      let rest=''
      for await(const chunk of stream.body.pipeThrough(new TextDecoderStream())){
        const parts=(rest+chunk).split('\n\n')
        rest=parts.pop()
        for(const part of parts) if(part.startsWith('data: ')){
          const data=JSON.parse(part.slice(6))
          sources=data.sources
          for(const event of data.events??data.delta){
            events.push(event)
            if(event.kind==='Gateway') note('owner',event.operation,event.actor,event.tool,event.call)
          }
        }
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
      const [tools,session]=await client.list()
      const names=new Map(tools.map(tool=>[[tool.annotations.title,tool.title].join('/'),tool.name]))
      await until(name+' to connect',()=>source(id).state==='Connected')
      const {execution}=source(id).gateway
      const view=()=>source(id).gateway
      return {id,execution,view,names,session,close:client.close,
        // The session that the client uses now, after a listing that the gateway answers on it.
        now:async()=>(await client.list())[1],
        // A tool of the source named Provider, unless the route says otherwise.
        async call(route,args={}){
          const value=await client.call(names.get(route.includes('/')?route:'Provider/'+route)??route,args)
          note('worker '+name,value?'received':'refused',route)
          return value
        },
        // What the owner saw of this execution, oldest first. Without a call: every event.
        seen:call=>events.filter(e=>e.source===id&&(!call||e.call===call)).map(e=>e.operation),
        // The gateway's ID of the last call that reached the provider.
        async invoked(count){
          await settles(()=>view().invoked,count)
          return until('its event',()=>events.filter(e=>e.source===id&&e.operation==='Invoked')[count-1]?.call)
        },
        async pending(tool){
          await settles(()=>[view().state,view().requestedTool],['Needs approval',tool])
          return view().request
        },
        async approve(tool,source){
          const read=this.call(tool),request=await this.pending(tool)
          const granted=await this.decide('approve',request,scope(source,tool))
          assert.equal(granted.status,200)
          assert.deepEqual(await read,ready(tool))
          return {request,...granted}
        },
        end:assignment=>command({action:'decision',decision:'end',id,execution,assignment}),
        decide:(decision,request,scope)=>command({action:'decision',decision,id,execution,request,scope})}
    }
    return {command,connect,agent}
  }
  return {calls,login,tick,authorities,trace,cancelled:()=>cancelled,
    // The next calls wait at the provider until the test opens them. A status says what they answer then.
    hold(count=Infinity,status){
      const barrier=held={...Promise.withResolvers(),status}
      places=count
      return ()=>{places=0;barrier.resolve()}
    },
    // Every request waits at the door of the provider, also the first one of a connection.
    shut(){
      const shut=door={...Promise.withResolvers(),waiting:0}
      return {waiting:()=>shut.waiting,open(){door=undefined;shut.resolve()}}
    },
    mute(){writeFileSync(path('mute'),'');return ()=>rmSync(path('mute'))},
    nowhere(...values){
      const places={'the workers or the owner':sent,events:readFileSync(path('events'),'latin1'),
        'a log':readFileSync(path('stderr'),'latin1')+readFileSync(path('trace'),'utf8')}
      assert.ok(sent.includes('alpha ready')) // The instrument sees what was released.
      for(const [place,text] of Object.entries(places)) for(const value of [sentinel,...values]){
        assert.ok(!text.includes(value),'A withheld value reached '+place)
      }
    }}
}

const sentinel='private-'+randomUUID()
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
    // Each reading of the clock is later than the last, so two readings never agree by luck.
    const now=Date.now.bind(Date)
    let readings=0
    t.mock.method(Date,'now',()=>now()+readings++)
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
    await settles(()=>a.view().deadline,beta.deadline)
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

  run('ending one assignment leaves the session, its other read and the other worker',async t=>{
    const {calls,login,authorities}=await setup(t)
    const owner=await login(),other=await login()
    const server=await owner.connect('Provider')
    const [a,b]=[await owner.agent('A',first),await owner.agent('B',second)]
    const alpha=await a.approve('alpha',server),beta=await a.approve('beta',server)
    const sibling=await b.approve('alpha',server)
    const {assignment}=alpha

    // A wrong owner, execution or reference changes nothing and gets nothing back. A request waits meanwhile, and it
    // has no assignment yet.
    const waiting=b.call('beta'),request=await b.pending('beta')
    const end={action:'decision',decision:'end',id:a.id,execution:a.execution,assignment}
    assert.deepEqual(await other.command(end),{status:404})
    for(const wrong of [{execution:b.execution},{id:b.id},{id:b.id,execution:b.execution},{assignment:randomUUID()},
      {assignment:alpha.request},{assignment:[assignment]},{assignment:null}]){
      assert.deepEqual(await owner.command({...end,...wrong}),{status:409},JSON.stringify(wrong))
    }
    for(const none of [undefined,request]) assert.deepEqual(await b.end(none),{status:409})
    assert.equal((await b.decide('deny',request)).status,200)
    assert.equal(await waiting,null)
    assert.deepEqual(a.view().grants.map(g=>g.assignment),[assignment,beta.assignment])
    for(const [who,tool] of [[a,'alpha'],[a,'beta'],[b,'alpha']]) assert.deepEqual(await who.call(tool),ready(tool))
    assert.deepEqual(calls,{alpha:4,beta:2,change:0})

    // Delivered twice at once, and again later.
    const ended={status:200,assignment,outcome:'cancelled'}
    assert.deepEqual(await Promise.all([a.end(assignment),a.end(assignment)]),[ended,ended])
    assert.deepEqual(await a.end(assignment),ended)
    assert.equal(await a.call('alpha'),null)
    assert.deepEqual(calls,{alpha:4,beta:2,change:0})
    await settles(()=>[a.view().state,a.view().request,a.view().grants.map(g=>g.assignment)],['Active',undefined,[beta.assignment]])
    assert.deepEqual(await a.call('beta'),ready('beta'))
    assert.deepEqual(calls,{alpha:4,beta:3,change:0})
    assert.deepEqual(await b.call('alpha'),ready('alpha'))
    assert.deepEqual(calls,{alpha:5,beta:3,change:0})
    assert.deepEqual([await a.now(),await b.now()],[a.session,b.session])
    assert.notEqual(a.session,b.session)

    // The first approval, delivered again, restores nothing.
    assert.equal((await a.decide('approve',alpha.request,scope(server,'alpha'))).status,409)
    assert.equal(await a.call('alpha'),null)
    assert.deepEqual(await a.end(assignment),ended)
    assert.deepEqual(b.view().grants.map(g=>g.assignment),[sibling.assignment])
    assert.deepEqual(calls,{alpha:5,beta:3,change:0})
    assert.equal(authorities().length,1)
  })

  run('ending an execution is separate, and an expired or completed assignment keeps its outcome',async t=>{
    const {calls,login,tick}=await setup(t)
    const owner=await login()
    const server=await owner.connect('Provider')
    const [a,b,c]=[await owner.agent('A',first),await owner.agent('B',second),await owner.agent('C',first)]
    const alpha=await a.approve('alpha',server),done=await c.approve('alpha',server) // At 1000, for 300 seconds
    tick(1100)
    const beta=await a.approve('beta',server),peer=await b.approve('alpha',server)
    tick(1300)
    // The time of alpha is over and the later approval of beta gave it none.
    for(let n=0;n<2;n++) assert.deepEqual(await a.end(alpha.assignment),{status:200,assignment:alpha.assignment,outcome:'expired'})
    assert.equal(await a.call('alpha'),null)
    assert.deepEqual(await a.call('beta'),ready('beta'))
    assert.deepEqual(calls,{alpha:3,beta:2,change:0})

    // The owner ends all of A at once.
    assert.equal((await a.decide('revoke')).status,200)
    await settles(()=>[a.view().state,a.view().grants,b.view().state],['Revoked',[],'Active'])
    for(const tool of ['alpha','beta']) assert.equal(await a.call(tool),null)
    assert.deepEqual(await a.end(alpha.assignment),{status:200,assignment:alpha.assignment,outcome:'expired'})
    assert.deepEqual(await a.end(beta.assignment),{status:200,assignment:beta.assignment,outcome:'cancelled'})
    assert.deepEqual(await b.call('alpha'),ready('alpha'))
    assert.deepEqual(calls,{alpha:4,beta:2,change:0})

    // C finishes its own work: a completed assignment stays completed.
    const {assignment}=await c.approve('beta',server)
    await c.close()
    await settles(()=>c.view().state,'Ended')
    assert.deepEqual(await c.end(assignment),{status:200,assignment,outcome:'completed'})
    assert.equal((await c.end(done.assignment)).outcome,'expired')
    assert.deepEqual(await b.call('alpha'),ready('alpha'))
    assert.equal(await b.now(),b.session)
    assert.deepEqual(b.view().grants.map(g=>g.assignment),[peer.assignment])
    assert.deepEqual(calls,{alpha:5,beta:3,change:0})
  })

  run('only a new execution that the owner registers and approves can read again',async t=>{
    const {calls,login}=await setup(t)
    const owner=await login()
    const server=await owner.connect('Provider')
    const a=await owner.agent('A',first)
    const old=await a.approve('alpha',server)
    assert.equal((await a.end(old.assignment)).outcome,'cancelled')
    await settles(()=>[a.view().state,a.view().grants],['Connected',[]]) // Nothing here says that it can still read.
    const fresh=await owner.agent('A again',second)
    assert.notEqual(fresh.execution,a.execution)
    const read=fresh.call('alpha'),request=await fresh.pending('alpha')
    assert.equal(calls.alpha,1) // Nothing before the approval.
    const {status,assignment}=await fresh.decide('approve',request,scope(server,'alpha'))
    assert.equal(status,200)
    assert.notEqual(assignment,old.assignment)
    assert.deepEqual(await read,ready('alpha'))
    // The old reference stays closed and reaches nothing of the new execution.
    assert.deepEqual(await fresh.end(old.assignment),{status:409})
    assert.deepEqual(await a.end(assignment),{status:409})
    assert.deepEqual(await a.end(old.assignment),{status:200,assignment:old.assignment,outcome:'cancelled'})
    assert.equal(await a.call('alpha'),null)
    assert.equal(a.view().request,undefined)
    assert.deepEqual(await fresh.call('alpha'),ready('alpha'))
    assert.deepEqual(calls,{alpha:3,beta:0,change:0})
    // The authority stops with the last execution. What it confirmed stays the answer.
    for(const who of [a,fresh]) assert.equal((await who.decide('revoke')).status,200)
    assert.deepEqual(await a.end(old.assignment),{status:200,assignment:old.assignment,outcome:'cancelled'})
  })

  run('the session lasts as long as its last assignment, and stays when none is left',async t=>{
    const {calls,login}=await setup(t)
    const owner=await login()
    const server=await owner.connect('Provider'),same=await owner.connect('Same tools')
    const a=await owner.agent('A',first),b=await owner.agent('B',second)
    const alpha=await a.approve('alpha',server)
    await delay(300)
    const beta=await a.approve('beta',server)
    await settles(()=>a.view().deadline,beta.deadline)
    assert.ok(beta.deadline-alpha.deadline>=300)
    // The one with the latest deadline ends, so the session is over with alpha.
    assert.equal((await a.end(beta.assignment)).outcome,'cancelled')
    await until('one grant',()=>a.view().grants.length===1)
    assert.ok(Math.abs(a.view().deadline-alpha.deadline)<100,`Session ${a.view().deadline}, alpha ${alpha.deadline}`)
    assert.deepEqual(await a.call('alpha'),ready('alpha'))
    // None is left. The session keeps the time that it has, and the worker can ask for another read.
    // A request that waits meanwhile changes nothing.
    const before=a.view().deadline
    const waiting=a.call('Same tools/beta'),undecided=await a.pending('beta')
    assert.equal((await a.end(alpha.assignment)).outcome,'cancelled')
    await settles(()=>[a.view().request,a.view().grants],[undecided,[]])
    assert.equal((await a.decide('deny',undecided)).status,200)
    assert.equal(await waiting,null)
    await settles(()=>[a.view().state,a.view().deadline],['Connected',before])
    const read=a.call('Same tools/alpha'),request=await a.pending('alpha')
    assert.equal((await a.decide('approve',request,scope(same,'alpha'))).status,200)
    assert.deepEqual(await read,ready('alpha'))
    // The source of an ended assignment can go without the session. B still has a live one on it.
    await b.approve('alpha',server)
    assert.equal((await owner.command({action:'remove',id:server})).status,200)
    await settles(()=>[a,b].map(who=>who.view().state),['Active','Revoked'])
    // The approval of the ended one, delivered again, does not look for that source.
    assert.equal((await a.decide('approve',alpha.request,scope(server,'alpha'))).status,409)
    assert.deepEqual(await a.call('Same tools/alpha'),ready('alpha'))
    assert.equal(await a.now(),a.session)
    assert.deepEqual(calls,{alpha:5,beta:1,change:0})
  })

  run('the command stops every use before the authority answers',async t=>{
    const {calls,login,hold,authorities}=await setup(t)
    const owner=await login()
    const server=await owner.connect('Provider')
    const [a,b]=[await owner.agent('A',first),await owner.agent('B',second)]
    const alpha=await a.approve('alpha',server)
    for(const [who,tool] of [[a,'beta'],[b,'alpha']]) await who.approve(tool,server)
    const {assignment}=alpha
    // Three commands reach the authority before the end does, and it will allow all three: the release of one call, the
    // start of another, and a repeat of the approval.
    const open=hold(),late=a.call('alpha')
    await until('the held call',()=>calls.alpha===3)
    const [authority]=authorities()
    process.kill(authority,'SIGSTOP')
    t.after(()=>{try{process.kill(authority,'SIGCONT')}catch{}}) // Else it never sees the signal that stops it.
    open()
    const early=a.call('alpha'),repeat=a.decide('approve',alpha.request,scope(server,'alpha'))
    await settles(()=>a.view().inFlight,2)
    await delay(300)
    let answered=false
    const ending=a.end(assignment).finally(()=>{answered=true})
    await until('the command',()=>a.view().grants.find(g=>g.assignment===assignment)?.ending)
    // A new call is refused here and now, while the authority is silent.
    assert.equal(await a.call('alpha'),null)
    assert.equal(answered,false)
    assert.equal(calls.alpha,3)
    process.kill(authority,'SIGCONT')
    assert.deepEqual(await ending,{status:200,assignment,outcome:'cancelled'})
    assert.deepEqual([await late,await early,(await repeat).status],[null,null,409])
    assert.equal(await a.call('alpha'),null)
    assert.deepEqual(calls,{alpha:3,beta:1,change:0})
    assert.deepEqual([await a.call('beta'),await b.call('alpha')],[ready('beta'),ready('alpha')])
    assert.deepEqual(calls,{alpha:4,beta:2,change:0})
    assert.deepEqual([await a.now(),await b.now()],[a.session,b.session])
  })

  run('an assignment that ends before the engine admits its call makes no call',async t=>{
    const {calls,login,trace,shut,authorities}=await setup(t)
    const owner=await login()
    const server=await owner.connect('Provider')
    const [a,b]=[await owner.agent('A',first),await owner.agent('B',second)]
    const read=a.call('alpha'),request=await a.pending('alpha')
    // The read is approved. The gateway opens its connection to the provider and has not asked the engine yet.
    const door=shut()
    const {status,assignment}=await a.decide('approve',request,scope(server,'alpha'))
    assert.equal(status,200)
    await until('the connection',()=>door.waiting()===1)
    assert.deepEqual(trace('engine').filter(row=>row[1]==='invoke'),[])
    assert.deepEqual(await a.end(assignment),{status:200,assignment,outcome:'cancelled'})
    door.open()
    assert.equal(await read,null)
    // The engine refused the same call, and the owner sees that it was blocked.
    await until('the outcome',()=>a.seen(request).includes('Blocked'))
    assert.ok(!a.seen(request).includes('Invoked'))
    assert.deepEqual(trace('engine').filter(row=>row[1]==='cancelled').map(row=>row[4]),[assignment])
    const asked=trace('engine').filter(row=>row[3]===request).map(([,phase,reason])=>[phase,reason==='approved'])
    assert.deepEqual(asked,[['invoke',false]])
    assert.deepEqual(calls,{alpha:0,beta:0,change:0})
    // The connection that it opened serves the other read, and B is approved on its own.
    await a.approve('beta',server)
    await b.approve('alpha',server)
    assert.deepEqual(calls,{alpha:1,beta:1,change:0})
    assert.equal(authorities().length,1)
  })

  run('a result that is at the provider when its assignment ends is withheld, and the other reads go on',async t=>{
    const {calls,login,trace,hold,nowhere}=await setup(t)
    const owner=await login()
    const server=await owner.connect('Provider')
    const [a,b]=[await owner.agent('A',first),await owner.agent('B',second)]
    const alpha=await a.approve('alpha',server),beta=await a.approve('beta',server)
    const sibling=await b.approve('alpha',server)
    const start=trace().length,secret='late-'+randomUUID()
    const open=hold(1,secret),late=a.call('alpha')
    await until('the held call',()=>calls.alpha===3)
    const call=await a.invoked(3)
    const {assignment}=alpha
    assert.deepEqual(await a.end(assignment),{status:200,assignment,outcome:'cancelled'})
    // The barrier is still closed.
    assert.deepEqual([await a.call('beta'),await b.call('alpha')],[ready('beta'),ready('alpha')])
    assert.deepEqual(calls,{alpha:4,beta:2,change:0})
    assert.deepEqual(trace('provider','answered','alpha',3),[])
    // The worker has its refusal before the provider answers.
    await settles(()=>trace('worker A','refused','alpha').length,1)
    open()
    assert.equal(await late,null)
    await until('the late answer',()=>trace('provider','answered','alpha',3).length)
    assert.deepEqual(await a.call('beta'),ready('beta')) // A round trip after it
    await settles(()=>a.seen(call),['Requested','Invoked','Withheld'])
    assert.equal(await a.call('alpha'),null)
    assert.deepEqual(calls,{alpha:4,beta:3,change:0})
    nowhere(secret)
    assert.deepEqual([await a.now(),await b.now()],[a.session,b.session])

    const engine=trace('engine').filter(row=>row[3]===call)
    assert.deepEqual(engine[0].slice(1,3),['invoke','approved'])
    assert.ok(!engine.some(([,phase,reason])=>phase==='release'&&reason==='approved'),JSON.stringify(engine))
    const rows=trace().slice(start)
    const at=(...start)=>{
      const n=rows.findIndex(row=>start.every((value,i)=>value===undefined||row[i]===value))
      assert.ok(n>=0,JSON.stringify(start))
      return n
    }
    const order=[at('engine','invoke','approved',call),at('provider','called','alpha',3),
      at('engine','cancelled',undefined,undefined,assignment),at('provider','called','beta',2),at('worker A','received','beta'),
      at('provider','called','alpha',4),at('worker B','received','alpha'),at('provider','answered','alpha',3)]
    assert.deepEqual(order,order.toSorted((x,y)=>x-y))
    // The gateway gives up the request before it asks the engine, so the refusal and the engine's record have no order.
    assert.ok(at('worker A','refused','alpha')<order.at(-1))
    // The trace, with names for the random references. The calls are numbered as the engine admits them.
    const names=new Map([[assignment,"A's alpha"],[beta.assignment,"A's beta"],[sibling.assignment,"B's alpha"]])
    for(const [who,,,id] of rows) if(who==='engine'&&!names.has(id)) names.set(id,'call '+(names.size-2))
    for(const [,,,,id] of rows) if(id&&!names.has(id)) names.set(id,'call '+(names.size-2))
    t.diagnostic('Engine '+(process.env.EPHEMERAL_ENGINE??'python')+', worker A '+first+', worker B '+second+'. The held call is '+names.get(call)+'.')
    rows.forEach((row,n)=>t.diagnostic(String(n+1).padStart(2)+' '+row.filter(value=>value!==null).map(value=>names.get(value)??value).join(' · ')))
  })

  run('the end of an assignment frees its places at once and stops no other call',async t=>{
    const {calls,login,trace,hold,cancelled,nowhere}=await setup(t)
    const owner=await login()
    const server=await owner.connect('Provider')
    const [a,b]=[await owner.agent('A',first),await owner.agent('B',second)]
    const {assignment}=await a.approve('alpha',server)
    await a.approve('beta',server)
    await b.approve('alpha',server)
    // Four calls of A are at the provider, on one connection, and one of B.
    const open=hold()
    const ended=[a.call('alpha'),a.call('alpha'),a.call('alpha')],others=[a.call('beta'),b.call('alpha')]
    await settles(()=>calls,{alpha:6,beta:2,change:0})
    await settles(()=>[a.view().inFlight,b.view().inFlight],[4,1])
    assert.equal(await a.call('beta'),null) // No place is free.
    assert.equal((await a.end(assignment)).outcome,'cancelled')
    // The workers have their answer while the barrier is closed. Only the calls of this assignment stopped.
    await settles(()=>[a.view().inFlight,b.view().inFlight],[1,1])
    assert.deepEqual(await Promise.all(ended),[null,null,null])
    others.push(a.call('beta'))
    await settles(()=>calls,{alpha:6,beta:3,change:0})
    assert.equal(trace('provider','answered').length,3) // Those of the three approvals
    // The provider hears of the three calls that stopped, and of no call that had ended before.
    await settles(cancelled,3)
    open()
    assert.deepEqual(await Promise.all(others),[ready('beta'),ready('alpha'),ready('beta')])
    await settles(()=>trace('provider','answered').length,9)
    assert.deepEqual(await a.call('beta'),ready('beta'))
    assert.deepEqual(calls,{alpha:6,beta:4,change:0})
    assert.equal(cancelled(),3)
    await settles(()=>['Withheld','Failed','Released'].map(what=>a.seen().filter(op=>op===what).length),[3,0,5])
    assert.equal(b.seen().filter(op=>op==='Released').length,2)
    nowhere()
    assert.deepEqual([await a.now(),await b.now()],[a.session,b.session])
  })

  run('a result that was released before the end stays released',async t=>{
    const {calls,login,trace}=await setup(t)
    const owner=await login()
    const server=await owner.connect('Provider')
    const a=await owner.agent('A',first),b=await owner.agent('B',second)
    const {assignment,request}=await a.approve('alpha',server)
    await b.approve('alpha',server)
    const before=['Requested','Waiting for approval','Approving','Approved','Invoked','Released']
    await settles(()=>a.seen(request),before)
    // The reply names the assignment and its state, and nothing about the result.
    assert.deepEqual(await a.end(assignment),{status:200,assignment,outcome:'cancelled'})
    await settles(()=>a.seen(request),[...before,'Ending assignment','Assignment ended'])
    await settles(()=>[a.view().invoked,a.view().released,a.view().grants],[1,1,[]])
    const rows=trace('engine')
    const released=rows.findIndex(row=>row[1]==='release'&&row[2]==='approved'&&row[3]===request)
    assert.ok(released>=0&&released<rows.findIndex(row=>row[1]==='cancelled'&&row[4]===assignment))
    assert.deepEqual(rows.filter(row=>row[3]===request).map(row=>row.slice(1,3)),[['invoke','approved'],['release','approved']])
    assert.deepEqual(calls,{alpha:2,beta:0,change:0})
  })

  // The engine has closed the assignment in all three, and the gateway does not know that yet.
  for(const loss of ['late','lost','lost with its process']) run('an end is not confirmed while the answer of the authority is '+loss,async t=>{
    const {calls,login,trace,hold,mute,authorities,nowhere}=await setup(t)
    const owner=await login()
    const server=await owner.connect('Provider')
    const [a,b]=[await owner.agent('A',first),await owner.agent('B',second)]
    const {assignment,request}=await a.approve('alpha',server)
    await a.approve('beta',server)
    await b.approve('alpha',server)
    const secret='late-'+randomUUID(),open=hold(1,secret),late=a.call('alpha')
    await until('the held call',()=>calls.alpha===3)
    const call=await a.invoked(3)
    const speak=mute()
    let answered=false
    const ending=a.end(assignment).finally(()=>{answered=true})
    await until('the decision',()=>trace('engine','cancelled').length)
    await until('the command',()=>a.view().grants.find(g=>g.assignment===assignment)?.ending)
    assert.equal(answered,false)
    assert.equal(await a.call('alpha'),null)
    assert.ok(!a.seen().includes('Assignment ended'))
    const confirmed={status:200,assignment,outcome:'cancelled'},unconfirmed={status:503,assignment,outcome:'unconfirmed'}
    if(loss==='late'){
      open()
      assert.equal(await late,null)
      assert.equal(answered,false)
      speak()
      assert.deepEqual(await ending,confirmed)
      assert.deepEqual(await a.end(assignment),confirmed)
      assert.deepEqual([await a.call('beta'),await b.call('alpha')],[ready('beta'),ready('alpha')])
      assert.deepEqual(calls,{alpha:4,beta:2,change:0})
    }else{
      if(loss!=='lost') process.kill(authorities()[0],'SIGKILL')
      assert.deepEqual(await ending,unconfirmed)
      // Without an engine nothing is left to read with. That is how the owner's view settles.
      await settles(()=>[a,b].map(who=>who.view().state),['Unavailable','Unavailable'])
      speak()
      open()
      assert.equal(await late,null)
      await until('the late answer',()=>trace('provider','answered','alpha',3).length)
      for(let n=0;n<2;n++) assert.deepEqual(await a.end(assignment),unconfirmed)
      assert.equal((await a.decide('approve',request,scope(server,'alpha'))).status,409)
      for(const [who,tool] of [[a,'alpha'],[a,'beta'],[b,'alpha']]) assert.equal(await who.call(tool),null)
      assert.deepEqual(calls,{alpha:3,beta:1,change:0})
      assert.equal(authorities().length,1) // Nothing started another one.
    }
    const wanted=loss==='late'?['Assignment ended']:['End unconfirmed','End unconfirmed','End unconfirmed']
    await settles(()=>a.seen().filter(op=>['Assignment ended','End unconfirmed'].includes(op)),wanted)
    await settles(()=>a.seen(call),['Requested','Invoked','Withheld'])
    nowhere(secret)
  })

  run('a result is withheld although the engine refused the end',async t=>{
    const {calls,login,tick,trace,hold,nowhere}=await setup(t)
    const owner=await login()
    const server=await owner.connect('Provider')
    const a=await owner.agent('A',first),b=await owner.agent('B',second)
    const {assignment}=await a.approve('alpha',server)
    await a.approve('beta',server)
    await b.approve('alpha',server)
    const secret='late-'+randomUUID(),open=hold(1,secret),late=a.call('alpha')
    await until('the held call',()=>calls.alpha===3)
    const call=await a.invoked(3)
    tick('nan')
    assert.deepEqual(await a.end(assignment),{status:503,assignment,outcome:'unconfirmed'})
    tick(1001)
    open()
    assert.equal(await late,null)
    await settles(()=>a.seen(call),['Requested','Invoked','Withheld'])
    // The assignment is still open in the engine, so its own records must not say that this result went out.
    assert.deepEqual(trace('engine').filter(row=>row[3]===call&&row[1]==='release'),[])
    assert.deepEqual([a.view().state,a.view().grants.find(g=>g.assignment===assignment)?.ending],['Active',true])
    assert.ok(!a.seen().includes('Assignment ended'))
    assert.deepEqual([await a.call('beta'),await b.call('alpha')],[ready('beta'),ready('alpha')])
    // The owner asks again and gets the state of the engine.
    assert.deepEqual(await a.end(assignment),{status:200,assignment,outcome:'cancelled'})
    await settles(()=>a.view().grants.map(g=>g.tool),['beta'])
    assert.equal(await a.call('alpha'),null)
    assert.deepEqual(calls,{alpha:4,beta:2,change:0})
    nowhere(secret)
  })

  run('an end that the authority does not answer or refuses is unconfirmed',async t=>{
    const {calls,login,tick,authorities}=await setup(t)
    const owner=await login()
    const server=await owner.connect('Provider')
    const a=await owner.agent('A',first)
    const {assignment}=await a.approve('alpha',server)
    await a.approve('beta',server)
    // No engine decides without a time, so it refuses the command and the assignment may still be open there.
    tick('nan')
    for(let n=0;n<2;n++) assert.deepEqual(await a.end(assignment),{status:503,assignment,outcome:'unconfirmed'})
    assert.equal(a.view().grants.find(g=>g.assignment===assignment).ending,true)
    tick(1001)
    assert.equal(await a.call('alpha'),null)
    assert.deepEqual(await a.call('beta'),ready('beta'))
    assert.deepEqual(calls,{alpha:1,beta:2,change:0})
    assert.deepEqual(await a.end(assignment),{status:200,assignment,outcome:'cancelled'})
    // A silent authority ends every execution that depends on it.
    const b=await owner.agent('B',second)
    const lost=await b.approve('alpha',server)
    const [authority]=authorities()
    process.kill(authority,'SIGSTOP')
    t.after(()=>{try{process.kill(authority,'SIGCONT')}catch{}})
    assert.deepEqual(await b.end(lost.assignment),{status:503,assignment:lost.assignment,outcome:'unconfirmed'})
    await settles(()=>[a,b].map(who=>who.view().state),['Unavailable','Unavailable'])
    for(const [who,tool] of [[a,'beta'],[b,'alpha']]) assert.equal(await who.call(tool),null)
    assert.deepEqual(calls,{alpha:2,beta:2,change:0})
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
    {...use,phase:'write'},{...use,phase:'end',worker:'b'},{...use,phase:'end',assignment:'0'.repeat(24)},
    {phase:'end',worker:'a'}]
  for(const command of refused) assert.deepEqual(await ask(command),{ok:false},JSON.stringify(command))
  // None of those spent a read.
  for(let n=0;n<20;n++) for(const phase of ['invoke','release']) assert.deepEqual(await ask({...use,phase,call:'n'+n}),{ok:true})
  assert.deepEqual(await ask({...use,call:'n20'}),{ok:false})
  // Ending one assignment of a worker leaves the other. The answer is the state in the engine, also for a repeat.
  const second=await ask({...approval,request:'r2',route:{...route,tool:'beta'}})
  const end={phase:'end',worker:'a',assignment}
  for(let n=0;n<2;n++) assert.deepEqual(await ask(end),{ok:true,outcome:'cancelled'})
  assert.deepEqual(await ask({...use,assignment:second.assignment,route:{...route,tool:'beta'},call:'b1'}),{ok:true})
  // Ending one worker leaves the other its grant.
  const sibling=await ask({...approval,worker:'b',request:'r3'})
  assert.deepEqual(await ask({phase:'close',worker:'a',outcome:'cancelled'}),{ok:true})
  assert.deepEqual(await ask(approval),granted)
  assert.deepEqual(await ask({...use,call:'n21'}),{ok:false})
  assert.deepEqual(await ask({...use,worker:'b',assignment:sibling.assignment,call:'s1'}),{ok:true})
})
