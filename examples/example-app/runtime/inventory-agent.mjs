import { fileURLToPath } from 'node:url'
import { AgentCard, Message } from '@a2a-js/sdk'
import { AgentEvent, DefaultRequestHandler, InMemoryTaskStore, JsonRpcTransportHandler, ServerCallContext } from '@a2a-js/sdk/server'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'

const entry = fileURLToPath(new URL('./inventory-mcp.mjs',import.meta.url))
export const cardPath = '/.well-known/agent-card.json'
const rpcPath = '/ops/a2a'
const operation = 'list_workloads'

async function readCatalog() {
  const client = new Client({name:'Inventory agent',version:'1.0.0'})
  const started = Date.now()
  try {
    await client.connect(new StdioClientTransport({command:process.execPath,args:[entry],stderr:'ignore'}))
    const {tools} = await client.listTools()
    const tool = tools.find(t=>t.name===operation)
    if (!tool?.annotations?.readOnlyHint) throw new Error('Expected read-only inventory tool')
    const invoked = Date.now()
    const result = await client.callTool({name:operation,arguments:{}},undefined,{timeout:16500})
    if (result.isError || !Array.isArray(result.structuredContent?.items)) throw new Error('Inventory unavailable')
    const {name,version} = client.getServerVersion()
    return {...result.structuredContent,mcp:{name,version,tool:tool.name,started,invoked,returned:Date.now()}}
  } finally { await client.close() }
}

// A2A is a transport for public catalog metadata only. The owner approval and
// provider checks for protected projections remain in the Python supervisors.
export function inventoryAgent(origin) {
  const card = AgentCard.fromJSON({
    name:'Cluster inventory', version:'1.0.0', description:'Discover local workload identities through MCP.',
    supportedInterfaces:[{url:origin+rpcPath,protocolBinding:'JSONRPC',protocolVersion:'1.0'}],
    capabilities:{},defaultInputModes:['text/plain'],defaultOutputModes:['application/json'],
    skills:[{id:operation,name:'List workloads',description:'Return Kubernetes workload identities only.',tags:['kubernetes']}],
    securitySchemes:{host:{httpAuthSecurityScheme:{scheme:'Bearer'}}},securityRequirements:[{schemes:{host:{}}}],
  })
  const tickets = new Set()
  const executor = {
    async execute(ctx,bus) {
      const parts=ctx.userMessage.parts
      if (parts.length!==1 || parts[0].content?.$case!=='text' || parts[0].content.value!==operation)
        throw new Error('Unsupported operation')
      let data
      try { data=await readCatalog() }
      catch { data={error:'inventory unavailable'} }
      bus.publish(AgentEvent.message(Message.fromJSON({messageId:crypto.randomUUID(),contextId:ctx.contextId,
        role:'ROLE_AGENT',parts:[{data}]})))
      bus.finished()
    },
  }
  const handler = new JsonRpcTransportHandler(new DefaultRequestHandler(card,new InMemoryTaskStore(),executor))
  async function handle(req,reply) {
    if(req.url===cardPath && req.method==='GET') return reply(200,AgentCard.toJSON(card))
    if(req.url!==rpcPath || req.method!=='POST' || !tickets.delete(req.headers.authorization)) return reply(403)
    let text=''
    for await(const part of req) {
      text+=part
      if(text.length>1024) return reply(413)
    }
    const input=JSON.parse(text)
    if(input.method!=='SendMessage') return reply(400)
    return reply(200,await handler.handle(input,new ServerCallContext({requestedVersion:'1.0'})))
  }
  async function discover(){
    const started=Date.now()
    const signal=AbortSignal.timeout(20000)
    const info=await fetch(origin+cardPath,{redirect:'error',signal}).then(r=>r.json())
    const route=info.supportedInterfaces.find(i=>i.protocolBinding==='JSONRPC' && i.protocolVersion==='1.0')
    if(route?.url!==origin+rpcPath || !info.skills.some(skill=>skill.id===operation))
      throw new Error('Unexpected inventory agent')
    // A single host call, bound to this listener. Never give this ticket to the browser.
    const authorization='Bearer '+crypto.randomUUID()
    tickets.add(authorization)
    try {
      const id=crypto.randomUUID()
      const response=await fetch(route.url,{method:'POST',redirect:'error',signal,
        headers:{authorization,'content-type':'application/json','A2A-Version':'1.0'},
        body:JSON.stringify({jsonrpc:'2.0',id,method:'SendMessage',params:{
          message:{role:'ROLE_USER',messageId:id,parts:[{text:operation}]},
        }}),
      })
      const body=await response.json()
      const message=body.result?.message
      const data=message?.parts[0]?.data
      if(!response.ok || body.id!==id || !Array.isArray(data?.items)) throw new Error('Inventory unavailable')
      return {...data,a2a:{name:info.name,version:info.version,protocol:route.protocolVersion,
        skill:operation,id,reply:message.messageId,context:message.contextId,started,returned:Date.now()}}
    } finally { tickets.delete(authorization) }
  }
  return {handle,discover}
}
