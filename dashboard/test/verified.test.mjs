// Who is behind an execution (#204): a process that the host started on a private channel, or whoever holds a key.
//
// The host is the unchanged runtime with its real MCP endpoint, owner commands, private authority process and Python SDK.
// The provider is a real MCP server on loopback that counts the calls it gets, with made-up data. It is a TEST INSTRUMENT.
// The product starts gateway_agent.py, which needs a local model. Here a python3 in PATH replaces that one program with the
// small worker below, which does what the test says over a control socket of its own. The start of the process, its channel,
// the SDK and the gateway stay the real ones. The model file and llama-server are made up and never used.
// gateway.test.mjs has the run with the real agent and a real model.
import {test,after} from 'node:test'
import assert from 'node:assert/strict'
import {createServer} from 'node:http'
import {createServer as listen} from 'node:net'
import {execFileSync,spawn} from 'node:child_process'
import {randomUUID} from 'node:crypto'
import {once} from 'node:events'
import {mkdirSync,mkdtempSync,readFileSync,rmSync,writeFileSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {delimiter,join} from 'node:path'
import {createInterface} from 'node:readline'
import {setTimeout as delay} from 'node:timers/promises'
import {fileURLToPath} from 'node:url'
import {Server} from '@modelcontextprotocol/sdk/server/index.js'
import {StreamableHTTPServerTransport} from '@modelcontextprotocol/sdk/server/streamableHttp.js'
import {CallToolRequestSchema,ListToolsRequestSchema} from '@modelcontextprotocol/sdk/types.js'
import {feeds} from '../server/feeds.mjs'
import {Gateway} from '../server/gateway.mjs'
import {record} from '../features/live-graph/network.mjs'

const app=fileURLToPath(new URL('..',import.meta.url))
const sdk=fileURLToPath(new URL('../../sdk/python',import.meta.url))
const python=execFileSync('python3',['-c','import sys; print(sys.executable)'],{encoding:'utf8'}).trim()
const rust=process.env.EPHEMERAL_ENGINE==='rust'
const sentinel='private-'+randomUUID()

// The same program for both kinds of execution. It has no check of its own: what it is told to send, it sends.
const program=`
import json, os, signal, socket, subprocess, sys
from jitaa_client import Agent

_, port = json.loads(sys.stdin.readline())
control = socket.create_connection(("127.0.0.1", int(port))).makefile("rw")
agent = None
replies = None


def do(op, *args):
    global agent, replies
    if op == "open":
        agent = Agent(*args[0]) if args[0] else Agent(channel=3)
        agent.__enter__()
    elif op == "list":
        return [[tool.get("title"), tool["name"]] for tool in agent.list_tools()]
    elif op == "call":
        return agent.call_tool(*args)
    elif op == "close":
        agent.close()
    elif op == "send":  # Raw bytes on the channel, past the SDK
        view = memoryview(args[0].encode())
        while view:
            view = view[os.write(3, view):]
    elif op == "receive":
        replies = replies or open(3, "rb", closefd=False)
        return json.loads(replies.readline())
    elif op == "half":  # Ends its own direction only
        socket.socket(fileno=os.dup(3)).shutdown(socket.SHUT_WR)
    elif op == "drop":  # The process goes on without its channel
        os.close(3)
    elif op == "leave":  # A process that outlives this one and holds a copy of the channel
        return subprocess.Popen(["sleep", "60"], pass_fds=[3]).pid
    elif op == "inherited":  # Can a program that this process starts use the channel?
        check = "import os, sys\\ntry: os.fstat(3)\\nexcept OSError: sys.exit(1)"
        return subprocess.run([sys.executable, "-c", check], close_fds=False).returncode == 0
    return True


print(json.dumps(os.getpid()), file=control, flush=True)
for line in control:
    try:
        reply = [None, do(*json.loads(line))]
    except Exception as error:
        reply = [type(error).__name__, None]
    print(json.dumps(reply), file=control, flush=True)
`

const dir=mkdtempSync(join(tmpdir(),'verified-')),path=name=>join(dir,name)
after(()=>rmSync(dir,{recursive:true}))
writeFileSync(path('worker.py'),program)
writeFileSync(path('python3'),`#!/bin/sh\ncase "$3" in *gateway_agent.py) exec "${python}" -B -u "${path('worker.py')}";; esac
exec "${python}" "$@"\n`,{mode:0o700})
writeFileSync(path('llama-server'),'#!/bin/sh\nexit 1\n',{mode:0o700})
writeFileSync(path('made-up.gguf'),'no model')
const modelId='1'.repeat(64)
writeFileSync(path('models.json'),JSON.stringify([{name:'Made up',path:path('made-up.gguf'),sha256:modelId}]))
mkdirSync(path('home'))
Object.assign(process.env,{PATH:dir+delimiter+process.env.PATH,HOME:path('home'),EA_GATEWAY_MODELS:path('models.json')})

async function until(what,fn,ms=20000){
  for(const end=Date.now()+ms;Date.now()<end;await delay(5)){
    const value=await fn()
    if(value) return value
  }
  throw Error('Timed out: '+what)
}
const alive=pid=>{try{process.kill(pid,0);return true}catch{return false}}

// A counting provider with two reads, and with `more` listed tools that nobody calls.
async function counting(t){
  const calls={alpha:0,beta:0}
  let held,more=0
  const server=createServer(async(req,res)=>{
    const service=new Server({name:'Counting test server',version:'1'},{capabilities:{tools:{}}})
    service.setRequestHandler(ListToolsRequestSchema,()=>({tools:[...Object.keys(calls),...Array.from({length:more},(_,n)=>'more-'+n)].map(name=>({name,
      annotations:{readOnlyHint:true},inputSchema:{type:'object',properties:{}}}))}))
    service.setRequestHandler(CallToolRequestSchema,async({params:{name}})=>{
      calls[name]++
      const barrier=held
      await barrier?.promise
      return {structuredContent:{status:barrier?sentinel:name+' ready',detail:sentinel},content:[]}
    })
    const transport=new StreamableHTTPServerTransport({sessionIdGenerator:undefined,enableJsonResponse:true})
    res.on('close',()=>service.close())
    await service.connect(transport)
    await transport.handleRequest(req,res)
  }).listen(0,'127.0.0.1')
  await once(server,'listening')
  t.after(()=>{held?.resolve();server.closeAllConnections();server.close()})
  return {calls,url:'http://127.0.0.1:'+server.address().port+'/mcp',list(n){more=n},
    hold(){held=Promise.withResolvers();return ()=>{const {resolve}=held;held=undefined;resolve()}}}
}

// Where a worker takes its orders. The host never sees this socket.
async function orders(t){
  const waiting=[]
  const server=listen(socket=>{
    socket.on('error',()=>{})
    const lines=createInterface({input:socket})[Symbol.asyncIterator]()
    waiting.shift().resolve((async()=>{
      const pid=JSON.parse((await lines.next()).value)
      t.after(()=>{if(alive(pid)) process.kill(pid,'SIGKILL')})
      return {pid,async raw(...order){
        socket.write(JSON.stringify(order)+'\n')
        const {value,done}=await lines.next()
        return done?['gone']:JSON.parse(value)
      },async ask(...order){
        const [error,value]=await this.raw(...order)
        return error?error==='PermissionError'?'refused':'lost':value
      }}
    })())
  }).listen(0,'127.0.0.1')
  await once(server,'listening')
  t.after(()=>server.close())
  return {port:String(server.address().port),next(){const gate=Promise.withResolvers();waiting.push(gate);return gate.promise}}
}

async function setup(t,file){
  const provider=await counting(t),control=await orders(t)
  let hub,origin
  const http=createServer((req,res)=>hub[req.url==='/ops/mcp'?'mcp':'ingest'](req,res,(status,body)=>{
    if(!res.headersSent) res.writeHead(status,{'content-type':'application/json'})
    res.end(body&&JSON.stringify(body))
  }))
  http.listen(0,'127.0.0.1')
  await once(http,'listening')
  origin='http://127.0.0.1:'+http.address().port
  hub=feeds(file,origin)
  t.after(()=>{hub.close();http.closeAllConnections();http.close()})
  const command=input=>new Promise((resolve,reject)=>hub.command('owner',input,(status,body)=>resolve({status,...body})).catch(reject))
  const source=id=>hub.snapshot('owner').sources.find(s=>s.id===id)
  async function connection(name,more){
    const {id,status}=await command({action:'add',config:{name,type:'mcp',url:provider.url,...more}})
    assert.equal(status,201)
    await until('the listing',()=>source(id).state==='Synced')
    return id
  }
  const found=()=>hub.snapshot('owner').sources.filter(s=>s.type==='mcp').map(s=>s.id)
  // Raw HTTP, as a client with no checks sends it.
  const http_=(key,body,headers={},method='POST')=>fetch(origin+'/ops/mcp',{method,headers:{'content-type':'application/json',
    accept:'application/json, text/event-stream',...(key&&{authorization:'Bearer '+key}),...headers},body:body&&JSON.stringify(body)})
  const start={
    // The host starts the process. The answer to the owner has nothing that would let anybody in.
    async supervised(name,discover=found()){
      const next=control.next()
      const {id,status,...rest}=await command({action:'add',config:{name,type:'gateway',route:{local:true,discover,modelId,task:control.port}}})
      assert.deepEqual([status,rest],[201,{credential:undefined}])
      return {id,process:await next,connect:[]}
    },
    // The owner's own process with a key.
    async 'session only'(name,discover=found()){
      const next=control.next()
      const {id,status,credential}=await command({action:'add',config:{name,type:'gateway',route:{local:false,discover}}})
      assert.equal(status,201)
      const child=spawn(python,['-B','-u',path('worker.py')],{stdio:['pipe','ignore','inherit'],env:{...process.env,PYTHONPATH:sdk}})
      child.stdin.end(JSON.stringify([null,control.port])+'\n')
      return {id,credential,process:await next,connect:[origin+'/ops/mcp',credential]}
    },
  }
  async function agent(kind,name,open=true){
    const {id,credential,process:worker,connect}=await start[kind](name)
    const view=()=>source(id).gateway,{execution}=view()
    const decision=(decision,more)=>command({action:'decision',decision,id,execution,...more})
    const rows=()=>hub.snapshot('owner').events.filter(e=>e.source===id).reverse()
    const names=async()=>{
      const list=await worker.ask('list')
      return assert.ok(Array.isArray(list),String(list)),list
    }
    const self={id,credential,worker,execution,view,decision,rows,names,
      engine:()=>hub.snapshot('owner').decisions.filter(d=>d.source===id).reverse(),
      async open(){
        assert.equal(await worker.ask('open',connect),true)
        await until('the connection',()=>view().state==='Connected')
      },
      // The first read of that name on that connection
      async tool(title,server=0){return (await names()).filter(([name])=>name===title)[server][1]},
      async pending(){return (await until('a request',()=>view().state==='Needs approval'&&view())).request},
      approval:(request,server,tool)=>decision('approve',{request,scope:{server,tool,fields:['status'],input:{},trusted:true}}),
      async approve(server,title='alpha',at=0){
        const read=worker.ask('call',await self.tool(title,at)),request=await self.pending()
        const {status,assignment}=await self.approval(request,server,title)
        assert.equal(status,200)
        assert.deepEqual(await read,{status:title+' ready'})
        return {request,assignment}
      },
      over:state=>until('the end',()=>view().closed&&!['Closing','Revoking'].includes(view().state)&&(!state||view().state===state)),
    }
    if(open) await self.open()
    return self
  }
  return {...provider,hub,origin,command,source,connection,agent,http:http_,control}
}
const phases=agent=>agent.engine().map(d=>d.operation)
const count=(rows,operation)=>rows.filter(r=>r.operation===operation).length

// Acceptance 1. The two share the program, its task, its model and what it says of itself.
for(const kind of ['supervised','session only']) test(`two ${kind} executions of the same agent have their own alias and authority`,{timeout:60000},async t=>{
  const {calls,connection,agent}=await setup(t),server=await connection('Provider')
  const a=await agent(kind,'A'),b=await agent(kind,'B')
  assert.notEqual(a.execution,b.execution)
  assert.deepEqual([a,b].map(x=>x.view().supervised),Array(2).fill(kind==='supervised'))
  const first=await a.approve(server)
  // The approval of A is nothing to B, which needs its own.
  const read=b.worker.ask('call',await b.tool('alpha')),request=await b.pending()
  assert.deepEqual([calls.alpha,b.view().grants],[1,[]])
  assert.equal((await b.approval(first.request,server,'alpha')).status,409)
  assert.equal((await b.decision('end',{assignment:first.assignment})).status,409)
  const second=await b.approval(request,server,'alpha')
  assert.deepEqual([second.status,await read],[200,{status:'alpha ready'}])
  assert.notEqual(second.assignment,first.assignment)
  assert.equal((await a.decision('revoke')).status,200)
  assert.notDeepEqual(await a.worker.ask('call',await b.tool('alpha')),{status:'alpha ready'})
  assert.deepEqual(await b.worker.ask('call',await b.tool('alpha')),{status:'alpha ready'})
  assert.deepEqual([calls.alpha,a.view().state,b.view().state],[3,'Revoked','Active'])
})

// Acceptance 1 and 3. Everything that a client can say of itself, in every place where it can say it.
test('no label, ID, key or session that a client sends changes who it is',{timeout:60000},async t=>{
  const {calls,connection,agent,http,hub,command,source,origin}=await setup(t)
  const server=await connection('Verified',{verified:true})
  const a=await agent('supervised','A'),b=await agent('session only','B',false)
  const {assignment,request}=await a.approve(server)
  assert.ok(!JSON.stringify(hub.snapshot('owner')).includes('ea_mcp_'))

  // Nothing that the owner or a client can see of A opens it over HTTP.
  const hello=(name,more)=>({jsonrpc:'2.0',id:1,method:'initialize',params:{protocolVersion:'2025-11-25',capabilities:{},
    clientInfo:{name,version:'1'},...more}})
  for(const secret of [undefined,a.execution,a.id,assignment,request,'undefined','ea_mcp_'+'0'.repeat(64),'ea_mcp_'+a.execution.replaceAll('-','').repeat(2)])
    assert.ok([401,403].includes((await http(secret,hello('A'))).status),String(secret))

  // B claims to be A in its name, headers, trace, _meta and arguments.
  const claims={execution:a.execution,worker:a.execution,alias:a.execution,assignment,supervised:true,channel:3,pid:a.worker.pid}
  const told={'x-execution':a.execution,'x-worker':a.execution,'x-supervised':'true',baggage:'supervised=true,execution='+a.execution,
    traceparent:'00-'+a.execution.replaceAll('-','')+'-0000000000000001-01'}
  assert.equal((await http(b.credential,hello('A'),{'mcp-session-id':a.execution})).status,403)
  const opened=await http(b.credential,hello('A',{_meta:claims,...claims}),told)
  assert.equal(opened.status,200)
  const session={...told,'mcp-session-id':opened.headers.get('mcp-session-id')}
  await http(b.credential,{jsonrpc:'2.0',method:'notifications/initialized',params:{_meta:claims}},session)
  await until('the connection of B',()=>b.view().state==='Connected')
  const name=await a.tool('alpha')
  const send=async(args,more,headers=session)=>(await http(b.credential,{jsonrpc:'2.0',id:2,method:'tools/call',params:{name,arguments:args,_meta:claims,...more}},headers))
  await http(b.credential,{jsonrpc:'2.0',id:3,method:'tools/list',params:{_meta:claims}},session)
  for(const args of [{},claims,{execution:a.execution}]) assert.equal((await (await send(args,claims)).json()).result.isError,true)
  assert.equal((await send({},{},{...session,'mcp-session-id':a.execution})).status,403)
  // The session of B, given with no key or the ID of A, is nothing either.
  for(const key of [undefined,a.execution]) assert.ok([401,403].includes((await http(key,hello('A'),session)).status))

  // A claims to be B, and opens its own session once more.
  for(const frame of [hello('B',{_meta:{execution:b.execution,supervised:false}}),
    {jsonrpc:'2.0',id:4,method:'tools/call',params:{name,arguments:{},_meta:{execution:b.execution,session:session['mcp-session-id']}}}])
    await a.worker.ask('send',JSON.stringify(frame)+'\n')
  await until('the read of A',()=>calls.alpha===2)

  // An exporter reports under the name and the execution of A. Its key opens no session, and no key of a session reports.
  const {id:exporter,token}=await command({action:'add',config:{name:'Exporter',type:'agent'}})
  const report=key=>fetch(origin+'/ops/v1/traces',{method:'POST',headers:{'content-type':'application/json',authorization:'Bearer '+key},
    body:JSON.stringify({resourceSpans:[{resource:{attributes:Object.entries({...claims,'service.name':'A'}).map(([key,value])=>({key,value:{stringValue:String(value)}}))},
      scopeSpans:[{spans:[{traceId:'1'.repeat(32),spanId:'2'.repeat(16),name:'execute_tool alpha',startTimeUnixNano:Date.now()+'000000',endTimeUnixNano:Date.now()+'000000',
        attributes:[{key:'gen_ai.tool.name',value:{stringValue:'alpha'}},{key:'supervised',value:{boolValue:true}}]}]}]}]})})
  assert.equal((await report(token)).status,200)
  await until('the report',()=>source(exporter).state==='Traces received')
  assert.ok([401,403].includes((await report(b.credential)).status))
  assert.ok([401,403].includes((await http(token,hello('A'))).status))
  assert.deepEqual([a,b].map(x=>[x.view().execution,x.view().supervised]),[[a.execution,true],[b.execution,false]])
  assert.deepEqual([b.view().state,b.view().grants,b.view().invoked,b.view().request],['Connected',[],0,undefined])
  assert.equal(count(b.rows(),'Waiting for approval'),0)
  assert.equal(count(b.rows(),'Blocked'),3)
  assert.deepEqual(calls,{alpha:2,beta:0})
  const now=hub.snapshot('owner'),file=record({feeds:{...now,state:'Connected'},rows:now.events})
  assert.deepEqual(file.sources.map(s=>[s.name,s.label]),[['Verified','Mediated reads'],['A','Mediated · Supervised'],
    ['B','Mediated · Session only'],['Exporter','Reported only']])
  assert.equal(source(exporter).gateway,undefined)
})

// Acceptance 2. Each way in which the host can lose its worker, with the read that was approved for it.
const losses={
  'a killed child':{state:'Unavailable',lose:a=>process.kill(a.worker.pid,'SIGKILL')},
  'a dead child whose own child still holds the channel':{state:'Unavailable',async lose(a,t){
    const pid=await a.worker.ask('leave')
    t.after(()=>{if(alive(pid)) process.kill(pid,'SIGKILL')})
    process.kill(a.worker.pid,'SIGKILL')
    return ()=>assert.ok(alive(pid))
  }},
  'a worker that gave up its channel and goes on':{state:'Unavailable',lose:a=>a.worker.ask('drop')},
  'a worker that ended its session':{state:'Ended',lose:a=>a.worker.ask('close')},
  'an owner who ended it':{state:'Revoked',lose:a=>a.decision('revoke')},
}
for(const [what,{state,lose}] of Object.entries(losses)) test('nothing is left of an execution after '+what,{timeout:60000},async t=>{
  const {calls,connection,agent,command}=await setup(t),server=await connection('Verified',{verified:true})
  const a=await agent('supervised','A'),{assignment,request}=await a.approve(server),peer=await agent('supervised','Peer')
  await peer.approve(server)
  const check=await lose(a,t)
  await a.over(state)
  if(typeof check==='function') check()
  // The engine heard it for this assignment, and the peer goes on.
  assert.deepEqual(a.engine().filter(d=>d.assignment===assignment).at(-1).operation,state==='Ended'?'completed':'cancelled')
  assert.deepEqual(await peer.worker.ask('call',await peer.tool('alpha')),{status:'alpha ready'})
  assert.deepEqual(calls,{alpha:3,beta:0})
  // What it still writes goes nowhere, and no approval brings it back.
  const invoked=a.view().invoked,seen=a.view().calls
  if(alive(a.worker.pid)){
    await a.worker.raw('send',JSON.stringify({jsonrpc:'2.0',id:9,method:'tools/call',params:{name:'alpha'}})+'\n')
    assert.equal(await a.worker.ask('open',[]),'lost')
  }
  for(const decision of ['approve','deny','revoke']) assert.equal((await a.decision(decision,{request,
    scope:decision==='approve'?{server,tool:'alpha',fields:['status'],input:{},trusted:true}:undefined})).status,409)
  // The replacement of the same program is another execution. It starts with nothing and has to ask.
  const next=await agent('supervised','A2'),read=next.worker.ask('call',await next.tool('alpha')),asked=await next.pending()
  assert.notEqual(next.execution,a.execution)
  assert.deepEqual([next.view().grants,calls.alpha],[[],3])
  assert.equal((await next.approval(request,server,'alpha')).status,409)
  const {assignment:fresh}=await next.approval(asked,server,'alpha')
  assert.deepEqual(await read,{status:'alpha ready'})
  assert.notEqual(fresh,assignment)
  assert.deepEqual([calls.alpha,a.view().invoked,a.view().calls],[4,invoked,seen])
  assert.equal((await command({action:'remove',id:a.id})).status,200)
})

for(const [what,lose] of [['killed',a=>process.kill(a.worker.pid,'SIGKILL')],['cut off by the owner',a=>a.decision('revoke')]])
test(`a worker that is ${what} while the provider holds its reply gets nothing`,{timeout:60000},async t=>{
  const {calls,hold,hub,connection,agent}=await setup(t),server=await connection('Verified',{verified:true})
  const a=await agent('supervised','A')
  await a.approve(server)
  const answer=hold(),read=a.worker.raw('call',await a.tool('alpha'))
  await until('the call at the provider',()=>calls.alpha===2)
  await lose(a)
  await until('the end of the authority',()=>a.view().closed)
  answer()
  await a.over()
  await until('the outcome',()=>count(a.rows(),'Withheld')===1)
  assert.deepEqual([a.view().invoked,a.view().released,count(a.rows(),'Released'),phases(a).filter(p=>p==='release').length],[2,1,1,1])
  assert.ok(!JSON.stringify([await read,hub.snapshot('owner')]).includes(sentinel))
  assert.equal(calls.alpha,2)
})

// Acceptance 2. There is no renewal: a new key is a new execution, and a session opens once.
test('a new key or a new session gives no scope and no time',{timeout:60000},async t=>{
  const {calls,connection,agent,http,command}=await setup(t),server=await connection('Provider')
  const a=await agent('supervised','A'),b=await agent('session only','B')
  for(const x of [a,b]) await x.approve(server)
  const held=x=>[x.view().deadline,x.view().grants.map(g=>[g.assignment,g.reads,g.deadline]),phases(x)]
  const before=[a,b].map(held)
  const hello={jsonrpc:'2.0',id:1,method:'initialize',params:{protocolVersion:'2025-11-25',capabilities:{},clientInfo:{name:'again',version:'1'}}}
  assert.equal((await http(b.credential,hello)).status,403)
  for(const x of [a,b]) assert.equal((await command({action:'rotate',id:x.id})).status,400)
  // On the channel the same worker says hello again. It is the same execution, with what it had.
  await a.worker.ask('send',JSON.stringify(hello)+'\n'+JSON.stringify({jsonrpc:'2.0',method:'notifications/initialized'})+'\n')
  assert.equal((await a.worker.ask('receive')).result.serverInfo.name,'Ephemeral Agents gateway')
  assert.deepEqual([a,b].map(held),before)
  for(const [kind,old] of [['supervised',a],['session only',b]]){
    const next=await agent(kind,'Next '+kind),read=next.worker.ask('call',await next.tool('alpha')),request=await next.pending()
    assert.notEqual(next.execution,old.execution)
    assert.deepEqual([next.view().grants,calls.alpha],[[],2])
    assert.equal((await next.decision('deny',{request})).status,200)
    assert.equal(await read,'refused')
  }
  assert.deepEqual([[a,b].map(held),calls.alpha],[before,2])
})

// Acceptance 3, each way to a read on a connection that requires a verified execution.
test('a session-only execution reaches no provider on a verified connection, directly or by an approval',{timeout:60000},async t=>{
  const {calls,connection,agent,command}=await setup(t)
  const open=await connection('Open'),server=await connection('Verified',{verified:true})
  const a=await agent('supervised','A'),b=await agent('session only','B')
  // Refused without a question to the owner, as often as it asks.
  for(let n=0;n<2;n++) assert.equal(await b.worker.ask('call',await b.tool('alpha',1)),'refused')
  assert.deepEqual([b.view().state,b.view().request,b.view().grants,b.rows().filter(r=>r.operation==='Waiting for approval')],['Connected',undefined,[],[]])
  assert.deepEqual(b.rows().filter(r=>r.operation==='Blocked').map(r=>r.connection),[server,server])
  assert.deepEqual([calls.alpha,phases(b)],[0,[]])
  // The supervised one is asked for, reads, and a repeated approval stays its own.
  const {request,assignment}=await a.approve(server,'alpha',1)
  assert.equal((await a.approval(request,server,'alpha')).assignment,assignment)
  assert.equal((await b.approval(request,server,'alpha')).status,409)
  assert.equal(await b.worker.ask('call',await b.tool('alpha',1)),'refused')
  // The connection without the requirement is as it was, for both.
  await b.approve(open)
  assert.deepEqual([calls.alpha,b.view().invoked],[2,1])
  // An agent with a key and one fixed tool there would only ever be refused.
  const fixed=server=>command({action:'add',config:{name:'Fixed '+server,type:'gateway',
    route:{server,tool:'alpha',fields:['status'],input:{},trusted:true}}})
  assert.deepEqual([(await fixed(server)).status,(await fixed(open)).status],[400,201])
})

test('a verified agent cannot pass a read on to a session-only execution',{timeout:60000},async t=>{
  const {calls,connection,agent}=await setup(t),server=await connection('Verified',{verified:true}),open=await connection('Open')
  const a=await agent('supervised','A'),b=await agent('session only','B'),c=await agent('supervised','C')
  const allow=assignment=>a.decision('delegate',{assignment,recipients:[b.execution,c.execution],grants:2,reads:4,seconds:60})
  const reads=await a.approve(server),allowance=await allow(reads.assignment)
  if(!rust) return assert.equal(allowance.status,409) // The Python engine has no delegation.
  assert.equal(allowance.status,200)
  const pass=(to,allowance)=>a.worker.ask('call','delegate_read',{allowance,worker:to.execution,reads:1,seconds:30})
  assert.equal(await pass(b,allowance.assignment),'refused')
  assert.deepEqual([phases(a).filter(p=>p==='delegate'),b.engine(),b.view().grants],[[],[],[]])
  assert.equal(await b.worker.ask('call',await b.tool('alpha')),'refused')
  assert.equal(calls.alpha,1)
  // A supervised one can have it, and a session-only one can have a read without the requirement.
  assert.equal(typeof (await pass(c,allowance.assignment)).grant,'string')
  assert.deepEqual(await c.worker.ask('call',await c.tool('alpha')),{status:'alpha ready'})
  const other=await allow((await a.approve(open,'beta',1)).assignment)
  assert.equal(typeof (await pass(b,other.assignment)).grant,'string')
  assert.deepEqual(await b.worker.ask('call',await b.tool('beta',1)),{status:'beta ready'})
  assert.deepEqual(calls,{alpha:2,beta:2})
})

test('a connection that is added again with the requirement leaves a session-only execution nothing',{timeout:60000},async t=>{
  const {calls,connection,agent,command,source}=await setup(t)
  const open=await connection('Provider'),b=await agent('session only','B'),old=await b.tool('alpha')
  await b.approve(open)
  assert.equal((await command({action:'remove',id:open})).status,200)
  await connection('Provider',{verified:true})
  assert.ok(!(await b.names()).some(([title])=>title==='alpha')) // It is another connection, and the owner did not name it for B.
  const c=await agent('session only','C'),fresh=await c.tool('alpha')
  for(const [who,name] of [[b,old],[b,fresh],[c,fresh]]) assert.equal(await who.worker.ask('call',name),'refused')
  assert.equal(count(c.rows(),'Waiting for approval'),0)
  assert.deepEqual([calls.alpha,b.view().grants,count(b.rows(),'Waiting for approval')],[1,[],1])

  // A reviewed local server keeps its ID when it is connected again.
  const log=path('fixture'),lines=()=>readFileSync(log,'utf8').split('\n').filter(line=>line==='called').length
  writeFileSync(path('home/.claude.json'),JSON.stringify({mcpServers:{Local:{command:process.execPath,
    args:[join(app,'test/machine-fixture.mjs')],cwd:app,env:{TEST_LOG:log}}}}))
  const connect=async verified=>{
    const {servers}=await command({action:'machine'}),{id,version}=servers.find(s=>!s.problem)
    const {id:source_,status}=await command({action:'connect',config:{name:'Local',id,version,confirmed:true,verified}})
    assert.equal(status,201)
    await until('the listing',()=>source(source_).state==='Synced')
    return source_
  }
  const local=await connect(false),d=await agent('session only','D')
  const read=d.worker.ask('call',await d.tool('read_status')),request=await d.pending()
  const scope={server:local,tool:'read_status',fields:['ready'],input:{},trusted:true}
  assert.equal((await d.decision('approve',{request,scope})).status,200)
  assert.deepEqual(await read,{ready:3})
  process.kill(Number(readFileSync(log+'.pid','utf8')),'SIGKILL')
  await until('the loss of the server',()=>source(local).problem)
  assert.equal(await connect(true),local)
  assert.equal(await d.worker.ask('call',await d.tool('read_status')),'refused')
  assert.deepEqual([lines(),d.view().request,d.view().grants],[1,undefined,[]])
  const a=await agent('supervised','A'),again=a.worker.ask('call',await a.tool('read_status'))
  assert.equal((await a.decision('approve',{request:await a.pending(),scope})).status,200)
  assert.deepEqual([await again,lines()],[{ready:3},2])
})

// No cluster here: the feed is made up, and the gateway and its engine are the real ones.
test('the requirement holds from the moment it is there, also for Kubernetes and in the middle of a call',{timeout:60000},async t=>{
  const job={kind:'Job',name:'batch',namespace:'default',uid:'job-id'}
  const feed={id:'watch',name:'Jobs',type:'k8s',cluster:'local',context:'lab',items:[job]}
  let asked=0,held=Promise.withResolvers()
  async function execution(){
    const gateway=new Gateway({name:'Reader',dynamic:true},()=>{},()=>[feed])
    t.after(()=>gateway.dispose())
    gateway.issue()
    gateway.state='Connected'
    gateway.connect=async()=>({callTool:async()=>{asked++;await held.promise;return {structuredContent:{count:1,desired:1}}}})
    const call=(name,args)=>gateway.call({name,arguments:args},{signal:new AbortController().signal})
    await call('discover_workloads',{kind:'Job'})
    return {gateway,read:()=>call('job_completions',{source:feed.id,uid:job.uid})}
  }
  // While the owner decides.
  const one=await execution(),waits=one.read()
  await until('a request',()=>one.gateway.view().request)
  feed.verified=true
  assert.equal(await one.gateway.decide('approve',one.gateway.view().request),false)
  assert.equal((await waits).isError,true)
  assert.deepEqual([asked,one.gateway.view().grants],[0,[]])
  // While the provider holds the reply of an approved read. A repeated approval changes nothing then.
  feed.verified=false
  const two=await execution(),read=two.read()
  const request=await until('a request',()=>two.gateway.view().request)
  assert.ok(await two.gateway.decide('approve',request))
  await until('the call',()=>asked===1)
  feed.verified=true
  held.resolve()
  assert.equal((await read).isError,true)
  await two.gateway.decide('approve',request)
  assert.equal((await two.read()).isError,true)
  assert.deepEqual([asked,two.gateway.view().released],[1,0])
  // And from the start.
  const three=await execution()
  assert.equal((await three.read()).isError,true)
  assert.deepEqual([asked,three.gateway.view().state,three.gateway.view().request],[1,'Connected',undefined])
})

// A client with no checks of its own, on the channel and over HTTP.
const call=(id,name,args={})=>({jsonrpc:'2.0',id,method:'tools/call',params:{name,arguments:args}})
test('raw frames get no more than the SDK does, on both channels',{timeout:60000},async t=>{
  const {calls,connection,agent,http}=await setup(t),server=await connection('Provider')
  const a=await agent('supervised','A',false),b=await agent('session only','B',false)
  const hello={jsonrpc:'2.0',id:'h',method:'initialize',params:{protocolVersion:'2025-11-25',capabilities:{},clientInfo:{name:'raw',version:'1'}}}
  const ready={jsonrpc:'2.0',method:'notifications/initialized'}
  let session={}
  const clients=[
    [a,frame=>a.worker.ask('send',typeof frame==='string'?frame:JSON.stringify(frame)+'\n').then(()=>frame.id&&a.worker.ask('receive'))],
    [b,async frame=>{
      const res=await http(b.credential,frame,session)
      if(res.headers.has('mcp-session-id')) session={'mcp-session-id':res.headers.get('mcp-session-id')}
      return res.status===200?res.json():res.status
    }],
  ]
  for(const [agent,send] of clients){
    // Before the session is open, on a name that somebody might have approved for another one.
    const early=await send(call(1,'alpha'))
    assert.ok(early===403||early.result.isError)
    assert.equal(agent.view().state,agent===a?'Loading model':'Waiting for agent')
    assert.equal((await send(hello)).id,'h')
    await send(ready)
    await until('the connection',()=>agent.view().state==='Connected')
    const {result}=await send({jsonrpc:'2.0',id:2,method:'tools/list'}),{name}=result.tools.find(tool=>tool.title==='alpha')
    for(const [n,args] of [['alpha'],['unlisted'],['delegate_read',{allowance:'x',worker:a.execution,reads:1,seconds:1}],
      [name,{status:'ready'}]].entries()) assert.equal((await send(call(10+n,...args))).result.isError,true)
    assert.equal(agent.view().request,undefined)
    const read=send(call(3,name)),request=await agent.pending()
    assert.equal(calls.alpha,agent===a?0:1)
    assert.equal((await agent.approval(request,server,'alpha')).status,200)
    assert.deepEqual((await read).result.structuredContent,{status:'alpha ready'})
  }
  // What is no frame is dropped. What follows it on the channel is read as before.
  await a.worker.ask('send','no json\n[]\n'+JSON.stringify([call(20,'alpha')])+'\n{"jsonrpc":"2.0"}\n'+JSON.stringify({jsonrpc:'2.0',id:21,method:'ping'})+'\n')
  assert.deepEqual(await a.worker.ask('receive'),{jsonrpc:'2.0',id:21,result:{}})
  assert.deepEqual([calls,a.view().calls,a.view().invoked],[{alpha:2,beta:0},6,1])
})

const flood=[
  ['a frame without an end',async a=>a.worker.raw('send','x'.repeat(200000))],
  ['a whole frame that is too long',async a=>a.worker.raw('send',JSON.stringify(call(1,'alpha',{text:'x'.repeat(200000)}))+'\n')],
  // In small parts, so that no part is near the limit of one frame.
  ['requests whose replies it never reads',async a=>{
    const frames=(JSON.stringify({jsonrpc:'2.0',id:1,method:'tools/list'})+'\n').repeat(20)
    for(let n=0;n<400&&!a.view().closed;n++){
      await a.worker.raw('send',frames)
      await delay(10)
    }
  }],
  ['the end of its own direction while replies wait for it',async a=>{
    await a.worker.ask('send',(JSON.stringify({jsonrpc:'2.0',id:1,method:'tools/list'})+'\n').repeat(5))
    await a.worker.ask('half')
  }],
]
for(const [what,send] of flood) test('a supervised worker that sends '+what+' is over',{timeout:60000},async t=>{
  const {calls,connection,agent,list}=await setup(t)
  list(400)
  const server=await connection('Provider'),a=await agent('supervised','A')
  await a.approve(server)
  await send(a)
  await a.over('Unavailable')
  assert.equal(phases(a).at(-1),'cancelled')
  assert.deepEqual([calls.alpha,alive(a.worker.pid)],[1,true])
})

test('a program that a supervised worker starts does not get its channel',{timeout:60000},async t=>{
  const {agent}=await setup(t),a=await agent('supervised','A')
  assert.equal(await a.worker.ask('inherited'),false)
})

// Here the test plays the host, so this says something about the client only: after an answer that is not clear, the channel
// is over, and no later answer can be taken for the next one.
test('the client gives up its channel after any answer that is not clear',()=>{
  const cases=`
import json, os, socket
from threading import Barrier, Thread
from jitaa_client import Agent


def host(*answers, late=b""):
    "One client on a channel whose host opens the session and then gives these answers"
    ours, theirs = socket.socketpair()
    seen = []

    def play():
        lines = ours.makefile("rb")
        for answer in (lambda req: {"result": {"protocolVersion": "2025-11-25"}}, None, *answers):
            line = lines.readline()
            if not line:
                return
            req = json.loads(line)
            seen.append(req["method"])
            if answer is None:
                continue
            reply = answer(req)
            if reply is not None:
                ours.sendall(reply if isinstance(reply, bytes) else json.dumps({"jsonrpc": "2.0", "id": req["id"], **reply}).encode() + b"\\n")
        ours.shutdown(socket.SHUT_WR)

    Thread(target=play, daemon=True).start()
    return Agent(channel=theirs, timeout=1).__enter__(), seen, theirs


def fails(call, *args):
    try:
        call(*args)
    except Exception as error:
        return type(error).__name__
    return "answered"


good = lambda req: {"result": {"structuredContent": {"n": req["params"]["name"]}}}
refused = lambda req: {"result": {"isError": True}}
broken = lambda req: {"result": {"isError": True, "_meta": {"jitaa/error": {"code": "tool_failed", "reference": "r-1"}}}}
out = {}
for name, answer in {
    "another id": lambda req: {**good(req), "id": "other"},
    "no json": lambda req: b"no json\\n",
    "too long": lambda req: b"x" * (1024 * 1024 + 1),
    "the end": lambda req: b"",
    "silence": lambda req: None,
}.items():
    agent, seen, channel = host(answer, *([] if name == "the end" else [good]))
    out[name] = [fails(agent.call_tool, "a"), fails(agent.call_tool, "b"), channel.fileno(), seen.count("tools/call")]
agent, seen, channel = host(refused, good, good)
out["clear"] = [fails(agent.call_tool, "a"), fails(agent.call_tool, "b", {"no": b"json"}), agent.call_tool("c"), os.get_inheritable(channel.fileno())]
agent, seen, channel = host(broken, good)
try:
    agent.call_tool("a")
except PermissionError as error:  # An agent from before ToolFailed catches only this.
    out["broken"] = [type(error).__name__, error.reference, "r-1" in str(error), agent.call_tool("b")]
agent, seen, channel = host(*[good] * 40)
start, got = Barrier(4), []
def ask(n):
    start.wait()
    got.extend(agent.call_tool(f"{n}-{i}")["n"] == f"{n}-{i}" for i in range(10))
threads = [Thread(target=ask, args=(n,)) for n in range(4)]
[t.start() for t in threads], [t.join() for t in threads]
out["threads"] = [len(got), all(got)]
out["both"] = [fails(lambda: Agent("http://127.0.0.1:1/ops/mcp", channel=channel)), fails(lambda: Agent(token="k", channel=channel))]
print(json.dumps(out))
`
  assert.deepEqual(JSON.parse(execFileSync(python,['-B','-c',cases],{env:{...process.env,PYTHONPATH:sdk},encoding:'utf8',timeout:30000})),{
    'another id':['RuntimeError','RuntimeError',-1,1],
    'no json':['JSONDecodeError','RuntimeError',-1,1],
    'too long':['RuntimeError','RuntimeError',-1,1],
    'the end':['ConnectionError','RuntimeError',-1,1],
    silence:['TimeoutError','RuntimeError',-1,1],
    clear:['PermissionError','TypeError',{n:'c'},false],
    broken:['ToolFailed','r-1',true,{n:'b'}],
    threads:[40,true],
    both:['ValueError','ValueError'],
  })
})

// #351. The hosts here are stand-ins that the test plays, not the gateway, so this says something about the client only.
test('the client refuses a value, a frame or a handshake that is not clear, and keeps no channel after it',()=>{
  const cases=`
import json, os, socket
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from jitaa_client import Agent


def host(*answers):
    "One client on a channel whose host opens the session and then gives these answers"
    ours, theirs = socket.socketpair()
    seen = []

    def play():
        lines = ours.makefile("rb")
        for answer in (lambda req: {"result": {"protocolVersion": "2025-11-25"}}, None, *answers):
            line = lines.readline()
            if not line:
                return
            req = json.loads(line)
            seen.append(req["method"])
            if answer is None:
                continue
            reply = answer(req)
            if reply is not None:
                ours.sendall(reply if isinstance(reply, bytes) else json.dumps({"jsonrpc": "2.0", "id": req["id"], **reply}).encode() + b"\\n")
        ours.shutdown(socket.SHUT_WR)

    Thread(target=play, daemon=True).start()
    return Agent(channel=theirs, timeout=1).__enter__(), seen, theirs


def fails(call, *args):
    try:
        call(*args)
    except Exception as error:
        return type(error).__name__
    return "answered"


def got(call, *args):
    try:
        return call(*args)
    except Exception as error:
        return type(error).__name__


good = lambda req: {"result": {"structuredContent": {"n": req["params"]["name"]}}}
bare = lambda req: json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": {"structuredContent": {"n": "x"}}}).encode()
out = {}
for name, number in {"nan": float("nan"), "infinity": float("inf")}.items():
    agent, seen, channel = host(good, good)
    out[name] = [fails(agent.call_tool, "a", {"n": number}), got(agent.call_tool, "b"), seen.count("tools/call")]
listener = socket.socket()
listener.bind(("127.0.0.1", 0))
listener.listen()
listener.settimeout(0.5)
web = Agent(f"http://127.0.0.1:{listener.getsockname()[1]}/ops/mcp", "k", timeout=1)
refused = fails(web._send, "initialize", {"n": float("nan")})
try:
    listener.accept()
    touched = True
except socket.timeout:
    touched = False
out["nan over http"] = [refused, touched]
agent, seen, channel = host(bare)
out["a cut frame"] = [fails(agent.call_tool, "a"), fails(agent.call_tool, "b"), channel.fileno(), seen.count("tools/call")]
for name, raw in {"list": b"[1]\\n", "null": b"null\\n", "number": b"7\\n"}.items():
    agent, seen, channel = host(lambda req, raw=raw: raw)
    out[name] = [fails(agent.call_tool, "a"), channel.fileno()]
out["a body"] = [fails(Agent._answer, {"id": "1"}, b"[1]", 100), Agent._answer({"id": "1"}, b'{"id": "1", "result": 1}', 100)]

ours, theirs = socket.socketpair()
def refuse():
    for line in ours.makefile("rb"):
        req = json.loads(line)
        if "id" in req:
            reply = {"error": {"code": -32602, "message": "no"}} if req["method"] == "initialize" else {"result": {}}
            ours.sendall(json.dumps({"jsonrpc": "2.0", "id": req["id"], **reply}).encode() + b"\\n")
Thread(target=refuse, daemon=True).start()
out["initialize refused"] = [fails(Agent(channel=theirs, timeout=1).__enter__), theirs.fileno()]

log = []
class Stand(BaseHTTPRequestHandler):
    def finish_with(self, status, body=b"", session=None):
        self.send_response(status)
        if session:
            self.send_header("Mcp-Session-Id", session)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        log.append(req["method"])
        if req["method"] == "initialize":
            body = json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": {"protocolVersion": "2025-11-25"}}).encode()
            self.finish_with(200, body, "s1")
        else:
            self.finish_with(500)

    def do_DELETE(self):
        log.append("DELETE")
        self.finish_with(204)

    def log_message(self, *_):
        pass
server = HTTPServer(("127.0.0.1", 0), Stand)
Thread(target=server.serve_forever, daemon=True).start()
web = Agent(f"http://127.0.0.1:{server.server_port}/ops/mcp", "k", timeout=2)
out["initialized refused"] = [fails(web.__enter__), log, web._session]
print(json.dumps(out))
`
  assert.deepEqual(JSON.parse(execFileSync(python,['-B','-c',cases],{env:{...process.env,PYTHONPATH:sdk},encoding:'utf8',timeout:30000})),{
    nan:['ValueError',{n:'b'},1],
    infinity:['ValueError',{n:'b'},1],
    'nan over http':['ValueError',false],
    'a cut frame':['RuntimeError','RuntimeError',-1,1],
    list:['RuntimeError',-1],
    null:['RuntimeError',-1],
    number:['RuntimeError',-1],
    'a body':['RuntimeError',{id:'1',result:1}],
    'initialize refused':['RuntimeError',-1],
    'initialized refused':['RuntimeError',['initialize','notifications/initialized','DELETE'],null],
  })
})

// #351. A handshake that is interrupted, and a close that fails after it: the caller still gets the first error, and no session is left.
test('an interrupt in the handshake reaches the caller, even when the close that follows fails',()=>{
  const cases=`
import json
from jitaa_client import Agent


class Stand(Agent):
    "Its HTTP layer is a stand-in: it opens a session, is interrupted on the notification and fails to close."
    calls = []

    def _post(self, req, limit):
        self.calls.append(req["method"])
        if req["method"] == "initialize":
            self._session = "s1"
        elif req["method"] == "notifications/initialized":
            raise KeyboardInterrupt
        else:
            raise RuntimeError("close failed")


agent = Stand("http://127.0.0.1:1/ops/mcp", "k")
try:
    agent.__enter__()
    caught = "entered"
except BaseException as error:
    caught = type(error).__name__
print(json.dumps([caught, Stand.calls, agent._session]))
`
  assert.deepEqual(JSON.parse(execFileSync(python,['-B','-c',cases],{env:{...process.env,PYTHONPATH:sdk},encoding:'utf8',timeout:30000})),
    ['KeyboardInterrupt',['initialize','notifications/initialized','close'],null])
})

// #214 stays true: the channel is only in the memory of the host that started the worker.
test('a host that is killed takes the channel along, and the next host knows no such worker',{timeout:60000},async t=>{
  const {calls,url,control}=await setup(t)
  let child,port=0
  const owner=async input=>(await fetch('http://127.0.0.1:'+port,{method:'POST',body:JSON.stringify(input)})).json()
  async function start(){
    child=spawn(process.execPath,['--input-type=module','-e',`
import {createServer} from 'node:http'
import {text} from 'node:stream/consumers'
import {feeds} from './server/feeds.mjs'
let hub
const server=createServer(async(req,res)=>{
  const input=JSON.parse(await text(req)),reply=(status,body)=>res.end(JSON.stringify({status,...body}))
  if(input) await hub.command('owner',input,reply)
  else reply(200,hub.snapshot('owner'))
}).listen(0,'127.0.0.1',()=>{hub=feeds(process.env.FEEDS);console.log(server.address().port)})
`],{cwd:app,stdio:['ignore','pipe','inherit'],env:{...process.env,FEEDS:path('host.sqlite')}})
    port=Number((await once(createInterface({input:child.stdout}),'line'))[0])
  }
  async function kill(){
    const over=once(child,'exit')
    child.kill('SIGKILL')
    await over
  }
  t.after(()=>child.exitCode??child.signalCode??kill())
  await start()
  const source=async id=>(await owner(null)).sources.find(s=>s.id===id)
  const {id:server}=await owner({action:'add',config:{name:'Verified',type:'mcp',url,verified:true}})
  await until('the listing',async()=>(await source(server)).state==='Synced')
  const next=control.next()
  const {id}=await owner({action:'add',config:{name:'A',type:'gateway',route:{local:true,discover:[server],modelId,task:control.port}}})
  const worker=await next
  assert.equal(await worker.ask('open',[]),true)
  const tool=(await worker.ask('list')).find(([title])=>title==='alpha')[1],read=worker.ask('call',tool)
  const {execution,request}=await until('a request',async()=>{
    const {gateway}=await source(id)
    return gateway.state==='Needs approval'&&gateway
  })
  const approve={action:'decision',decision:'approve',id,execution,request,scope:{server,tool:'alpha',fields:['status'],input:{},trusted:true}}
  assert.equal((await owner(approve)).status,200)
  assert.deepEqual(await read,{status:'alpha ready'})
  await kill()
  await start()
  assert.equal(await worker.ask('call',tool),'lost')
  assert.equal((await owner(approve)).status,409)
  const {gateway,state}=await source(id)
  assert.deepEqual([state,gateway.closed,gateway.supervised,gateway.execution],['Ended',true,undefined,undefined])
  assert.equal((await source(server)).verified,true) // The requirement of the owner is kept.
  assert.equal(calls.alpha,1)
})
