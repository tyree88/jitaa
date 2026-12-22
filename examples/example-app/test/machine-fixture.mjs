import {McpServer} from '@modelcontextprotocol/sdk/server/mcp.js'
import {StdioServerTransport} from '@modelcontextprotocol/sdk/server/stdio.js'
import {appendFileSync} from 'node:fs'

const record=event=>appendFileSync(process.env.TEST_LOG,event+'\n')
record('started')
const service=new McpServer({name:'Isolated listing',version:'1'})
service.registerTool('read_status',{annotations:{readOnlyHint:true}},async()=>{
  record('called')
  return {content:[],structuredContent:{ready:3,other:'private'}}
})
await service.connect(new StdioServerTransport())
