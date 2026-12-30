import {McpServer} from '@modelcontextprotocol/sdk/server/mcp.js'
import {StdioServerTransport} from '@modelcontextprotocol/sdk/server/stdio.js'
import {appendFileSync,existsSync,writeFileSync} from 'node:fs'
import {setTimeout as delay} from 'node:timers/promises'

const record=event=>appendFileSync(process.env.TEST_LOG,event+'\n')
record('started')
writeFileSync(process.env.TEST_LOG+'.pid',String(process.pid))
const service=new McpServer({name:'Isolated listing',version:'1'})
service.registerTool('read_status',{annotations:{readOnlyHint:true}},async()=>{
  record('called')
  while(existsSync(process.env.TEST_LOG+'.hold')) await delay(5)
  return {content:[],structuredContent:{ready:3,other:'private'}}
})
await service.connect(new StdioServerTransport())
