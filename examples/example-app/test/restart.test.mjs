// A host that is killed and started again on the same stored file (#214). The kept history gives no access back.
//
// The host is its own process on the unchanged runtime, as server.mjs runs it, without the pages. The owner uses the HTTP
// routes of the dashboard. One worker is a Python process on the real SDK, the other is a plain MCP client. The provider
// is a real MCP server on loopback that counts the calls it receives. It is a TEST INSTRUMENT with made-up data.
import {test} from 'node:test'
import assert from 'node:assert/strict'
import {createServer,request as send} from 'node:http'
import {connect as dial,createServer as listen} from 'node:net'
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
import {merge,record} from '../app/operations/network.mjs'

const app=fileURLToPath(new URL('..',import.meta.url))
const sdk=fileURLToPath(new URL('../../../sdk/python',import.meta.url))
const python=execFileSync('python3',['-c','import sys; print(sys.executable)'],{encoding:'utf8'}).trim()
const rust=process.env.EPHEMERAL_ENGINE==='rust'
const sentinel='private-'+randomUUID()

const host=`
import {createServer} from 'node:http'
import {playground} from './runtime/api.mjs'
let operations
const server=createServer((req,res)=>operations.handle(req,res).catch(()=>{
  if(!res.headersSent) res.writeHead(500)
  res.end()
}))
server.listen(Number(process.env.PORT),'127.0.0.1',()=>{
  const {port}=server.address()
  operations=playground('http://127.0.0.1:'+port,undefined,'/ops',process.env.FEEDS)
  console.log(port)
})
`

// The answer of each call, or the name of the error that the SDK raised.
const worker=`
import json, sys
from ephemeral_agents import Agent

def say(*row):
    print(json.dumps(row), flush=True)

try:
    agent = Agent().__enter__()
    say(None, True)
except Exception as error:
    sys.exit(say(type(error).__name__))
for line in sys.stdin:
    name, args = json.loads(line)
    try:
        say(None, agent.call_tool(name, args) if name else agent.list_tools())
    except Exception as error:
        say(type(error).__name__)
`

async function until(what,fn,ms=20000){
  for(const end=Date.now()+ms;Date.now()<end;await delay(10)){
    const value=await fn()
    if(value) return value
  }
  throw Error('Timed out: '+what)
}

// A worker says one of three things of a call: the value, 'refused' by the gateway, or 'lost' with the connection.
const clients={
  async 'Python SDK'(t,endpoint,credential){
    const child=spawn(python,['-B','-u','-c',worker],{stdio:['pipe','pipe','inherit'],
      env:{...process.env,PYTHONPATH:sdk,EA_MCP_GATEWAY:endpoint,EA_MCP_KEY:credential}})
    t.after(()=>child.exitCode??(child.kill(),once(child,'exit')))
    const lines=createInterface({input:child.stdout})[Symbol.asyncIterator]()
    async function answer(){
      const [error,value]=JSON.parse((await lines.next()).value)
      return error?error==='PermissionError'?'refused':'lost':value
    }
    const ask=(...row)=>{child.stdin.write(JSON.stringify(row)+'\n');return answer()}
    return await answer()===true?{list:()=>ask(null,{}),call:name=>ask(name,{})}:'refused'
  },
  async 'plain MCP client'(t,endpoint,credential){
    const client=new Client({name:'plain',version:'1'}),failed=error=>error.code===403?'refused':'lost'
    try{
      await client.connect(new StreamableHTTPClientTransport(new URL(endpoint),{requestInit:{
        headers:{authorization:'Bearer '+credential}}}))
    }catch(error){return failed(error)}
    t.after(()=>client.close())
    return {list:async()=>(await client.listTools()).tools,
      call:name=>client.callTool({name,arguments:{}}).then(reply=>reply.isError?'refused':reply.structuredContent,failed)}
  },
}

