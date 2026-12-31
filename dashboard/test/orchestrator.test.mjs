// The files in examples/orchestrator as a user starts them: one lead, two helpers with a key of their own.
import {test} from 'node:test'
import assert from 'node:assert/strict'
import {spawn,spawnSync} from 'node:child_process'
import {createServer} from 'node:http'
import {once} from 'node:events'
import {fileURLToPath} from 'node:url'
import {McpServer} from '@modelcontextprotocol/sdk/server/mcp.js'
import {StreamableHTTPServerTransport} from '@modelcontextprotocol/sdk/server/streamableHttp.js'
import {z} from 'zod'
import {feeds} from '../server/feeds.mjs'
import {until} from './until.mjs'

const folder=fileURLToPath(new URL('../../examples/orchestrator',import.meta.url)),sdk=fileURLToPath(new URL('../../sdk/python',import.meta.url))
const python=process.env.EPHEMERAL_ENGINE!=='rust'&&'Only the Rust engine has delegation.'
const langgraph=python||spawnSync('python3',['-c','import langchain.agents']).status!==0&&'LangChain is not installed.'

// The model says what a real one should: read, start both helpers, then share with both at once.
const scripted=`
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langgraph_lead import run

class Model(GenericFakeChatModel):
    def bind_tools(self, tools, **_):
        return self

def turns():
    call = lambda n, name, **args: {"id": n, "name": name, "args": args}
    yield AIMessage("", tool_calls=[call("1", "order_status")])
    yield AIMessage("", tool_calls=[call("2", "start", job="stock"), call("3", "start", job="refunds")])
    yield AIMessage("", tool_calls=[call(p, "share_order", helper_id=p) for p in ids])
    yield AIMessage("Done")

import langgraph_lead
ids, start = [], langgraph_lead.start_helper
def noted(lead, job):
    helper, process = start(lead, job)
    ids.append(process)
    return helper, process
langgraph_lead.start_helper = noted
print("lead", run(Model(messages=turns()), "Check the order."), flush=True)
`

for(const [name,skip,args] of [['Python',python,['lead.py']],['LangGraph',langgraph,['-c',scripted]]])
test(`the ${name} lead passes its read on, one helper ends alone, and the end of the lead ends the other`,{skip,timeout:60000},async t=>{
  let hub,calls=0
  const server=createServer(async(req,res)=>{
    if(req.url==='/ops/mcp') return hub.mcp(req,res,(status,data)=>{res.writeHead(status);res.end(data&&JSON.stringify(data))})
    const mcp=new McpServer({name:'Orders',version:'1'})
    mcp.registerTool('order_status',{annotations:{readOnlyHint:true},outputSchema:{status:z.string(),email:z.string()}},
      ()=>{calls++;return {structuredContent:{status:'packed',email:'x@example.com'},content:[]}})
    const transport=new StreamableHTTPServerTransport({sessionIdGenerator:undefined,enableJsonResponse:true})
    res.on('close',()=>mcp.close())
    await mcp.connect(transport)
    return transport.handleRequest(req,res)
  }).listen(0,'127.0.0.1')
  await once(server,'listening')
  const origin='http://127.0.0.1:'+server.address().port
  hub=feeds(':memory:',origin)
  t.after(()=>{hub.close();server.closeAllConnections();server.close()})
  const send=input=>hub.command('a',input,(status,data)=>({status,...data}))
  const sources=()=>hub.snapshot('a').sources,runs=app=>sources().filter(s=>s.app===app)
  const {id:tool}=await send({action:'add',config:{type:'mcp',name:'Orders',url:origin+'/orders'}})
  await until('tools',()=>sources().find(s=>s.id===tool).state==='Synced')
  const app=(name,discover)=>send({action:'add',config:{type:'app',name,discover}})
  const lead=await app('Lead',[tool]),helpers=await app('Helpers',[tool])

  let output=''
  const program=spawn('python3',['-B','-u',...args],{cwd:folder,stdio:['ignore','pipe','pipe'],
    env:{PATH:process.env.PATH,PYTHONPATH:sdk+':'+folder,EA_MCP_GATEWAY:origin+'/ops/mcp',EA_MCP_KEY:lead.token,HELPER_KEY:helpers.token}})
  t.after(()=>program.kill())
  for(const stream of [program.stdout,program.stderr]) stream.on('data',part=>output+=part)
  const times=text=>output.split(text).length-1
  const running=(what,ready)=>until(what,()=>{assert.equal(program.exitCode,null,output);return ready()})
  await running('request',()=>runs(lead.id)[0]?.state==='Needs approval')
  const [run]=runs(lead.id),{execution,request,remote}=run.gateway
  assert.equal((await send({action:'decision',decision:'approve',id:run.id,execution,request,
    scope:{server:remote.server,tool:remote.tool,input:{},fields:['status'],trusted:true}})).status,200)
  await running('helpers',()=>runs(helpers.id).length===2)
  const recipients=runs(helpers.id).map(s=>s.gateway.execution),[{assignment}]=runs(lead.id)[0].gateway.grants
  assert.equal((await send({action:'decision',decision:'delegate',id:run.id,execution,assignment,recipients,grants:2,reads:30,seconds:120})).status,200)

  const read=job=>job+" {'status': 'packed'}\n"
  await running('both read',()=>output.includes(read('stock'))&&output.includes(read('refunds')))
  const stock=runs(helpers.id).find(s=>s.about.purpose==='stock')
  assert.equal((await send({action:'decision',decision:'end',id:stock.id,execution:stock.gateway.execution,assignment:stock.gateway.grants[0].assignment})).status,200)
  const ended=times(read('stock')),others=times(read('refunds'))
  await running('the end reaches stock, and refunds reads on',()=>output.includes('stock has no access')&&times(read('refunds'))>others+1)
  assert.ok(times(read('stock'))<=ended+1,output)

  // The end of the lead takes along what it passed on, and nothing calls the tool after it.
  assert.equal((await send({action:'decision',decision:'revoke',id:run.id,execution})).status,200)
  const last=calls
  await once(program,'exit')
  assert.equal(program.exitCode,0,output)
  assert.match(output,/refunds has no access/)
  assert.equal(calls,last)
  assert.doesNotMatch(output,/example\.com/)
})
