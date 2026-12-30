import {test} from 'node:test'
import assert from 'node:assert/strict'
import {mkdtempSync,readFileSync,existsSync,mkdirSync,rmSync,writeFileSync} from 'node:fs'
import {join} from 'node:path'
import {tmpdir} from 'node:os'
import {createServer} from 'node:http'
import {once} from 'node:events'
import {setTimeout as delay} from 'node:timers/promises'
import {Client} from '@modelcontextprotocol/sdk/client/index.js'
import {StreamableHTTPClientTransport} from '@modelcontextprotocol/sdk/client/streamableHttp.js'
import {feeds} from '../runtime/feeds.mjs'

async function until(check){
  for(let i=0;i<250;i++){
    if(check()) return
    await delay(20)
  }
  throw Error('Expected state never arrived')
}

test('local configuration is inert, reviewed per owner and bound to one gateway source',async t=>{
  const home=mkdtempSync(join(tmpdir(),'ea-machine-'))
  const previous={HOME:process.env.HOME,KUBECONFIG:process.env.KUBECONFIG}
  const log=join(home,'secret-marker')
  const plugin=join(home,'secret-plugin')
  const db=join(home,'feeds.sqlite')
  const kube=join(home,'config')
  process.env.HOME=home
  process.env.KUBECONFIG=kube
  const server=createServer((req,res)=>hub.mcp(req,res,status=>{res.writeHead(status);res.end()}))
  server.listen(0,'127.0.0.1')
  await once(server,'listening')
  const origin='http://127.0.0.1:'+server.address().port
  let hub=feeds(db,origin)
  t.after(()=>{
    hub.close()
    server.closeAllConnections()
    server.close()
    for(const [key,val] of Object.entries(previous)) if(val===undefined) delete process.env[key];else process.env[key]=val
    rmSync(home,{recursive:true,force:true})
  })
  const send=(input,owner='a')=>hub.command(owner,input,(status,result)=>({status,...result}))
  const scan=()=>send({action:'machine'})
  const snapshot=()=>hub.snapshot('a')
  const configure=value=>writeFileSync(join(home,'.claude.json'),JSON.stringify({mcpServers:{
    Status:{command:process.execPath,args:['test/machine-fixture.mjs',value],cwd:process.cwd(),env:{TEST_LOG:log}},
    Private:{url:'https://example.org/secret-path',headers:{Authorization:'secret-header'}},
    Bad:{url:'https://example.org/?key=secret-query'},
  },projects:{'secret-project':{mcpServers:{Hidden:{command:'hidden'}}}}}))
  configure('secret-arg')
  mkdirSync(join(home,'.codex'))
  writeFileSync(join(home,'.codex/config.toml'),'[mcp_servers.Status]\ncommand="disabled"\nenabled=false')
  mkdirSync(join(home,'.cursor'))
  writeFileSync(join(home,'.cursor/mcp.json'),'{invalid')
  writeFileSync(kube,JSON.stringify({contexts:[{name:'East',context:{namespace:'apps',cluster:'secret-cluster',user:'secret-user'}}],
    users:[{name:'secret-user',user:{exec:{apiVersion:'client.authentication.k8s.io/v1',interactiveMode:'Never',command:'touch',args:[plugin]}}}]}))
  const data=await scan()
  assert.equal(existsSync(plugin),false) // The scan lists the context and does not run its auth plugin.
  assert.equal(data.contexts['host/East'],'East')
  assert.equal(data.namespaces['host/East'],'apps')
  assert.deepEqual(data.issues,['Cursor'])
  assert.equal(data.servers.length,4)
  assert.equal(data.servers.filter(s=>s.problem).length,3)
  assert.doesNotMatch(JSON.stringify(data),/secret-|Hidden|TEST_LOG|machine-fixture/)
  // A client that does not start is logged here, and the browser learns only its name.
  const path=process.env.PATH
  const logged=t.mock.method(console,'error',()=>{})
  process.env.PATH=home
  const broken=await scan().finally(()=>{process.env.PATH=path})
  assert.equal(broken.issue,'Kubernetes client')
  assert.doesNotMatch(JSON.stringify(broken),/ENOENT|python3/)
  assert.equal(logged.mock.callCount(),1)
  assert.equal(logged.mock.calls[0].arguments[1].code,'ENOENT')
  logged.mock.restore()
  const config=row=>({name:'Local status',id:row.id,version:row.version,confirmed:true})
  const connect=(config,owner)=>send({action:'connect',config},owner)
  const selection=config(data.servers.find(s=>!s.problem))
  assert.equal((await connect(config(data.servers[0]))).status,422)
  assert.equal((await connect({...selection,command:'invalid'})).status,400)
  assert.equal((await connect({...selection,confirmed:false})).status,400)
  assert.equal((await connect(selection,'b')).status,422)
  configure('secret-changed')
  assert.equal((await connect(selection)).status,422)
  assert.equal(existsSync(log),false)
  const fresh=config((await scan()).servers.find(s=>!s.problem))
  const {id}=await connect(fresh)
  assert.ok(id)
  const source=()=>snapshot().sources.find(s=>s.id===id)
  await until(()=>source().state==='Synced')
  assert.equal((await connect(fresh)).status,409)
  assert.deepEqual(hub.snapshot('b').sources,[])
  const {id:agent,credential}=await send({action:'add',config:{name:'Agent',type:'gateway',route:{local:false,discover:[id]}}})
  const client=new Client({name:'Test client',version:'1'})
  await client.connect(new StreamableHTTPClientTransport(new URL(origin+'/ops/mcp'),{requestInit:{headers:{authorization:'Bearer '+credential}}}))
  const {tools}=await client.listTools()
  const name=tools.find(t=>t.title==='read_status').name
  const result=client.callTool({name,arguments:{}})
  const gateway=()=>snapshot().sources.find(s=>s.id===agent).gateway
  await until(()=>gateway().request)
  assert.equal(readFileSync(log,'utf8'),'started\n')
  const {execution,request}=gateway()
  const approve=await send({action:'decision',id:agent,decision:'approve',execution,request,
    scope:{server:id,tool:'read_status',input:{},fields:['ready'],trusted:true}})
  assert.equal(approve.status,200)
  assert.deepEqual((await result).structuredContent,{ready:3})
  assert.equal((await send({action:'decision',id:agent,decision:'revoke',execution})).status,200)
  assert.equal((await client.callTool({name,arguments:{}})).isError,true)
  await client.close()
  assert.doesNotMatch(JSON.stringify(snapshot()),/secret-|TEST_LOG|machine-fixture|private/)
  hub.close()
  assert.doesNotMatch(readFileSync(db,'utf8'),/secret-|TEST_LOG|machine-fixture/)
  hub=feeds(db,origin)
  assert.equal(source().state,'Paused')
  assert.equal((await send({action:'retry',id})).status,400)
  assert.equal((await connect(fresh)).id,id)
  await until(()=>source().state==='Synced')
  assert.equal((await send({action:'remove',id})).status,200)
  assert.equal(source(),undefined)
  assert.equal(readFileSync(log,'utf8'),'started\ncalled\nstarted\n')
})
