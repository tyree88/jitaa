import {test} from 'node:test'
import assert from 'node:assert/strict'
import {createServer} from 'node:http'
import {once} from 'node:events'
import {McpServer} from '@modelcontextprotocol/sdk/server/mcp.js'
import {StreamableHTTPServerTransport} from '@modelcontextprotocol/sdk/server/streamableHttp.js'
import {playground} from '../server/api.mjs'
import {configured,readSource,runtimes,directory} from '../server/sources.mjs'

async function local(t) {
  const server=createServer()
  server.listen(0,'127.0.0.1')
  await once(server,'listening')
  t.after(()=>{server.closeAllConnections();server.close()})
  return [server,'http://127.0.0.1:'+server.address().port]
}

test('the operations host serves a public card but only accepts configured source IDs and host A2A calls',async t=>{
  const [server,origin]=await local(t)
  const api=playground(origin,undefined,'/ops')
  server.on('request',api.handle)
  t.after(()=>api.close())
  const info=await readSource('a2a',{EA_A2A_CARD_URL:origin+'/.well-known/agent-card.json'})
  assert.equal(info.rows[0].detail,'list_workloads')
  assert.deepEqual(await directory({type:'a2a',url:origin+'/.well-known/agent-card.json'},new AbortController().signal),info)
  const post=(path,cookie='',input={})=>fetch(origin+'/ops/'+path,{method:'POST',
    headers:{cookie,origin,'content-type':'application/json'},body:JSON.stringify(input)})
  const cookie=(await post('session')).headers.get('set-cookie').split(';')[0]
  assert.equal((await post('a2a',cookie)).status,403)
  assert.equal((await post('start',cookie)).status,404)
  assert.equal((await post('sources','',{source:'config'})).status,403)
  assert.equal((await post('sources',cookie,{source:'mcp',url:origin})).status,400)
  assert.equal((await post('sources',cookie,{source:'other'})).status,400)
  assert.deepEqual(configured({}),{mcp:false,a2a:false,agentcore:false})
  assert.deepEqual(await (await post('sources',cookie,{source:'config'})).json(),configured())
  await assert.rejects(readSource('agentcore',{}))
  await assert.rejects(readSource('a2a',{EA_A2A_CARD_URL:origin+'/?token=forbidden'}))
})

test('Streamable HTTP discovery reads a real MCP tool listing without invoking a tool',async t=>{
  const [server,origin]=await local(t)
  let calls=0
  server.on('request',async (req,res)=>{
    const transport=new StreamableHTTPServerTransport({sessionIdGenerator:undefined,enableJsonResponse:true})
    const service=new McpServer({name:'test inventory',version:'1.0.0'})
    service.registerTool('count',{inputSchema:{}},async ()=>{calls++;return {content:[]}})
    res.on('close',()=>service.close())
    await service.connect(transport)
    await transport.handleRequest(req,res)
  })
  const result=await readSource('mcp',{EA_MCP_URL:origin+'/mcp'})
  assert.equal(result.name,'test inventory')
  assert.deepEqual(await directory({type:'mcp',url:origin+'/mcp'},new AbortController().signal),result)
  assert.deepEqual(result.rows,[{name:'count',detail:'Access unspecified'}])
  assert.equal(calls,0)
})

test('an MCP server without a version is listed, and one with too long a version is refused',async t=>{
  const [server,origin]=await local(t)
  let version=''
  server.on('request',async (req,res)=>{
    const transport=new StreamableHTTPServerTransport({sessionIdGenerator:undefined,enableJsonResponse:true})
    const service=new McpServer({name:'test inventory',version})
    service.registerTool('count',{inputSchema:{}},async ()=>({content:[]}))
    res.on('close',()=>service.close())
    await service.connect(transport)
    await transport.handleRequest(req,res)
  })
  const list=()=>directory({type:'mcp',url:origin+'/mcp'},new AbortController().signal)
  assert.deepEqual((await list()).rows,[{name:'count',detail:'Access unspecified'}])
  version='1'.repeat(257)
  await assert.rejects(list(),/Invalid name/)
})

test('AgentCore inventory follows continuation tokens and only projects runtime identity and state',async ()=>{
  const tokens=[]
  const client={send:async command=>{
    assert.equal(command.constructor.name,'ListAgentRuntimesCommand')
    tokens.push(command.input.nextToken)
    return {nextToken:tokens.length===1?'next':undefined,agentRuntimes:[{
      agentRuntimeName:'runtime',agentRuntimeId:String(tokens.length),status:'READY',description:'unreleased',
    }]}
  }}
  const result=await runtimes(client,'us-east-1')
  assert.deepEqual(tokens,[undefined,'next'])
  assert.equal(result.rows.length,2)
  assert.equal(result.rows[1].detail,'READY · 2')
  assert.ok(!JSON.stringify(result).includes('unreleased'))
})

test('a failed sync preserves the last sample and same-name replacement reports both UIDs',async ()=>{
  const {recordSync}=await import('../features/connections/sync.mjs')
  const snapshot=uid=>({items:[{name:'checkout',uid}],a2a:{id:uid,started:20,returned:58},observedAt:40})
  const first=recordSync({history:[]},snapshot('one'),null)
  assert.equal(first.history[0].duration,38)
  assert.equal(first.history[0].added.length,0)
  const stale=recordSync(first,null,null,62)
  assert.equal(stale.error,true)
  assert.deepEqual(stale.catalog,first.catalog)
  const next=recordSync(stale,snapshot('two'),null)
  assert.equal(next.error,false)
  assert.equal(next.history[0].added[0].uid,'two')
  assert.equal(next.history[0].removed[0].uid,'one')
})
