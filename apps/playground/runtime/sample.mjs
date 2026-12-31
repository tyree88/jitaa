import {spawn} from 'node:child_process'
import {fileURLToPath} from 'node:url'
import {McpServer} from '@modelcontextprotocol/sdk/server/mcp.js'
import {StreamableHTTPServerTransport} from '@modelcontextprotocol/sdk/server/streamableHttp.js'
import {z} from 'zod'

// A made-up order tool and an agent that reads it, so that a new user can approve, watch and end access without a tool
// or a model of their own. Both take the same path as real ones. Nothing here can approve.
export const samplePath='/ops/sample'

export async function sampleTool(req,res,reply){
  if(req.method!=='POST') return reply(405)
  const server=new McpServer({name:'Sample orders',version:'1'})
  server.registerTool('order_status',{description:'Status of one made-up order',annotations:{readOnlyHint:true},
    outputSchema:{status:z.string(),email:z.string()}},
  async()=>({structuredContent:{status:'packed',email:'customer@example.com'},content:[]}))
  const transport=new StreamableHTTPServerTransport({sessionIdGenerator:undefined,enableJsonResponse:true})
  res.on('close',()=>server.close())
  await server.connect(transport)
  return transport.handleRequest(req,res)
}

export function sampleAgent(origin,credential){
  return spawn('python3',['-B',fileURLToPath(new URL('./sample_agent.py',import.meta.url))],{stdio:'ignore',env:{
    PATH:process.env.PATH,PYTHONPATH:fileURLToPath(new URL('../../../sdk/python',import.meta.url)),
    EA_MCP_GATEWAY:origin+'/ops/mcp',EA_MCP_KEY:credential}})
}
