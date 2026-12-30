// The reference investigation (#202): two workers, two protected tools and one owner, on the real gateway.
// It runs twice. The first run ends the whole execution of one worker, as the control for later issues. The second
// ends one assignment of that worker instead (#208).
//
// This file runs in five processes. The test is the owner and uses only the HTTP routes of the dashboard. The
// gateway is the application's own request handler. The workers are two Python processes on the real SDK. The
// provider is a real MCP server on loopback that counts what reaches it. It is a TEST INSTRUMENT with made-up data,
// not an integration with any provider.
import {test} from 'node:test'
import assert from 'node:assert/strict'
import {createServer} from 'node:http'
import {execFileSync,spawn} from 'node:child_process'
import {randomBytes} from 'node:crypto'
import {once} from 'node:events'
import {mkdtempSync,readFileSync,rmSync,writeFileSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {delimiter,join} from 'node:path'
import {createInterface} from 'node:readline'
import {setTimeout as delay} from 'node:timers/promises'
import {fileURLToPath} from 'node:url'
import {Server} from '@modelcontextprotocol/sdk/server/index.js'
import {StreamableHTTPServerTransport} from '@modelcontextprotocol/sdk/server/streamableHttp.js'
import {CallToolRequestSchema,ListToolsRequestSchema} from '@modelcontextprotocol/sdk/types.js'
import {Client} from '@modelcontextprotocol/sdk/client/index.js'
import {StreamableHTTPClientTransport} from '@modelcontextprotocol/sdk/client/streamableHttp.js'
import {register} from 'node:module'

const file=fileURLToPath(import.meta.url)
const sdk=fileURLToPath(new URL('../../sdk/python',import.meta.url))
const engine=process.env.EPHEMERAL_ENGINE??'python'
const [,,role,setting,stale]=process.argv

async function listen(){
  const server=createServer()
  server.listen(0,'127.0.0.1')
  await once(server,'listening')
  return {server,origin:'http://127.0.0.1:'+server.address().port}
}

async function provider(sentinel){
  const {server,origin}=await listen()
  const calls={alpha:0,beta:0}
  let listings=0
  server.on('request',async(req,res)=>{
    if(req.url==='/counts') return res.end(JSON.stringify({calls,listings}))
    const service=new Server({name:'Counting test server',version:'1'},{capabilities:{tools:{}}})
    service.setRequestHandler(ListToolsRequestSchema,()=>{
      listings++
      return {tools:Object.keys(calls).map(name=>({name,annotations:{readOnlyHint:true},
        inputSchema:{type:'object',properties:{}}}))}
    })
    service.setRequestHandler(CallToolRequestSchema,({params:{name}})=>{
      calls[name]++
      return {structuredContent:{status:name+' ready',private:sentinel},content:[{type:'text',text:sentinel}]}
    })
    const transport=new StreamableHTTPServerTransport({sessionIdGenerator:undefined,enableJsonResponse:true})
    res.on('close',()=>service.close())
    await service.connect(transport)
    await transport.handleRequest(req,res)
  })
  console.log(JSON.stringify(origin))
}

// As server.mjs serves /ops, without the pages. Events go to a file, as they do on port 3100.
async function gateway(events,stale){
  const {server,origin}=await listen()
  // TEST-ONLY stale strategy, the other half: the gateway keeps its own view of an approval as it was when given, so
  // ending an assignment no longer stops the next call before it asks the engine. This hook changes the source that the
  // test loads, not the file. It fails loudly when that source changes, so a stale gateway cannot quietly turn real.
  if(stale) register('data:text/javascript,'+encodeURIComponent(`
    export async function load(url,context,next){
      const result=await next(url,context)
      if(!url.endsWith('/server/gateway.mjs')) return result
      const halt='function halt(p){\\n  p.active=false\\n  p.ending=true\\n'
      const source=String(result.source)
      if(!source.includes(halt)) throw Error('The gateway no longer has the function that the stale strategy replaces')
      return {...result,source:source.replace(halt,'function halt(p){\\n')}
    }`))
  const {playground}=await import('../server/api.mjs')
  const {handle}=playground(origin,undefined,'/ops',events)
  server.on('request',(req,res)=>handle(req,res).catch(()=>{
    if(!res.headersSent) res.writeHead(500)
    res.end()
  }))
  console.log(JSON.stringify(origin))
}

const worker=`
import json, os, sys
from jitaa_client import Agent

class Recorded(Agent):
    reply = None

    def _send(self, *request):
        self.reply = super()._send(*request)
        return self.reply

with Recorded() as agent:
    names = {t["title"]: t["name"] for t in agent.list_tools() if t["name"].startswith("mcp_")}
    print(json.dumps({"pid": os.getpid(), "session": agent._session, "routes": sorted(names)}), flush=True)
    for line in sys.stdin:
        agent.reply = fields = None
        try:
            fields = agent.call_tool(names[line.strip()])
        except PermissionError:
            pass
        print(json.dumps({"session": agent._session, "fields": fields, "reply": agent.reply}), flush=True)
`

// The gateway has no command that names its engine. So its python3 runs the unchanged gateway_authority.py under a
// profiler, which copies each audit record as the deciding engine writes it. The compiled host alone calls _write in
// _rust_authority.py, and the Python engine alone calls _logged in authorization.py.
const watcher=`
import json, os, runpy, sys
script, log, *stale = sys.argv[1:]
if stale:
    # TEST-ONLY stale strategy: a decision is taken once, at the first use of an approval, and every later use gets that
    # answer again. Nothing that ends the assignment afterwards reaches the engine's next decision.
    from jitaa import authorization
    classes = [authorization.Authority]
    if os.environ.get("EPHEMERAL_ENGINE") == "rust":
        from jitaa import _rust_authority
        classes.append(_rust_authority.RustAuthority)

    def frozen(authorize):
        taken = {}

        def decide(self, worker, handle, action, resource, request_id, phase, adapter=None):
            key = worker, handle, action, resource, adapter
            if key not in taken:
                taken[key] = authorize(self, worker, handle, action, resource, request_id, phase, adapter)
            return taken[key]
        return decide

    for cls in classes:
        cls.authorize = frozen(cls.authorize)
log = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)

def watch(frame, event, _):
    code = frame.f_code
    engine = {("_rust_authority.py", "_write"): "rust", ("authorization.py", "_logged"): "python"}.get(
        (os.path.basename(code.co_filename), code.co_name))
    if event == "call" and engine:
        row = frame.f_locals["event"]
        os.write(log, (json.dumps([engine, row["principal"], row["phase"], row["reason"]]) + "\\n").encode())

sys.argv[:] = [script]
sys.path[0] = os.path.dirname(script)
sys.setprofile(watch)
runpy.run_path(script, run_name="__main__")
`

async function until(what,fn){
  for(const end=Date.now()+20000;Date.now()<end;await delay(10)){
    const value=await fn()
    if(value) return value
  }
  throw Error('Timed out: '+what)
}

async function investigation(t,stale){
  const sentinel='private-'+randomBytes(16).toString('hex')
  const dir=mkdtempSync(join(tmpdir(),'reference-'))
  const path=name=>join(dir,name)
  const children=[]
  t.after(async()=>{
    await Promise.all(children.map(c=>c.exitCode??c.signalCode??(c.kill(),once(c,'exit'))))
    rmSync(dir,{recursive:true})
  })
  // Everything that a worker, the owner or a log can show. The provider is the only process left out.
  const seen={workers:'',owner:'',logs:''}
  function start(kind,command,args,env={}){
    const child=spawn(command,args,{env:{...process.env,...env},stdio:['pipe','pipe',kind?'pipe':'inherit']})
    children.push(child)
    child.on('error',()=>{})
    child.stdin.on('error',()=>{})
    if(kind) for(const pipe of [child.stdout,child.stderr]) pipe.on('data',text=>{seen[kind]+=text})
    const lines=createInterface({input:child.stdout})[Symbol.asyncIterator]()
    return {child,async next(){
      const {value,done}=await lines.next()
      if(done) throw Error('A process stopped early: '+(kind??'provider'))
      return JSON.parse(value)
    }}
  }

  const python=execFileSync('python3',['-c','import sys; print(sys.executable)'],{encoding:'utf8'}).trim()
  writeFileSync(path('watcher.py'),watcher)
  // The gateway starts "python3 -B -u gateway_authority.py" and discards its stderr. Keep that too.
  writeFileSync(path('python3'),`#!/bin/sh\nexec "${python}" -B -u "${path('watcher.py')}" "$3" "${path('records')}" ${stale?'stale':''} 2>>"${path('stderr')}"\n`,{mode:0o700})
  for(const name of ['records','stderr']) writeFileSync(path(name),'')
  const upstream=await start(null,process.execPath,[file,'provider',sentinel]).next()
  const origin=await start('logs',process.execPath,[file,'gateway',path('events'),...stale?['stale']:[]],
    {PATH:dir+delimiter+process.env.PATH}).next()

  const counts=async()=>(await fetch(upstream+'/counts')).json()
  const records=()=>readFileSync(path('records'),'utf8').split('\n').filter(Boolean).map(line=>JSON.parse(line))
  function unleaked(){
    const places={...seen,events:readFileSync(path('events'),'latin1'),stderr:readFileSync(path('stderr'),'latin1'),
      records:JSON.stringify(records())}
    for(const [place,text] of Object.entries(places)) assert.ok(!text.includes(sentinel),'The private sentinel reached: '+place)
  }

  // The owner is a browser session: a cookie, commands over POST and one event stream.
  let cookie=''
  const post=(route,body={})=>fetch(origin+'/ops/'+route,{method:'POST',
    headers:{cookie,origin,'content-type':'application/json'},body:JSON.stringify(body)})
  cookie=(await post('session')).headers.getSetCookie().map(c=>c.split(';')[0]).join('; ')
  async function command(body,status){
    const res=await post('feeds',body),text=await res.text()
    seen.owner+=text
    assert.equal(res.status,status)
    return JSON.parse(text)
  }
  let sources=[]
  const events=[]
  const stream=await fetch(origin+'/ops/feeds',{headers:{cookie}})
  assert.equal(stream.status,200)
  ;(async()=>{
    let rest=''
    for await(const chunk of stream.body.pipeThrough(new TextDecoderStream())){
      seen.owner+=chunk
      const parts=(rest+chunk).split('\n\n')
      rest=parts.pop()
      for(const part of parts) if(part.startsWith('data: ')){
        const data=JSON.parse(part.slice(6))
        sources=data.sources
        events.push(...(data.events??data.delta))
      }
    }
  })().catch(()=>{}) // The stream ends with the gateway. Any wait on it then runs out.

  const {id:server}=await command({action:'add',config:{name:'Counting test server',type:'mcp',url:upstream+'/mcp'}},201)
  await until('the directory listing',()=>sources.find(s=>s.id===server)?.state==='Synced')

  async function execution(alias){
    const {id,credential}=await command({action:'add',config:{name:alias,type:'gateway',route:{local:false,discover:[server]}}},201)
    const {child,next}=start('workers','python3',['-B','-u','-c',worker],
      {PYTHONPATH:sdk,EA_MCP_GATEWAY:origin+'/ops/mcp',EA_MCP_KEY:credential})
    const hello=await next()
    const view=()=>sources.find(s=>s.id===id).gateway
    const outcomes=()=>events.filter(e=>e.source===id&&['Released','Blocked','Withheld','Failed'].includes(e.operation))
    let asked=0
    return {alias,hello,child,view,
      // The worker asks. Return once the owner has a request to decide or the worker already has its reply.
      async ask(route){
        const call={asked:++asked}
        child.stdin.write(route+'\n')
        call.receipt=next().then(({session,...receipt})=>{
          assert.equal(session,hello.session,alias+' has another session')
          return receipt
        })
        call.receipt.then(()=>{call.settled=true},()=>{call.settled=true})
        await until(alias+' asks for '+route,()=>call.settled||view().request)
        return call
      },
      outcome:call=>until('the outcome of a call',()=>outcomes()[call.asked-1]?.operation),
      approve(route){
        assert.equal(view().requestedTool,route)
        return command({action:'decision',decision:'approve',id,execution:view().execution,request:view().request,
          scope:{server,tool:route,fields:['status'],input:{},trusted:true}},200)
      },
      end:(decision,assignment)=>command({action:'decision',decision,id,execution:view().execution,assignment},200)}
  }
  return {sentinel,upstream,counts,records,unleaked,execution}
}

function print(rows){
  const table=[['Execution','Route','Decision','Provider calls','Worker receipt'],...rows]
  const width=table[0].map((_,i)=>Math.max(...table.map(row=>row[i].length)))
  console.log(table.map(row=>row.map((cell,i)=>cell.padEnd(width[i])).join(' | ').trimEnd()).join('\n'))
}

if(role==='provider'||role==='gateway'){
  process.stdin.resume().on('end',()=>process.exit()) // Never outlive the test.
  await (role==='provider'?provider:gateway)(setting,stale)
}else{
for(const ends of ['execution','assignment']) test('two workers hold separate approvals, and ending one '+ends+' leaves the others their reads',{timeout:90000},t=>compare(t,ends))

// A strategy that keeps the permission as it was at the approval must fail the very same comparison, and only at the
// count of provider calls. Any other error is a broken test and does not count.
test('a stale decision strategy fails the same comparison at the provider',{timeout:90000},async t=>{
  await assert.rejects(compare(t,'assignment',true),error=>{
    assert.equal(error.name,'AssertionError')
    assert.ok(error.message.startsWith('A alpha · assignment ended: provider calls\n'),error.message)
    assert.deepEqual([error.actual,error.expected],[{alpha:1,beta:0},{alpha:0,beta:0}])
    return true
  })
})
}

async function compare(t,ends,stale){
  const {sentinel,upstream,counts,records,unleaked,execution}=await investigation(t,stale)
  const rows=[]
  // One step of a run: count at the provider before and after, and compare before anything else.
  async function step(who,route,decision,expected,act){
    const before=(await counts()).calls
    const call=await act()
    const receipt=decision==='not decided'&&!call.settled?null:await call.receipt
    const {calls}=await counts()
    const change=Object.fromEntries(Object.keys(calls).map(name=>[name,calls[name]-before[name]]))
    assert.deepEqual(change,{alpha:0,beta:0,...expected},`${who.alias} ${route} · ${decision}: provider calls`)
    unleaked()
    const outcome=receipt?await who.outcome(call):who.view().state
    rows.push([who.alias,route,decision+' · '+outcome,'+'+change[route],
      receipt?receipt.fields?JSON.stringify(receipt.fields):'refused':'none yet'])
    return {call,receipt,outcome}
  }
  const asks=async(who,route)=>{
    const {call,outcome}=await step(who,route,'not decided',{},async()=>{
      const call=await who.ask(route)
      // Time for a gateway that does not wait for the owner to show itself as a provider call.
      await Promise.race([call.receipt,delay(500)])
      return call
    })
    assert.equal(outcome,'Needs approval')
    return call
  }
  const released=({receipt,outcome},route)=>{
    const fields={status:route+' ready'}
    assert.deepEqual(receipt,{fields,reply:{structuredContent:fields,content:[{type:'text',text:JSON.stringify(fields)}]}})
    assert.equal(outcome,'Released')
  }
  const approved=async(who,route,call)=>{
    let assignment
    released(await step(who,route,'approved',{[route]:1},async()=>{
      ({assignment}=await who.approve(route))
      return call
    }),route)
    return assignment
  }

  const [a,b]=await Promise.all(['A','B'].map(execution))
  assert.notEqual(a.hello.pid,b.hello.pid)
  assert.notEqual(a.hello.session,b.hello.session)
  for(const {hello} of [a,b]) assert.deepEqual(hello.routes,['alpha','beta'])
  // The directory listing is the only thing that reached the provider.
  assert.deepEqual(await counts(),{calls:{alpha:0,beta:0},listings:1})

  // Both wait for alpha at once. The approval of A gives B nothing.
  const [first,second]=[await asks(a,'alpha'),await asks(b,'alpha')]
  const alpha=await approved(a,'alpha',first)
  assert.equal(b.view().state,'Needs approval')
  await approved(b,'alpha',second)
  await approved(a,'beta',await asks(a,'beta'))
  assert.deepEqual((await counts()).calls,{alpha:2,beta:1})
  const held=a.view().grants.map(g=>g.tool)
  assert.deepEqual(held,['alpha','beta'])

  const whole=ends==='execution'
  if(whole){
    await a.end('revoke')
    // Before A asks again: a request that nobody approves would end the execution too, and hide a read left alive.
    await until('the end of A',()=>a.view().state==='Revoked')
  }else{
    const once=await a.end('end',alpha)
    assert.deepEqual(once,{assignment:alpha,outcome:'cancelled'})
    assert.deepEqual(await a.end('end',alpha),once)
  }
  for(const route of whole?held:['alpha']){
    const {receipt,outcome}=await step(a,route,ends+' ended',{},()=>a.ask(route))
    assert.equal(receipt.fields,null)
    assert.equal(receipt.reply.isError,true)
    assert.equal(outcome,'Blocked')
  }
  if(!whole) released(await step(a,'beta','approved before',{beta:1},()=>a.ask('beta')),'beta')
  released(await step(b,'alpha','approved before',{alpha:1},()=>b.ask('alpha')),'alpha')

  // Every decision came from the selected engine: each read is allowed at invocation and at release.
  const log=records()
  assert.deepEqual([...new Set(log.map(([by])=>by))],[engine])
  const allowed=who=>log.filter(([,principal,phase,reason])=>
    principal===who.view().execution&&['invoke','release'].includes(phase)&&reason==='approved').length
  assert.deepEqual([allowed(a),allowed(b)],whole?[4,4]:[6,4])
  assert.equal(log.filter(([,,phase])=>phase==='cancelled').length,whole?held.length:1)

  for(const {child} of [a,b]){
    child.stdin.end()
    if(child.exitCode===null) await once(child,'exit')
    assert.equal(child.exitCode,0)
  }
  unleaked()

  // The instrument itself: one read past the gateway carries the sentinel and moves the count of calls alone.
  const before=await counts()
  const direct=new Client({name:'direct',version:'1'})
  await direct.connect(new StreamableHTTPClientTransport(new URL(upstream+'/mcp')))
  assert.equal((await direct.callTool({name:'beta',arguments:{}})).structuredContent.private,sentinel)
  await direct.close()
  assert.deepEqual(await counts(),{calls:{...before.calls,beta:before.calls.beta+1},listings:before.listings})

  print(rows)
  console.log(`Directory listings at the provider, counted apart: ${before.listings}. Engine that wrote all ${log.length} audit records: ${engine}.`)
  console.log(whole?`Ending the execution of A ended all ${held.length} of its assignments (${held.join(', ')}).`:
    'Ending the alpha assignment of A left its beta assignment and its session, and the session of B.')
}
