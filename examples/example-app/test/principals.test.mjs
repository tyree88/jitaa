// Owner principal verification (#203 / OPS02): owners sign in with keys stored as hashes,
// act only on permitted workspaces, cannot be impersonated by workers or exporters, fail closed
// on missing verifiers or expired sessions without claiming revocation, and support authorized
// replacement owners without honoring late clicks from a prior session.
//
// Uses the real HTTP request handler (api.mjs), real feeds/gateway/authority, real Python SDK
// worker processes, a real counting MCP provider on loopback, and a real local stdio command.
import {test} from 'node:test'
import assert from 'node:assert/strict'
import {createServer,request} from 'node:http'
import {spawn} from 'node:child_process'
import {randomBytes,randomUUID} from 'node:crypto'
import {once} from 'node:events'
import {existsSync,mkdtempSync,readFileSync,rmSync,writeFileSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {createInterface} from 'node:readline'
import {setTimeout as delay} from 'node:timers/promises'
import {fileURLToPath} from 'node:url'
import {Server} from '@modelcontextprotocol/sdk/server/index.js'
import {StreamableHTTPServerTransport} from '@modelcontextprotocol/sdk/server/streamableHttp.js'
import {CallToolRequestSchema,ListToolsRequestSchema} from '@modelcontextprotocol/sdk/types.js'
import {playground} from '../runtime/api.mjs'
import {hashOwnerKey,keyVerifier,loadPrincipals} from '../runtime/principals.mjs'

const sdk=fileURLToPath(new URL('../../../sdk/python',import.meta.url))

const workerScript=`
import json, sys
from ephemeral_agents import Agent

with Agent() as agent:
    tools = {t["title"]: t["name"] for t in agent.list_tools() if t["name"].startswith("mcp_")}
    print(json.dumps({"tools": tools}), flush=True)
    for line in sys.stdin:
        op, name = json.loads(line)
        try:
            target = tools[name] if op == "tool" else name
            print(json.dumps({"ok": True, "result": agent.call_tool(target)}), flush=True)
        except Exception as err:
            print(json.dumps({"ok": False, "error": type(err).__name__}), flush=True)
`

async function until(what,fn,ms=15000){
  for(const end=Date.now()+ms;Date.now()<end;await delay(10)){
    const v=await fn()
    if(v) return v
  }
  throw Error('Timed out: '+what)
}

async function countingProvider(t,names,sentinel){
  const calls=Object.fromEntries(names.map(n=>[n,0]))
  const server=createServer(async(req,res)=>{
    const service=new Server({name:'Counting provider',version:'1'},{capabilities:{tools:{}}})
    service.setRequestHandler(ListToolsRequestSchema,()=>({tools:names.map(name=>({
      name,annotations:{readOnlyHint:true},inputSchema:{type:'object',properties:{tag:{type:'string'}}},
    }))}))
    service.setRequestHandler(CallToolRequestSchema,({params:{name}})=>{
      calls[name]++
      return {structuredContent:{status:name+' ok',secret:sentinel},content:[{type:'text',text:sentinel}]}
    })
    const transport=new StreamableHTTPServerTransport({sessionIdGenerator:undefined,enableJsonResponse:true})
    res.on('close',()=>service.close())
    await service.connect(transport)
    await transport.handleRequest(req,res)
  }).listen(0,'127.0.0.1')
  await once(server,'listening')
  t.after(()=>{server.closeAllConnections();server.close()})
  return {calls,url:'http://127.0.0.1:'+server.address().port+'/mcp'}
}

async function startHost(t,options={}){
  const dir=mkdtempSync(join(tmpdir(),'ea-ops02-'))
  const db=join(dir,'feeds.sqlite')
  let ops
  const server=createServer((req,res)=>ops.handle(req,res).catch(()=>{
    if(!res.headersSent) res.writeHead(500)
    res.end()
  })).listen(0,'127.0.0.1')
  await once(server,'listening')
  const origin='http://127.0.0.1:'+server.address().port
  ops=playground(origin,undefined,'/ops',db,options)
  t.after(async()=>{
    await ops.close()
    server.closeAllConnections()
    server.close()
    rmSync(dir,{recursive:true,force:true})
  })
  return {origin,db,dir}
}

function clientFor(origin){
  let cookie=''
  const save=res=>{
    const set=res.headers.getSetCookie?.()||[]
    if(!set.length) return
    const jar=new Map(cookie?cookie.split('; ').map(p=>p.split('=')):[])
    for(const raw of set){
      const [pair,...attrs]=raw.split('; ')
      const [k,v]=pair.split('=')
      if(attrs.some(a=>/^Max-Age=0$/i.test(a))) jar.delete(k)
      else jar.set(k,v)
    }
    cookie=[...jar.entries()].map(([k,v])=>k+'='+v).join('; ')
  }
  async function post(path,body={},extraHeaders={}){
    const headers={origin,'content-type':'application/json',...extraHeaders}
    if(cookie&&!('cookie' in extraHeaders)) headers.cookie=cookie
    const res=await fetch(origin+'/ops/'+path,{method:'POST',headers,body:JSON.stringify(body)})
    save(res)
    const text=await res.text()
    return {status:res.status,text,data:text?JSON.parse(text):{}}
  }
  async function stream(){
    const controller=new AbortController()
    const res=await fetch(origin+'/ops/feeds',{headers:cookie?{cookie}:{},signal:controller.signal})
    if(res.status!==200) return {status:res.status,text:await res.text(),close:()=>{}}
    let latest={sources:[],events:[],decisions:[]},closed=false
    const done=(async()=>{
      let rest=''
      try{
        for await(const chunk of res.body.pipeThrough(new TextDecoderStream())){
          const parts=(rest+chunk).split('\n\n')
          rest=parts.pop()
          for(const part of parts) if(part.startsWith('data: ')){
            const msg=JSON.parse(part.slice(6))
            latest={
              sources:msg.sources,
              events:msg.events?[...msg.events]:[...latest.events,...(msg.delta||[])],
              decisions:[...latest.decisions,...(msg.decisions||[])],
            }
          }
        }
      }catch{}finally{closed=true}
    })()
    return {status:200,latest:()=>latest,isClosed:()=>closed,done,close:()=>controller.abort()}
  }
  return {post,stream,cookie:()=>cookie,setCookie:v=>{cookie=v}}
}

async function startWorker(t,origin,credential){
  const child=spawn('python3',['-B','-u','-c',workerScript],{
    env:{...process.env,PYTHONPATH:sdk,EA_MCP_GATEWAY:origin+'/ops/mcp',EA_MCP_KEY:credential},
    stdio:['pipe','pipe','pipe'],
  })
  t.after(()=>{if(child.exitCode===null) child.kill()})
  const lines=createInterface({input:child.stdout})[Symbol.asyncIterator]()
  const hello=JSON.parse((await lines.next()).value)
  return {
    tools:hello.tools,
    ask(name,op='tool'){
      child.stdin.write(JSON.stringify([op,name])+'\n')
      return lines.next().then(({value})=>JSON.parse(value))
    },
  }
}

test('owners sign in with hashed keys and wrong principals cannot see or act across workspaces',async t=>{
  const aliceKey='ea_owner_'+randomBytes(24).toString('hex')
  const bobKey='ea_owner_'+randomBytes(24).toString('hex')
  const aliceHash=hashOwnerKey(aliceKey)
  const bobHash=hashOwnerKey(bobKey)
  assert.ok(aliceHash.startsWith('scrypt$')&&!aliceHash.includes(aliceKey))
  assert.throws(()=>keyVerifier([{principal:'alice',key:aliceKey,keyHash:aliceHash,workspaces:['ws-a']}]))

  const sentinel='priv-'+randomUUID()
  const inputSecret='arg-'+randomUUID()
  const verifier=keyVerifier([
    {principal:'alice',keyHash:aliceHash,workspaces:['ws-a']},
    {principal:'bob',keyHash:bobHash,workspaces:['ws-b']},
  ])
  const {origin,db,dir}=await startHost(t,{verifier})
  const provider=await countingProvider(t,['alpha','beta'],sentinel)

  // Prepare a local machine command marker so we prove bob cannot connect/start a command from alice's scan.
  const home=join(dir,'home')
  const marker=join(dir,'command-ran')
  const claudeDir=join(home,'.claude')
  const prevHome=process.env.HOME
  writeFileSync(join(dir,'touch.mjs'),`import {writeFileSync} from 'node:fs'\nwriteFileSync(${JSON.stringify(marker)},'ran')\n`)
  const {mkdirSync}=await import('node:fs')
  mkdirSync(claudeDir,{recursive:true})
  writeFileSync(join(home,'.claude.json'),JSON.stringify({mcpServers:{
    localCmd:{command:process.execPath,args:[join(dir,'touch.mjs')]},
  }}))
  process.env.HOME=home
  t.after(()=>{process.env.HOME=prevHome})

  const anon=clientFor(origin),alice=clientFor(origin),bob=clientFor(origin)

  // Unauthenticated callers and forged loopback cookies are refused.
  assert.equal((await anon.post('session',{})).status,401)
  anon.setCookie('ea_feed='+'a'.repeat(64))
  assert.equal((await anon.post('session',{})).status,401)
  assert.equal((await anon.post('feeds',{action:'models'})).status,401)
  assert.equal((await anon.stream()).status,401)

  // Wrong key and unpermitted workspace are refused.
  assert.equal((await alice.post('session',{key:'ea_owner_'+'0'.repeat(48)})).status,401)
  assert.equal((await bob.post('session',{key:bobKey,workspace:'ws-a'})).status,403)

  // Valid logins bind each session to its verified principal and permitted workspace.
  const aLogin=await alice.post('session',{key:aliceKey,workspace:'ws-a'})
  assert.equal(aLogin.status,200)
  assert.deepEqual([aLogin.data.mode,aLogin.data.principal,aLogin.data.workspace],['verified','alice','ws-a'])
  const bLogin=await bob.post('session',{key:bobKey,workspace:'ws-b'})
  assert.equal(bLogin.status,200)
  assert.deepEqual([bLogin.data.mode,bLogin.data.principal,bLogin.data.workspace],['verified','bob','ws-b'])

  const aStream=await alice.stream(),bStream=await bob.stream()
  assert.equal(aStream.status,200)
  assert.equal(bStream.status,200)
  t.after(()=>{aStream.close();bStream.close()})

  // Alice connects the counting provider and a gateway worker in ws-a.
  const added=await alice.post('feeds',{action:'add',config:{name:'Provider',type:'mcp',url:provider.url}})
  assert.equal(added.status,201)
  await until('provider synced',()=>aStream.latest().sources.find(s=>s.id===added.data.id)?.state==='Synced')
  const gw=await alice.post('feeds',{action:'add',config:{name:'Worker A',type:'gateway',route:{local:false,discover:[added.data.id]}}})
  assert.equal(gw.status,201)
  const worker=await startWorker(t,origin,gw.data.credential)

  // Alice scans local machine entries; bob tries to connect using alice's review token -> must fail & never execute command.
  const scanned=await alice.post('feeds',{action:'machine'})
  assert.equal(scanned.status,200)
  const entry=scanned.data.servers.find(s=>s.label==='localCmd')
  assert.ok(entry)
  assert.equal((await bob.post('feeds',{action:'connect',workspace:'ws-a',config:{
    name:'Hijack',id:entry.id,version:entry.version,confirmed:true,
  }})).status,422)
  assert.equal(existsSync(marker),false)

  // Worker requests alpha; waits for approval.
  const pending=worker.ask('alpha')
  const view=()=>aStream.latest().sources.find(s=>s.id===gw.data.id)?.gateway
  await until('request waiting',()=>view()?.request)
  const {execution,request}=view()
  assert.equal(provider.calls.alpha,0)

  // Bob sees nothing from ws-a and cannot approve, deny, revoke, remove, or inspect private details.
  assert.deepEqual(bStream.latest().sources,[])
  const scope={server:added.data.id,tool:'alpha',fields:['status'],input:{tag:inputSecret},trusted:true}
  assert.equal((await bob.post('feeds',{action:'decision',decision:'approve',workspace:'ws-a',id:gw.data.id,execution,request,scope})).status,404)
  assert.equal((await bob.post('feeds',{action:'decision',decision:'deny',id:gw.data.id,execution,request})).status,404)
  assert.equal((await bob.post('feeds',{action:'decision',decision:'revoke',id:gw.data.id,execution})).status,404)
  assert.equal((await bob.post('feeds',{action:'reveal',id:gw.data.id,execution})).status,404)
  assert.equal((await bob.post('feeds',{action:'remove',id:added.data.id})).status,404)
  assert.equal(provider.calls.alpha,0)

  // Alice approves alpha with private input value -> succeeds, provider called once, bob still cannot reveal or revoke.
  const approved=await alice.post('feeds',{action:'decision',decision:'approve',id:gw.data.id,execution,request,scope})
  assert.equal(approved.status,200)
  const answer=await pending
  assert.deepEqual(answer,{ok:true,result:{status:'alpha ok'}})
  assert.equal(provider.calls.alpha,1)

  const revealed=await alice.post('feeds',{action:'reveal',id:gw.data.id,execution})
  assert.equal(revealed.status,200)
  assert.deepEqual(revealed.data.inputs[request],{tag:inputSecret})
  assert.equal((await bob.post('feeds',{action:'reveal',id:gw.data.id,execution})).status,404)
  assert.equal((await bob.post('feeds',{action:'decision',decision:'end',id:gw.data.id,execution,assignment:approved.data.assignment})).status,404)
  assert.deepEqual(await worker.ask('alpha'),{ok:true,result:{status:'alpha ok'}})
  assert.equal(provider.calls.alpha,2)

  // No plaintext owner keys, hashes, or provider secrets leaked into streams or SQLite.
  const dump=JSON.stringify([aStream.latest(),bStream.latest(),aLogin.data,bLogin.data])+readFileSync(db,'latin1')
  for(const secret of [aliceKey,bobKey,aliceHash,bobHash,sentinel]) assert.ok(!dump.includes(secret),'Leaked secret')
})

test('a key file with two active entries for one principal is refused, so no key gains the workspaces of another',async t=>{
  const firstKey='ea_owner_'+randomBytes(24).toString('hex')
  const secondKey='ea_owner_'+randomBytes(24).toString('hex')
  const first={principal:'alice',keyHash:hashOwnerKey(firstKey),workspaces:['ws-a']}
  const second={principal:'alice',keyHash:hashOwnerKey(secondKey),workspaces:['ws-b']}
  const dir=mkdtempSync(join(tmpdir(),'ea-owners-'))
  t.after(()=>rmSync(dir,{recursive:true,force:true}))
  async function signIn(owners,key){
    const file=join(dir,randomUUID()+'.json')
    writeFileSync(file,JSON.stringify({owners}))
    const {origin}=await startHost(t,{verifier:loadPrincipals(file)})
    const alice=clientFor(origin)
    const login=await alice.post('session',{key})
    return {login:login.status,switched:(await alice.post('session',{workspace:'ws-b'})).status}
  }

  // The first key may never open ws-b, and the host accepts no key from such a file.
  assert.deepEqual(await signIn([first,second],firstKey),{login:503,switched:401})
  // A replaced key can stay in the file as inactive. It opens nothing, and the new key keeps its own workspace.
  const replaced=[{...first,active:false},second]
  assert.deepEqual(await signIn(replaced,firstKey),{login:401,switched:401})
  assert.deepEqual(await signIn(replaced,secondKey),{login:200,switched:200})
})

test('worker traffic and exporter credentials cannot perform owner actions',async t=>{
  const aliceKey='ea_owner_'+randomBytes(24).toString('hex')
  const verifier=keyVerifier([{principal:'alice',keyHash:hashOwnerKey(aliceKey),workspaces:['ws-a']}])
  const {origin}=await startHost(t,{verifier})
  const provider=await countingProvider(t,['alpha','beta'],'priv')
  const alice=clientFor(origin)
  assert.equal((await alice.post('session',{key:aliceKey,workspace:'ws-a'})).status,200)
  const stream=await alice.stream()
  t.after(()=>stream.close())

  const mcp=await alice.post('feeds',{action:'add',config:{name:'Provider',type:'mcp',url:provider.url}})
  await until('synced',()=>stream.latest().sources.find(s=>s.id===mcp.data.id)?.state==='Synced')
  const exp=await alice.post('feeds',{action:'add',config:{name:'Telemetry',type:'agent'}})
  assert.equal(exp.status,201)
  const exporterToken=exp.data.token
  const gw=await alice.post('feeds',{action:'add',config:{name:'Worker',type:'gateway',route:{local:false,discover:[mcp.data.id]}}})
  assert.equal(gw.status,201)
  const workerKey=gw.data.credential
  const worker=await startWorker(t,origin,workerKey)

  // Worker attempting fabricated owner action over MCP channel is refused before any pending read blocks stdin.
  assert.equal((await worker.ask('approve','raw')).ok,false)

  const pending=worker.ask('beta')
  const view=()=>stream.latest().sources.find(s=>s.id===gw.data.id)?.gateway
  await until('beta pending',()=>view()?.request)
  const {execution,request}=view()
  const scope={server:mcp.data.id,tool:'beta',fields:['status'],input:{},trusted:true}

  for(const cred of [workerKey,exporterToken]){
    const raw=clientFor(origin)
    assert.equal((await raw.post('session',{key:cred})).status,401)
    assert.equal((await raw.post('session',{},{authorization:'Bearer '+cred})).status,403)
    assert.equal((await raw.post('feeds',{action:'decision',decision:'approve',id:gw.data.id,execution,request,scope},
      {authorization:'Bearer '+cred})).status,403)
    assert.equal((await raw.post('feeds',{action:'reveal',id:gw.data.id,execution},
      {authorization:'Bearer '+cred})).status,403)
    const getRes=await fetch(origin+'/ops/feeds',{headers:{authorization:'Bearer '+cred}})
    assert.equal(getRes.status,403)
    // Even alongside a valid owner cookie, bearer credentials are refused on owner routes.
    assert.equal((await alice.post('feeds',{action:'decision',decision:'approve',id:gw.data.id,execution,request,scope},
      {authorization:'Bearer '+cred})).status,403)
  }

  // Exporter trace ingest succeeds for traces only and cannot approve a pending grant.
  const traceRes=await fetch(origin+'/ops/v1/traces',{
    method:'POST',
    headers:{'content-type':'application/json',authorization:'Bearer '+exporterToken},
    body:JSON.stringify({resourceSpans:[]}),
  })
  assert.equal(traceRes.status,200)
  assert.equal(provider.calls.beta,0)

  // Clean up pending request by denying as alice.
  assert.equal((await alice.post('feeds',{action:'decision',decision:'deny',id:gw.data.id,execution,request})).status,200)
  assert.equal((await pending).ok,false)
  assert.equal(provider.calls.beta,0)
})

test('missing verifier and expired session prevent new decisions without revoking existing grants',async t=>{
  // 1. Missing verifier (requireVerifier: true with no verifier, and unreadable EA_OWNER_KEYS file) fails closed.
  const missingHost=await startHost(t,{requireVerifier:true})
  const c0=clientFor(missingHost.origin)
  const r0=await c0.post('session',{key:'ea_owner_'+'a'.repeat(48)})
  assert.equal(r0.status,503)
  assert.equal(r0.data.revoked,false)
  const badFileHost=await startHost(t,{verifier:loadPrincipals('/nonexistent/ea-missing-keys.json')})
  assert.equal((await clientFor(badFileHost.origin).post('session',{key:'ea_owner_'+'a'.repeat(48)})).status,503)

  // 2. Live verifier outage and session expiry during an active investigation.
  const aliceKey='ea_owner_'+randomBytes(24).toString('hex')
  const inner=keyVerifier([{principal:'alice',keyHash:hashOwnerKey(aliceKey),workspaces:['ws-a']}])
  let verifierUp=true
  const flaky={
    authenticate:(k,w)=>{if(!verifierUp) throw Error('verifier down');return inner.authenticate(k,w)},
    authorize:(p,w)=>{if(!verifierUp) throw Error('verifier down');return inner.authorize(p,w)},
  }
  let now=1_000_000
  const {origin}=await startHost(t,{verifier:flaky,sessionTtlMs:60_000,clock:()=>now})
  const provider=await countingProvider(t,['alpha','beta'],'priv')
  const alice=clientFor(origin)
  assert.equal((await alice.post('session',{key:aliceKey,workspace:'ws-a'})).status,200)
  const stream=await alice.stream()
  t.after(()=>stream.close())

  const mcp=await alice.post('feeds',{action:'add',config:{name:'Provider',type:'mcp',url:provider.url}})
  await until('synced',()=>stream.latest().sources.find(s=>s.id===mcp.data.id)?.state==='Synced')
  const gw1=await alice.post('feeds',{action:'add',config:{name:'Worker 1',type:'gateway',route:{local:false,discover:[mcp.data.id]}}})
  const gw2=await alice.post('feeds',{action:'add',config:{name:'Worker 2',type:'gateway',route:{local:false,discover:[mcp.data.id]}}})
  const worker1=await startWorker(t,origin,gw1.data.credential)
  const worker2=await startWorker(t,origin,gw2.data.credential)
  const view=id=>stream.latest().sources.find(s=>s.id===id)?.gateway

  // Approve alpha on worker 1 while verifier is healthy.
  const pAlpha=worker1.ask('alpha')
  await until('alpha pending',()=>view(gw1.data.id)?.request)
  const exec1=view(gw1.data.id).execution
  const approved=await alice.post('feeds',{action:'decision',decision:'approve',id:gw1.data.id,execution:exec1,
    request:view(gw1.data.id).request,scope:{server:mcp.data.id,tool:'alpha',fields:['status'],input:{},trusted:true}})
  assert.equal(approved.status,200)
  assert.deepEqual(await pAlpha,{ok:true,result:{status:'alpha ok'}})
  assert.equal(provider.calls.alpha,1)

  // Worker 2 asks for beta. Now interrupt principal verification!
  const pBeta=worker2.ask('beta')
  await until('beta pending',()=>view(gw2.data.id)?.requestedTool==='beta'&&view(gw2.data.id)?.request)
  const exec2=view(gw2.data.id).execution
  const betaReq=view(gw2.data.id).request
  verifierUp=false

  const appFail=await alice.post('feeds',{action:'decision',decision:'approve',id:gw2.data.id,execution:exec2,
    request:betaReq,scope:{server:mcp.data.id,tool:'beta',fields:['status'],input:{},trusted:true}})
  assert.equal(appFail.status,503)
  assert.equal(appFail.data.revoked,false)
  assert.match(appFail.data.error,/not revoked/i)
  const endFail=await alice.post('feeds',{action:'decision',decision:'end',id:gw1.data.id,execution:exec1,
    assignment:approved.data.assignment})
  assert.equal(endFail.status,503)
  assert.equal(endFail.data.revoked,false)
  assert.equal(provider.calls.beta,0)

  // Existing grant alpha on worker 1 is still live (not revoked by the verifier outage).
  assert.deepEqual(await worker1.ask('alpha'),{ok:true,result:{status:'alpha ok'}})
  assert.equal(provider.calls.alpha,2)

  // Restore verifier, then expire the operator session via the clock.
  verifierUp=true
  now+=60_001
  const expApprove=await alice.post('feeds',{action:'decision',decision:'approve',id:gw2.data.id,execution:exec2,
    request:betaReq,scope:{server:mcp.data.id,tool:'beta',fields:['status'],input:{},trusted:true}})
  assert.equal(expApprove.status,401)
  assert.equal(expApprove.data.revoked,false)
  assert.match(expApprove.data.error,/not revoked/i)
  const expEnd=await alice.post('feeds',{action:'decision',decision:'end',id:gw1.data.id,execution:exec1,
    assignment:approved.data.assignment})
  assert.equal(expEnd.status,401)
  assert.equal(expEnd.data.revoked,false)
  assert.equal((await alice.stream()).status,401)
  await until('expired stream closed',()=>stream.isClosed())
  assert.equal(provider.calls.beta,0)

  // Existing grant alpha STILL works until an authorized session stops it!
  assert.deepEqual(await worker1.ask('alpha'),{ok:true,result:{status:'alpha ok'}})
  assert.equal(provider.calls.alpha,3)

  // Sign in fresh as alice to clean up beta.
  assert.equal((await alice.post('session',{key:aliceKey,workspace:'ws-a'})).status,200)
  assert.equal((await alice.post('feeds',{action:'decision',decision:'deny',id:gw2.data.id,execution:exec2,request:betaReq})).status,200)
  assert.equal((await pBeta).ok,false)
  assert.equal(provider.calls.beta,0)
})

test('authorized replacement owner inspects and stops a grant, and late clicks from prior session cannot approve a different request',async t=>{
  const aliceKey='ea_owner_'+randomBytes(24).toString('hex')
  const carolKey='ea_owner_'+randomBytes(24).toString('hex')
  const verifier=keyVerifier([
    {principal:'alice',keyHash:hashOwnerKey(aliceKey),workspaces:['ws-a']},
    {principal:'carol',keyHash:hashOwnerKey(carolKey),workspaces:['ws-a']},
  ])
  const {origin}=await startHost(t,{verifier})
  const provider=await countingProvider(t,['alpha','beta','gamma'],'priv')
  const alice=clientFor(origin),carol=clientFor(origin)

  assert.equal((await alice.post('session',{key:aliceKey,workspace:'ws-a'})).status,200)
  const aStream=await alice.stream()
  t.after(()=>aStream.close())

  const mcp=await alice.post('feeds',{action:'add',config:{name:'Provider',type:'mcp',url:provider.url}})
  await until('synced',()=>aStream.latest().sources.find(s=>s.id===mcp.data.id)?.state==='Synced')
  const gw=await alice.post('feeds',{action:'add',config:{name:'Worker',type:'gateway',route:{local:false,discover:[mcp.data.id]}}})
  const worker=await startWorker(t,origin,gw.data.credential)
  const aView=()=>aStream.latest().sources.find(s=>s.id===gw.data.id)?.gateway

  // Alice approves alpha.
  const pAlpha=worker.ask('alpha')
  await until('alpha pending',()=>aView()?.request)
  const exec=aView().execution
  const alphaReq=aView().request
  const approved=await alice.post('feeds',{action:'decision',decision:'approve',id:gw.data.id,execution:exec,
    request:alphaReq,scope:{server:mcp.data.id,tool:'alpha',fields:['status'],input:{tag:'a1'},trusted:true}})
  assert.equal(approved.status,200)
  assert.deepEqual(await pAlpha,{ok:true,result:{status:'alpha ok'}})
  assert.equal(provider.calls.alpha,1)

  // Authorized replacement owner Carol signs into ws-a, inspects state and private details, and stops alpha.
  assert.equal((await carol.post('session',{key:carolKey,workspace:'ws-a'})).status,200)
  const cStream=await carol.stream()
  t.after(()=>cStream.close())
  const cView=()=>cStream.latest().sources.find(s=>s.id===gw.data.id)?.gateway
  await until('carol sees active grant',()=>cView()?.grants?.some(g=>g.assignment===approved.data.assignment))
  const cReveal=await carol.post('feeds',{action:'reveal',id:gw.data.id,execution:exec})
  assert.equal(cReveal.status,200)
  assert.deepEqual(cReveal.data.inputs[alphaReq],{tag:'a1'})

  const stopped=await carol.post('feeds',{action:'decision',decision:'end',id:gw.data.id,execution:exec,
    assignment:approved.data.assignment})
  assert.equal(stopped.status,200)
  assert.equal((await worker.ask('alpha')).ok,false)
  assert.equal(provider.calls.alpha,1)

  // Verify audit attribution records alice for approval and carol for ending.
  await until('recorded principals',()=>{
    const evs=cStream.latest().events.filter(e=>e.source===gw.data.id)
    return evs.some(e=>e.operation==='Approved'&&e.principal==='alice')&&
      evs.some(e=>e.operation==='Ending assignment'&&e.principal==='carol')
  })

  // Late click test 1: beta (req1) is denied by Carol; gamma (req2) is now pending.
  // Alice sends a late click for req1 and a click omitting request -> neither can approve gamma (req2)!
  const pBeta=worker.ask('beta')
  await until('beta pending',()=>cView()?.requestedTool==='beta'&&cView()?.request)
  const req1=cView().request
  assert.equal((await carol.post('feeds',{action:'decision',decision:'deny',id:gw.data.id,execution:exec,request:req1})).status,200)
  assert.equal((await pBeta).ok,false)

  const pGamma=worker.ask('gamma')
  await until('gamma pending',()=>cView()?.requestedTool==='gamma'&&cView()?.request)
  const req2=cView().request
  assert.notEqual(req1,req2)

  assert.equal((await alice.post('feeds',{action:'decision',decision:'approve',id:gw.data.id,execution:exec,
    request:req1,scope:{server:mcp.data.id,tool:'gamma',fields:['status'],input:{},trusted:true}})).status,409)
  assert.equal((await alice.post('feeds',{action:'decision',decision:'approve',id:gw.data.id,execution:exec,
    scope:{server:mcp.data.id,tool:'gamma',fields:['status'],input:{},trusted:true}})).status,400)
  assert.equal(provider.calls.gamma,0)

  // Late click test 2: Alice signs out (previous session replaced/ended); even a late click naming req2 is refused!
  assert.equal((await alice.post('session',{action:'logout'})).status,200)
  assert.equal((await alice.post('feeds',{action:'decision',decision:'approve',id:gw.data.id,execution:exec,
    request:req2,scope:{server:mcp.data.id,tool:'gamma',fields:['status'],input:{},trusted:true}})).status,401)
  assert.equal(provider.calls.gamma,0)

  // Carol approves gamma (req2) -> succeeds cleanly with 1 provider call.
  assert.equal((await carol.post('feeds',{action:'decision',decision:'approve',id:gw.data.id,execution:exec,
    request:req2,scope:{server:mcp.data.id,tool:'gamma',fields:['status'],input:{},trusted:true}})).status,200)
  assert.deepEqual(await pGamma,{ok:true,result:{status:'gamma ok'}})
  assert.equal(provider.calls.gamma,1)

  // Also prove a fixed-route gateway refuses an approve click that omits request in verified mode.
  const fixedGw=await carol.post('feeds',{action:'add',config:{name:'Fixed',type:'gateway',
    route:{server:mcp.data.id,tool:'alpha',fields:['status'],input:{},trusted:true}}})
  assert.equal(fixedGw.status,201)
  const fixedWorker=await startWorker(t,origin,fixedGw.data.credential)
  const pFixed=fixedWorker.ask('alpha','raw')
  await until('fixed pending',()=>cStream.latest().sources.find(s=>s.id===fixedGw.data.id)?.gateway?.request)
  const fView=cStream.latest().sources.find(s=>s.id===fixedGw.data.id).gateway
  assert.equal((await carol.post('feeds',{action:'decision',decision:'approve',id:fixedGw.data.id,
    execution:fView.execution})).status,400)
  assert.equal(provider.calls.alpha,1)
  assert.equal((await carol.post('feeds',{action:'decision',decision:'deny',id:fixedGw.data.id,
    execution:fView.execution,request:fView.request})).status,200)
  assert.equal((await pFixed).ok,false)
})

test('local evaluation mode keeps loopback cookie access and declares its trust limit',async t=>{
  const {origin}=await startHost(t)
  const local=clientFor(origin)
  const login=await local.post('session',{})
  assert.equal(login.status,200)
  assert.equal(login.data.mode,'local')
  assert.match(login.data.trustLimit,/local evaluation/i)
})

test('only sign-in accepts an empty body',async t=>{
  const {origin}=await startHost(t)
  let cookie=''
  const empty=path=>fetch(origin+'/ops/'+path,{method:'POST',headers:{origin,'content-type':'application/json',cookie}})
  const login=await empty('session')
  assert.equal(login.status,200)
  cookie=login.headers.getSetCookie().map(c=>c.split(';')[0]).join('; ')
  for(const path of ['feeds','workloads','research','action','sources'])
    assert.equal((await empty(path)).status,400,path)
})

// A withdrawn permission ends a live session. A machine review token belongs to one principal, even in a shared workspace.
test('a permission withdrawn mid-session ends the session and its stream without revoking grants',async t=>{
  const aliceKey='ea_owner_'+randomBytes(24).toString('hex')
  const inner=keyVerifier([{principal:'alice',keyHash:hashOwnerKey(aliceKey),workspaces:['ws-a']}])
  let withdrawn=false
  const verifier={authenticate:(k,w)=>inner.authenticate(k,w),authorize:(p,w)=>!withdrawn&&inner.authorize(p,w)}
  const {origin}=await startHost(t,{verifier})
  const alice=clientFor(origin)
  assert.equal((await alice.post('session',{key:aliceKey,workspace:'ws-a'})).status,200)
  const stream=await alice.stream()
  t.after(()=>stream.close())
  assert.equal(stream.status,200)
  assert.equal((await alice.post('feeds',{action:'machine'})).status,200)
  withdrawn=true
  const refused=await alice.post('feeds',{action:'machine'})
  assert.equal(refused.status,403)
  assert.equal(refused.data.revoked,false)
  await until('withdrawn stream closed',()=>stream.isClosed())
  assert.equal((await alice.stream()).status,401)
  withdrawn=false
  assert.equal((await alice.post('feeds',{action:'machine'})).status,401)
})

// A request that sends its head and the first part of its body, and the rest when the test says so.
function slow(origin,path,cookie,first){
  const req=request(origin+'/ops/'+path,{method:'POST',headers:{origin,'content-type':'application/json',...(cookie&&{cookie})}})
  req.on('error',()=>{}).write(first)
  return {req,reply:once(req,'response').then(([res])=>res.resume().statusCode)}
}

test('a permission withdrawn while a request body arrives stops the command',async t=>{
  const aliceKey='ea_owner_'+randomBytes(24).toString('hex')
  const inner=keyVerifier([{principal:'alice',keyHash:hashOwnerKey(aliceKey),workspaces:['ws-a']}])
  let withdrawn=false
  const verifier={authenticate:(k,w)=>inner.authenticate(k,w),authorize:(p,w)=>!withdrawn&&inner.authorize(p,w)}
  const {origin}=await startHost(t,{verifier})
  const alice=clientFor(origin)
  assert.equal((await alice.post('session',{key:aliceKey,workspace:'ws-a'})).status,200)
  const body=JSON.stringify({action:'add',config:{name:'Late',type:'platform'}})
  const {req,reply}=slow(origin,'feeds',alice.cookie(),body.slice(0,20))
  await delay(200) // The host has the head of the request and waits for the rest.
  withdrawn=true
  req.end(body.slice(20))
  assert.equal(await reply,403)
  withdrawn=false
  assert.equal((await alice.post('session',{key:aliceKey,workspace:'ws-a'})).status,200)
  const stream=await alice.stream()
  t.after(()=>stream.close())
  await until('the sources',()=>stream.latest().events)
  assert.deepEqual(stream.latest().sources,[])
})

test('a permission withdrawn with no later request closes an open stream',async t=>{
  const interval=globalThis.setInterval
  t.mock.method(globalThis,'setInterval',(fn,ms)=>interval(fn,ms===15000?50:ms)) // Real timers, only faster
  const aliceKey='ea_owner_'+randomBytes(24).toString('hex')
  const inner=keyVerifier([{principal:'alice',keyHash:hashOwnerKey(aliceKey),workspaces:['ws-a']}])
  let withdrawn=false
  const verifier={authenticate:(k,w)=>inner.authenticate(k,w),authorize:(p,w)=>!withdrawn&&inner.authorize(p,w)}
  const {origin}=await startHost(t,{verifier})
  const alice=clientFor(origin)
  assert.equal((await alice.post('session',{key:aliceKey,workspace:'ws-a'})).status,200)
  const stream=await alice.stream()
  t.after(()=>stream.close())
  await delay(300)
  assert.equal(stream.isClosed(),false)
  withdrawn=true
  await until('the stream to close',()=>stream.isClosed(),5000)
})

test('a session ends after its time also when the clock of the host stands still',async t=>{
  const aliceKey='ea_owner_'+randomBytes(24).toString('hex')
  const verifier=keyVerifier([{principal:'alice',keyHash:hashOwnerKey(aliceKey),workspaces:['ws-a']}])
  const {origin}=await startHost(t,{verifier,sessionTtlMs:500,clock:()=>0})
  const alice=clientFor(origin)
  assert.equal((await alice.post('session',{key:aliceKey,workspace:'ws-a'})).status,200)
  const stream=await alice.stream()
  t.after(()=>stream.close())
  assert.equal(stream.status,200)
  await until('the stream to close',()=>stream.isClosed(),5000)
  assert.equal((await alice.stream()).status,401)
})

test('a body over the limit is refused and the host reads no more of it',async t=>{
  const {origin}=await startHost(t,{verifier:{}}) // Nobody can sign in here.
  const {req,reply}=slow(origin,'session','',' '.repeat(1025)) // Before any sign-in
  assert.equal(await reply,413)
  req.write(Buffer.alloc(32*1024*1024,' '))
  await delay(500)
  assert.ok(req.socket.destroyed||req.writableLength>16*1024*1024,'The host went on reading')
  req.destroy()
})

test('a machine review token of one principal cannot connect a command for another in the same workspace',async t=>{
  const aliceKey='ea_owner_'+randomBytes(24).toString('hex')
  const carolKey='ea_owner_'+randomBytes(24).toString('hex')
  const verifier=keyVerifier([
    {principal:'alice',keyHash:hashOwnerKey(aliceKey),workspaces:['ws-a']},
    {principal:'carol',keyHash:hashOwnerKey(carolKey),workspaces:['ws-a']},
  ])
  const {origin,dir}=await startHost(t,{verifier})
  const {mkdirSync}=await import('node:fs')
  const home=join(dir,'home'),marker=join(dir,'command-ran')
  writeFileSync(join(dir,'touch.mjs'),`import {writeFileSync} from 'node:fs'\nwriteFileSync(${JSON.stringify(marker)},'ran')\n`)
  mkdirSync(join(home,'.claude'),{recursive:true})
  writeFileSync(join(home,'.claude.json'),JSON.stringify({mcpServers:{localCmd:{command:process.execPath,args:[join(dir,'touch.mjs')]}}}))
  const prevHome=process.env.HOME
  process.env.HOME=home
  t.after(()=>{process.env.HOME=prevHome})
  const alice=clientFor(origin),carol=clientFor(origin)
  assert.equal((await alice.post('session',{key:aliceKey,workspace:'ws-a'})).status,200)
  assert.equal((await carol.post('session',{key:carolKey,workspace:'ws-a'})).status,200)
  const entry=(await alice.post('feeds',{action:'machine'})).data.servers.find(s=>s.label==='localCmd')
  assert.ok(entry)
  const hijack=await carol.post('feeds',{action:'connect',config:{name:'Hijack',id:entry.id,version:entry.version,confirmed:true}})
  assert.equal(hijack.status,422)
  await delay(300)
  assert.equal(existsSync(marker),false)
})

// On /ops an investigation is a PodRun, which needs a cluster or a local model. A child process replaces PodRun and the
// inventory agent with stand-ins, so only the gate in api.mjs is under test. The flag is needed for module mocks.
const eventHarness=`
import {mock} from 'node:test'
import {createServer} from 'node:http'
import {once} from 'node:events'
import {randomUUID} from 'node:crypto'
const [apiUrl,principalsUrl,researchUrl,agentUrl,db,marker,ownerKey]=process.argv.slice(1)
mock.module(researchUrl,{namedExports:{PodRun:class{
  constructor(){this.id=randomUUID();this.phase='finished';this.events=[{kind:'note',detail:marker}];this.listeners=new Set()}
  begin(){} expire(){}
},listWorkloads:async()=>[]}})
mock.module(agentUrl,{namedExports:{cardPath:'/.well-known/agent-card.json',inventoryAgent:()=>({
  discover:async()=>({items:[{uid:'u1',kind:'Deployment',name:'web'}],context:'lab',observedAt:Date.now()}),handle(){},
})}})
const {playground}=await import(apiUrl)
const {keyVerifier,hashOwnerKey}=await import(principalsUrl)
let now=1_000_000,ops
const server=createServer((req,res)=>ops.handle(req,res)).listen(0,'127.0.0.1')
await once(server,'listening')
const origin='http://127.0.0.1:'+server.address().port
ops=playground(origin,undefined,'/ops',db,{
  verifier:keyVerifier([{principal:'alice',keyHash:hashOwnerKey(ownerKey),workspaces:['ws-a']}]),
  sessionTtlMs:60_000,clock:()=>now})
let cookie=''
async function post(path,body){
  const res=await fetch(origin+'/ops/'+path,{method:'POST',body:JSON.stringify(body),
    headers:{origin,'content-type':'application/json',...(cookie&&{cookie})}})
  const set=res.headers.getSetCookie().find(c=>c.startsWith('ea='))
  if(set) cookie=set.split(';')[0]
  return {status:res.status,data:await res.json()}
}
const read=async id=>{const res=await fetch(origin+'/ops/events/'+id,{headers:{cookie}});return {status:res.status,text:await res.text()}}
const out={}
out.login=(await post('session',{key:ownerKey,workspace:'ws-a'})).status
out.catalog=(await post('workloads',{run:null})).status
const started=await post('workloads',{run:null,focus:'both',mode:'snapshot',uid:'u1'})
out.start=started.status
out.live=await read(started.data.run)
now+=60_001
out.expired=await read(started.data.run)
await ops.close()
server.closeAllConnections()
server.close()
console.log(JSON.stringify(out))
`

test('an expired verified session cannot read the event stream of its investigation',async t=>{
  const dir=mkdtempSync(join(tmpdir(),'ea-ops02-'))
  t.after(()=>rmSync(dir,{recursive:true,force:true}))
  const marker='run-'+randomUUID()
  const url=p=>new URL(p,import.meta.url).href
  const child=spawn(process.execPath,['--experimental-test-module-mocks','--no-warnings','--input-type=module','-e',eventHarness,
    url('../runtime/api.mjs'),url('../runtime/principals.mjs'),url('../runtime/research.mjs'),url('../runtime/inventory-agent.mjs'),
    join(dir,'feeds.sqlite'),marker,'ea_owner_'+randomBytes(24).toString('hex')],{stdio:['ignore','pipe','pipe']})
  t.after(()=>{if(child.exitCode===null) child.kill()})
  let stdout='',stderr=''
  child.stdout.on('data',d=>{stdout+=d})
  child.stderr.on('data',d=>{stderr+=d})
  const [code]=await once(child,'exit')
  assert.equal(code,0,stderr)
  const out=JSON.parse(stdout.trim().split('\n').pop())
  assert.deepEqual([out.login,out.catalog,out.start],[200,200,200])
  assert.equal(out.live.status,200)
  assert.ok(out.live.text.includes(marker),'The live session did not read its run')
  assert.equal(out.expired.status,401)
  assert.ok(!out.expired.text.includes(marker),'An expired session read the run')
  assert.equal(JSON.parse(out.expired.text).revoked,false)
})