async function setup(t){
  const dir=mkdtempSync(join(tmpdir(),'restart-')),path=name=>join(dir,name)
  t.after(()=>rmSync(dir,{recursive:true}))
  // Each start of the private authority process leaves its process ID here, and it runs unchanged.
  writeFileSync(path('starts'),'')
  writeFileSync(path('python3'),`#!/bin/sh\ncase "$3" in *gateway_authority.py) echo $$ >>"${path('starts')}";; esac
exec "${python}" "$@"\n`,{mode:0o700})
  const authorities=()=>readFileSync(path('starts'),'utf8').split('\n').filter(Boolean).map(Number)

  const calls={alpha:0,beta:0}
  let held
  const provider=createServer(async(req,res)=>{
    const service=new Server({name:'Counting test server',version:'1'},{capabilities:{tools:{}}})
    service.setRequestHandler(ListToolsRequestSchema,()=>({tools:Object.keys(calls).map(name=>({name,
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
  await once(provider,'listening')
  t.after(()=>{held?.resolve();provider.closeAllConnections();provider.close()})

  let child,port=0,origin
  async function start(){
    child=spawn(process.execPath,['--input-type=module','-e',host],{cwd:app,stdio:['ignore','pipe','inherit'],
      env:{...process.env,PATH:dir+delimiter+process.env.PATH,HOME:dir,PORT:String(port),FEEDS:path('feeds.sqlite')}})
    port=Number((await once(createInterface({input:child.stdout}),'line'))[0])
    origin='http://127.0.0.1:'+port
  }
  async function kill(){
    const over=once(child,'exit')
    child.kill('SIGKILL')
    assert.deepEqual(await over,[null,'SIGKILL'])
  }
  t.after(()=>child.exitCode??child.signalCode??kill())
  await start()

  async function login(){
    let cookie='',heard=''
    const headers=()=>({cookie,origin,'content-type':'application/json'})
    const post=(route,body={})=>fetch(origin+'/ops/'+route,{method:'POST',headers:headers(),body:JSON.stringify(body)})
    const enter=async()=>{cookie=(await post('session')).headers.getSetCookie().map(c=>c.split(';')[0]).join('; ')}
    await enter()
    const command=async body=>{
      const res=await post('feeds',body)
      return {status:res.status,...await res.json()}
    }
    // What a page gets when it connects: the first message of a new stream.
    const stream=()=>fetch(origin+'/ops/feeds',{headers:{cookie}})
    async function connect(){
      const reader=(await stream()).body.pipeThrough(new TextDecoderStream()).getReader()
      let text=''
      while(!text.includes('\n\n')) text+=(await reader.read()).value
      await reader.cancel()
      heard+=text
      return JSON.parse(text.split('\n\n')[0].slice(6))
    }
    // The page, from nothing or from what it held before, and the file that the owner can download from it.
    const page=async(before={events:[],decisions:[]})=>({...merge(before,await connect()),state:'Connected'})
    const file=feeds=>record({feeds,rows:[...feeds.events,...feeds.decisions]})
    const source=async id=>(await connect()).sources.find(s=>s.id===id)
    async function server(name='Provider'){
      const {id}=await command({action:'add',config:{name,type:'mcp',url:'http://127.0.0.1:'+provider.address().port+'/mcp'}})
      await until('the listing',async()=>(await source(id)).state==='Synced')
      return id
    }
    async function agent(name,kind,server,discover=[server]){
      const {id,credential}=await command({action:'add',config:{name,type:'gateway',route:{local:false,discover}}})
      const endpoint=origin+'/ops/mcp',client=await clients[kind](t,endpoint,credential)
      const names=new Map((await client.list()).map(tool=>[tool.title,tool.name]))
      const view=async()=>(await source(id)).gateway,{execution}=await view()
      const decision=(decision,more)=>({action:'decision',decision,id,execution,...more})
      const approval=request=>decision('approve',{request:request.call,
        scope:{server,tool:request.tool,fields:['status'],input:{},trusted:true}})
      return {id,kind,endpoint,credential,execution,names,view,decision,approval,call:tool=>client.call(names.get(tool)??tool),
        async pending(tool){
          const {request}=await until('a request for '+tool,async()=>{
            const now=await view()
            return now.state==='Needs approval'&&now.requestedTool===tool&&now
          })
          return {call:request,tool}
        },
        async approve(tool){
          const read=this.call(tool),request=await this.pending(tool)
          const {status,assignment}=await command(approval(request))
          assert.equal(status,200)
          assert.deepEqual(await read,{status:tool+' ready'})
          return {...request,assignment}
        }}
    }
    // The command goes through a relay that drops every answer, so the owner never learns what became of it.
    async function unheard(body){
      const relay=listen(socket=>{
        const up=dial(port,'127.0.0.1')
        for(const end of [socket,up]) end.on('error',()=>{})
        socket.pipe(up)
        up.resume()
      }).listen(0,'127.0.0.1')
      await once(relay,'listening')
      let answer='none'
      const text=JSON.stringify(body)
      const req=send({port:relay.address().port,host:'127.0.0.1',path:'/ops/feeds',method:'POST',agent:false,
        headers:{...headers(),host:new URL(origin).host,'content-length':Buffer.byteLength(text)}},res=>{answer=res.statusCode})
      req.on('error',()=>{})
      req.end(text)
      return {answer:()=>answer,close(){req.destroy();relay.close()}}
    }
    return {command,stream,enter,connect,page,file,source,server,agent,unheard,heard:()=>heard}
  }
  return {calls,login,authorities,path,start,kill,
    hold(){held=Promise.withResolvers();return ()=>{const {resolve}=held;held=undefined;resolve()}},
    // The host dies with everything that it held, and another one starts on the same file and port.
    async replace(during){
      const before=authorities()
      await kill()
      await during?.()
      for(const pid of before) await until('the end of its authority',()=>{
        try{process.kill(pid,0)}catch{return true}
      })
      await start()
    }}
}

const own=(feeds,agent)=>feeds.events.filter(row=>row.source===agent.id)
const steps=(feeds,agent,call)=>own(feeds,agent).filter(row=>row.call===call).map(row=>row.operation).reverse()

for(const [first,second] of [['Python SDK','plain MCP client'],['plain MCP client','Python SDK']]){
  const run=(name,fn)=>test(name+' · '+first+' and '+second,{timeout:60000},fn)

  // What the new host may not do with anything that the old one gave out. `asked` are the requests that existed.
  async function nothing(t,{login,calls,authorities},owner,agents,asked,before){
    const counts={...calls},started=authorities().length
    // The old page session is gone. The browser's workspace key brings back the history and no command of the old page.
    assert.equal((await owner.stream()).status,403)
    assert.equal((await owner.command(agents[0].decision('revoke'))).status,403)
    await owner.enter()
    for(const agent of agents){
      for(const tool of ['alpha','beta']) assert.equal(await agent.call(tool),'refused')
      assert.equal(await clients[agent.kind](t,agent.endpoint,agent.credential),'refused')
      for(const request of asked.filter(row=>row.agent===agent)){
        assert.equal((await owner.command(agent.approval(request))).status,409)
        for(const command of ['deny','revoke']) assert.equal((await owner.command(agent.decision(command,{request:request.call}))).status,409)
        if(request.assignment) for(const command of [{decision:'end'},{decision:'delegate',recipients:[agent.execution],grants:1,reads:1,seconds:60}]){
          assert.equal((await owner.command({...agent.decision(),assignment:request.assignment,...command})).status,409)
        }
      }
      assert.equal((await owner.command({action:'reveal',id:agent.id,execution:agent.execution})).status,409)
      assert.equal((await owner.command({action:'retry',id:agent.id})).status,400)
    }
    // The page shows no access, keeps each row of the gateway as it was and says that the engine's records are gone.
    const page=await owner.page(before),file=owner.file(page)
    for(const agent of agents){
      const {state,gateway,decisions}=page.sources.find(s=>s.id===agent.id)
      assert.deepEqual([state,gateway.closed,gateway.execution,gateway.grants,gateway.allowances,decisions],
        ['Ended',true,undefined,undefined,undefined,undefined])
      assert.deepEqual(own(page,agent),own(before,agent))
      assert.deepEqual(file.sources.find(s=>s.id===agent.id).dropped,{events:0,decisions:'unknown'})
    }
    assert.deepEqual([page.decisions,file.assignments],[[],[]])
    const other=await login()
    // What the host sent, because the page itself drops a row of a source that it does not know.
    assert.deepEqual(await other.connect(),{sources:[],events:[],decisions:[]})
    for(const {id} of agents) assert.equal((await other.command({action:'remove',id})).status,404)
    assert.deepEqual([calls,authorities().length],[counts,started])
    return file
  }
  // Only an execution that the owner registers and approves again can read, and the old names stay without effect.
  async function again({calls},owner,server,old,request){
    const counts={...calls},fresh=await owner.agent('Again',first,server)
    const read=fresh.call(request.tool),next=await fresh.pending(request.tool)
    assert.deepEqual(calls,counts)
    assert.equal((await owner.command(old.approval(request))).status,409)
    assert.equal((await owner.command(fresh.approval(request))).status,409)
    if(request.assignment) assert.equal((await owner.command(fresh.decision('end',{assignment:request.assignment}))).status,409)
    assert.deepEqual(calls,counts)
    const {status,assignment}=await owner.command(fresh.approval(next))
    assert.equal(status,200)
    assert.notEqual(assignment,request.assignment)
    assert.deepEqual(await read,{status:request.tool+' ready'})
    assert.equal(await old.call(request.tool),'refused')
    assert.deepEqual(calls,{...counts,[request.tool]:counts[request.tool]+1})
    const view=await fresh.view()
    assert.deepEqual(view.grants.map(g=>g.assignment),[assignment])
    assert.equal(!!view.engineTask,rust) // The selected engine decided.
  }

  run('a host that is killed before an invocation gives no approval, key or session back',async t=>{
    const lab=await setup(t),{calls}=lab,owner=await lab.login(),server=await owner.server()
    const a=await owner.agent('A',first,server),b=await owner.agent('B',second,server)
    // A holds an approval with 19 reads left, and B waits for one.
    const approved={agent:a,...await a.approve('alpha')}
    const waits=b.call('beta'),asked={agent:b,...await b.pending('beta')}
    const before=await owner.page()
    assert.deepEqual([a,b].map(({id})=>before.sources.find(s=>s.id===id).gateway.grants.length),[1,0])
    assert.deepEqual(calls,{alpha:1,beta:0})
    await lab.replace()
    assert.equal(await waits,'lost')
    const file=await nothing(t,lab,owner,[a,b],[approved,asked],before)
    assert.deepEqual(file.calls.filter(c=>c.source===b.id).map(c=>[c.outcome,c.phases.map(p=>p.operation)]),
      [['unknown',['Requested','Waiting for approval']]])
    await again(lab,owner,server,b,asked)
  })

  run('a host that is killed while the provider holds a reply releases nothing and repeats nothing',async t=>{
    const lab=await setup(t),{calls,hold,path}=lab,owner=await lab.login(),server=await owner.server()
    const a=await owner.agent('A',first,server),b=await owner.agent('B',second,server)
    const approved=[{agent:a,...await a.approve('alpha')},{agent:b,...await b.approve('beta')}]
    const answer=hold(),held=[a.call('alpha'),b.call('beta')]
    await until('both reads at the provider',()=>calls.alpha===2&&calls.beta===2)
    const before=await owner.page()
    await lab.replace()
    // The provider answers when the new host is there.
    answer()
    assert.deepEqual(await Promise.all(held),['lost','lost'])
    const file=await nothing(t,lab,owner,[a,b],approved,before)
    // The provider was asked, and nobody recorded what became of it. The record says so and does not guess.
    for(const {id} of [a,b]){
      const [last]=file.calls.filter(c=>c.source===id).reverse()
      assert.deepEqual([last.outcome,last.receipt,last.phases.map(p=>p.operation)],['unknown',undefined,['Requested','Invoked']])
    }
    await again(lab,owner,server,a,approved[0])
    assert.deepEqual(calls,{alpha:3,beta:2})
    for(const text of [owner.heard(),readFileSync(path('feeds.sqlite'),'latin1')]) assert.ok(!text.includes(sentinel))
  })

  run('a decision whose answer the owner never got is not made again by the new host',async t=>{
    const lab=await setup(t),{calls,authorities}=lab,owner=await lab.login(),server=await owner.server()
    const a=await owner.agent('A',first,server),b=await owner.agent('B',second,server)
    // The host approved the first one and read. The answer to the owner is lost.
    const read=a.call('alpha'),decided={agent:a,...await a.pending('alpha')}
    const one=await owner.unheard(a.approval(decided))
    assert.deepEqual(await read,{status:'alpha ready'})
    // The engine gets the second one, and the host is gone before the engine answers.
    const waits=b.call('beta'),open={agent:b,...await b.pending('beta')}
    const [authority]=authorities()
    process.kill(authority,'SIGSTOP')
    const two=await owner.unheard(b.approval(open))
    await until('the decision to be on its way',async()=>(await b.view()).state==='Approving')
    const before=await owner.page()
    assert.deepEqual(before.sources.find(s=>s.id===a.id).gateway.grants.length,1)
    await lab.replace(()=>process.kill(authority,'SIGCONT'))
    assert.equal(await waits,'lost')
    assert.deepEqual([one.answer(),two.answer()],['none','none'])
    for(const {close} of [one,two]) close()
    const file=await nothing(t,lab,owner,[a,b],[decided,open],before)
    assert.deepEqual(calls,{alpha:1,beta:0})
    // The first decision is in the kept history. The second one stays open there, as nobody saw how it went.
    assert.deepEqual(file.calls.filter(c=>[a.id,b.id].includes(c.source)).map(c=>[c.source,c.outcome,c.phases.map(p=>p.operation)]),
      [[a.id,'Released',['Requested','Waiting for approval','Approving','Approved','Invoked','Provider answered','Released']],
        [b.id,'unknown',['Requested','Waiting for approval','Approving']]])
    await again(lab,owner,server,b,open)
  })
}

test('a page that connects again shows what the host confirms now, and after a new host the gaps and a paused command',{timeout:60000},async t=>{
  const lab=await setup(t),{calls,path}=lab
  writeFileSync(path('.claude.json'),JSON.stringify({mcpServers:{Local:{command:process.execPath,
    args:[join(app,'test/machine-fixture.mjs')],cwd:app,env:{TEST_LOG:path('command')}}}}))
  const owner=await lab.login(),server=await owner.server()
  const {servers:[{id,version}]}=await owner.command({action:'machine'})
  const local=await owner.command({action:'connect',config:{name:'Local',id,version,confirmed:true}})
  assert.equal(local.status,201)
  await until('the listing of the command',async()=>(await owner.source(local.id)).state==='Synced')
  const a=await owner.agent('A','plain MCP client',server,[server,local.id])
  assert.ok(a.names.has('read_status'))
  const alpha=await a.approve('alpha'),beta=await a.approve('beta')
  const live=file=>Object.fromEntries(file.assignments.map(row=>[row.assignment,[row.confirmed.phase,row.live]]))
  const seen=await owner.page()
  assert.deepEqual(live(owner.file(seen)),{[alpha.assignment]:['approve','Allowed'],[beta.assignment]:['approve','Allowed']})

  // One read ends while this page has no stream. It connects again and keeps nothing of what it held before.
  assert.equal((await owner.command(a.decision('end',{assignment:alpha.assignment}))).outcome,'cancelled')
  const now=await owner.page(seen)
  assert.deepEqual(now.sources.find(s=>s.id===a.id).gateway.grants.map(g=>g.assignment),[beta.assignment])
  assert.deepEqual(live(owner.file(now)),{[alpha.assignment]:['cancelled','Not allowed'],[beta.assignment]:['approve','Allowed']})

  // Enough refused calls to push out both reads, which leaves only a count of them.
  for(let n=0;n<160;n++) assert.equal(await a.call('unlisted'),'refused')
  const before=await owner.page(now),lost=feeds=>Object.fromEntries(feeds.sources.map(s=>[s.name,s.dropped]))
  assert.equal(before.events.length,300)
  assert.ok(lost(before).A>0)
  assert.ok(!before.events.some(row=>row.assignment))
  await lab.replace()
  await owner.enter()
  await until('the new listing',async()=>(await owner.source(server)).state==='Synced')
  const after=await owner.page(before),file=owner.file(after)
  // Each row that the new listing pushed out is counted too, so rows and gaps still add up.
  const fresh=after.events.filter(row=>!before.events.some(old=>isDeepStrictEqual(old,row)))
  assert.ok(fresh.length&&fresh.every(row=>row.source===server))
  assert.deepEqual(after.events.slice(fresh.length),before.events.slice(0,300-fresh.length))
  const sum=feeds=>Object.values(lost(feeds)).reduce((n,dropped)=>n+dropped,0)
  assert.equal(sum(after),sum(before)+fresh.length)
  assert.ok(lost(after).A>=lost(before).A)
  assert.deepEqual([file.sources.find(s=>s.id===a.id).dropped,file.assignments],[{events:lost(after).A,decisions:'unknown'},[]])

  // The command did not start with the new host, and a new agent is not offered its tool until the owner reviews it again.
  assert.equal((await owner.source(local.id)).state,'Paused')
  assert.equal((await owner.command({action:'retry',id:local.id})).status,400)
  assert.equal((await owner.command({action:'connect',config:{name:'Local',id,version,confirmed:true}})).status,422)
  const b=await owner.agent('B','plain MCP client',server)
  assert.ok(b.names.has('alpha')&&!b.names.has('read_status'))
  assert.equal(readFileSync(path('command'),'utf8'),'started\n')
  assert.deepEqual(calls,{alpha:1,beta:1})
})
