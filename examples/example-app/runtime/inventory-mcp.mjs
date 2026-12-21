// This stdio server has one operation. No caller-provided selectors, status reads or commands.
import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js'
import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js'
import { listWorkloads } from './research.mjs'

const server = new McpServer({name:'Kubernetes inventory',version:'1.0.0'})
server.registerTool('list_workloads',{
  description:'List namespace, kind, name and UID from the configured local cluster.',
  inputSchema:{},annotations:{readOnlyHint:true,destructiveHint:false},
},async ()=>{
  const catalog = await listWorkloads()
  return {content:[{type:'text',text:JSON.stringify(catalog)}],structuredContent:catalog}
})
await server.connect(new StdioServerTransport())
