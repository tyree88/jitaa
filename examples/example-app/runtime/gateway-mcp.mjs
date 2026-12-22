// Private, host-only upstream. The gateway supplies every target field.
import {McpServer} from '@modelcontextprotocol/sdk/server/mcp.js'
import {StdioServerTransport} from '@modelcontextprotocol/sdk/server/stdio.js'
import {execFile} from 'node:child_process'
import {fileURLToPath} from 'node:url'
import {z} from 'zod'
import {checks} from './gateway-tools.mjs'

const provider=fileURLToPath(new URL('./gateway_cluster.py',import.meta.url))
const server=new McpServer({name:'Deployment observer',version:'1.0.0'})
const label=z.string().regex(/^[a-z0-9][a-z0-9.-]{0,252}$/)
for(const [tool,{kind}] of Object.entries(checks)){
  server.registerTool(tool,{
    annotations:{readOnlyHint:true,destructiveHint:false},
    inputSchema:{context:z.string().min(1).max(512),kind:z.literal(kind),namespace:label,name:label,uid:label},
  },async target=>{
    const data=await new Promise((resolve,reject)=>{
      const child=execFile('python3',['-B',provider],{timeout:14000,maxBuffer:8192},(error,stdout)=>
        error?reject(Error('Provider unavailable')):resolve(stdout))
      child.stdin.on('error',reject)
      child.stdin.end(JSON.stringify([tool,target]))
    })
    return {content:[{type:'text',text:data}],structuredContent:JSON.parse(data)}
  })
}
await server.connect(new StdioServerTransport())
