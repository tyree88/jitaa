import {test,expect} from '@playwright/test'
import {createServer} from 'node:http'
import {once} from 'node:events'
import {Server} from '@modelcontextprotocol/sdk/server/index.js'
import {StreamableHTTPServerTransport} from '@modelcontextprotocol/sdk/server/streamableHttp.js'
import {CallToolRequestSchema,ListToolsRequestSchema} from '@modelcontextprotocol/sdk/types.js'
import {Client} from '@modelcontextprotocol/sdk/client/index.js'
import {StreamableHTTPClientTransport} from '@modelcontextprotocol/sdk/client/streamableHttp.js'

const origin='http://127.0.0.1:3118'

// A real MCP provider on loopback with made-up data, and a plain MCP client as the worker.
test('the owner ends one of two assignments from the keyboard, and the session keeps the other',async({page})=>{
  const calls={alpha:0,beta:0}
  const provider=createServer(async(req,res)=>{
    const service=new Server({name:'Counting test server',version:'1'},{capabilities:{tools:{}}})
    service.setRequestHandler(ListToolsRequestSchema,()=>({tools:Object.keys(calls).map(name=>({name,
      annotations:{readOnlyHint:true},inputSchema:{type:'object',properties:{}}}))}))
    service.setRequestHandler(CallToolRequestSchema,({params:{name}})=>{
      calls[name]++
      return {structuredContent:{status:name+' ready'},content:[]}
    })
    const transport=new StreamableHTTPServerTransport({sessionIdGenerator:undefined,enableJsonResponse:true})
    res.on('close',()=>service.close())
    await service.connect(transport)
    await transport.handleRequest(req,res)
  }).listen(0,'127.0.0.1')
  await once(provider,'listening')
  const client=new Client({name:'plain',version:'1'})
  try{
    await page.goto(origin+'/operations?view=live-graph')
    await expect(page.getByRole('button',{name:'Connect agent',exact:true})).toBeEnabled()
    const add=config=>page.evaluate(async config=>(await fetch('/ops/feeds',{method:'POST',
      headers:{'content-type':'application/json'},body:JSON.stringify({action:'add',config})})).json(),config)
    await add({name:'Provider',type:'mcp',url:'http://127.0.0.1:'+provider.address().port+'/mcp'})
    await expect(page.locator('.netSources')).toContainText('Synced')
    const {credential}=await add({name:'Reader',type:'gateway',route:{local:false}})
    await client.connect(new StreamableHTTPClientTransport(new URL(origin+'/ops/mcp'),
      {requestInit:{headers:{authorization:'Bearer '+credential}}}))
    const {tools}=await client.listTools()
    const read=title=>client.callTool({name:tools.find(tool=>tool.title===title).name,arguments:{}})
    const card=page.getByRole('article',{name:'Reader gateway'})
    for(const tool of ['alpha','beta']){
      const reply=read(tool)
      await expect(card).toContainText('Requested '+tool)
      await card.getByLabel('Allowed output fields',{exact:false}).fill('status')
      await card.getByRole('checkbox').check()
      await card.getByRole('button',{name:'Approve access'}).click()
      expect((await reply).structuredContent).toEqual({status:tool+' ready'})
    }
    const end=tool=>card.getByRole('button',{name:'End assignment · '+tool+' · Provider'})
    await expect(card.locator('.gwGrant')).toHaveCount(2)
    await card.locator('.gwGrant summary').first().focus()
    await page.keyboard.press('Tab')
    await expect(end('alpha')).toBeFocused()
    await page.keyboard.press('Enter')
    await expect(end('alpha')).toHaveCount(0)
    await expect(page.locator('.netLog')).toContainText('Assignment ended')
    await expect(end('beta')).toBeVisible()
    await expect(card.getByRole('alert')).toHaveCount(0)
    expect((await read('alpha')).isError).toBe(true)
    expect((await read('beta')).structuredContent).toEqual({status:'beta ready'})
    await expect(card).not.toContainText('Requested')
    expect(calls).toEqual({alpha:1,beta:2})
    // The other control ends the whole execution, so beta stops too.
    await card.getByRole('button',{name:'End execution',exact:true}).click()
    await expect(card.locator('.gwGrant')).toHaveCount(0)
    expect(await read('beta').then(reply=>reply.isError,()=>true)).toBe(true)
    expect(calls).toEqual({alpha:1,beta:2})
  }finally{
    await client.close()
    provider.closeAllConnections()
    provider.close()
  }
})
