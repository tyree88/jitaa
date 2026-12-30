import {test,expect} from '@playwright/test'
import {spawn} from 'node:child_process'
import {once} from 'node:events'
import {createServer} from 'node:http'
import {Server} from '@modelcontextprotocol/sdk/server/index.js'
import {StreamableHTTPServerTransport} from '@modelcontextprotocol/sdk/server/streamableHttp.js'
import {CallToolRequestSchema,ListToolsRequestSchema} from '@modelcontextprotocol/sdk/types.js'
import {Client} from '@modelcontextprotocol/sdk/client/index.js'
import {StreamableHTTPClientTransport} from '@modelcontextprotocol/sdk/client/streamableHttp.js'

// The application as a person starts it, killed during a provider call and started again. On this port it keeps no file.
// The history that a stored file keeps is checked in restart.test.mjs.
test('a page whose host was replaced shows no access, an open outcome and the way back',async({page})=>{
  test.setTimeout(90000)
  const origin='http://127.0.0.1:3123',held=Promise.withResolvers()
  let host,calls=0,client
  async function start(){
    host=spawn(process.execPath,['server.mjs'],{env:{...process.env,PORT:'3123'},stdio:['ignore','pipe','inherit']})
    for await(const line of host.stdout) if(line.toString().includes('Operations running at')) break
  }
  async function kill(){
    if(host.exitCode===null&&host.signalCode===null){host.kill('SIGKILL');await once(host,'exit')}
  }
  const provider=createServer(async(req,res)=>{
    const service=new Server({name:'Counting test server',version:'1'},{capabilities:{tools:{}}})
    service.setRequestHandler(ListToolsRequestSchema,()=>({tools:[{name:'alpha',annotations:{readOnlyHint:true},
      inputSchema:{type:'object',properties:{}}}]}))
    service.setRequestHandler(CallToolRequestSchema,async()=>{
      calls++
      await held.promise
      return {structuredContent:{status:'alpha ready'},content:[]}
    })
    const transport=new StreamableHTTPServerTransport({sessionIdGenerator:undefined,enableJsonResponse:true})
    res.on('close',()=>service.close())
    await service.connect(transport)
    await transport.handleRequest(req,res)
  }).listen(0,'127.0.0.1')
  try{
    await once(provider,'listening')
    await start()
    await page.goto(origin+'/operations?view=live-graph')
    await expect(page.getByRole('button',{name:'Connect agent',exact:true})).toBeEnabled()
    const add=config=>page.evaluate(async config=>(await fetch('/ops/feeds',{method:'POST',
      headers:{'content-type':'application/json'},body:JSON.stringify({action:'add',config})})).json(),config)
    const {id}=await add({name:'Provider',type:'mcp',url:'http://127.0.0.1:'+provider.address().port+'/mcp'})
    await expect(page.locator('.netSources').getByRole('button',{name:'Provider'})).toContainText('Synced')
    const {credential}=await add({name:'Reader',type:'gateway',route:{local:false,discover:[id]}})
    client=new Client({name:'plain',version:'1'})
    await client.connect(new StreamableHTTPClientTransport(new URL(origin+'/ops/mcp'),
      {requestInit:{headers:{authorization:'Bearer '+credential}}}))
    const [{name}]=(await client.listTools()).tools.filter(tool=>tool.title==='alpha')
    const read=client.callTool({name,arguments:{}}).then(()=>'answered',()=>'lost')
    const card=page.getByRole('article',{name:'Reader gateway'})
    await card.getByLabel('Allowed output fields',{exact:false}).fill('status')
    await card.getByRole('checkbox').check()
    await card.getByRole('button',{name:'Approve access'}).click()
    await expect.poll(()=>calls).toBe(1)
    await expect(card.locator('.gwGrant')).toContainText('Allowed')
    await page.locator('.netCall').click()

    await kill()
    expect(await read).toBe('lost')
    // Nothing is allowed for this page, and the call says that its outcome has to be looked up.
    await expect(card.locator('.gwGrant')).toContainText('Not known since')
    await expect(card.locator('.gwGrant')).not.toContainText('Allowed')
    await expect(page.locator('.netCalls')).toContainText('No outcome')
    await expect(page.locator('.netCalls')).toContainText('The provider may have got this call. Check there before you repeat it.')
    // The new host does not know this session, so the page does not say that it connects again by itself.
    await start()
    const alert=page.getByRole('alert').filter({hasText:'Source stream'})
    await expect(alert).toHaveText('Source stream closed. Showing previous data. Reload the page to connect to the host again.',{timeout:20000})
    held.resolve()
    await page.reload()
    await expect(page.getByRole('button',{name:'Connect agent',exact:true})).toBeEnabled()
    await expect(alert).toHaveCount(0)
    await expect(card).toHaveCount(0)
    await expect(client.callTool({name,arguments:{}})).rejects.toMatchObject({code:403})
    expect(calls).toBe(1)
  }finally{
    held.resolve()
    await client?.close()
    await kill()
    provider.closeAllConnections()
    provider.close()
  }
})
