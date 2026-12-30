import {test,expect} from '@playwright/test'
import {spawn} from 'node:child_process'
import {randomBytes} from 'node:crypto'
import {once} from 'node:events'
import {mkdtempSync,rmSync,writeFileSync} from 'node:fs'
import {createServer} from 'node:http'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {Server} from '@modelcontextprotocol/sdk/server/index.js'
import {StreamableHTTPServerTransport} from '@modelcontextprotocol/sdk/server/streamableHttp.js'
import {CallToolRequestSchema,ListToolsRequestSchema} from '@modelcontextprotocol/sdk/types.js'
import {Client} from '@modelcontextprotocol/sdk/client/index.js'
import {StreamableHTTPClientTransport} from '@modelcontextprotocol/sdk/client/streamableHttp.js'
import {hashOwnerKey} from '../runtime/principals.mjs'

test('verified owner sign-in binds workspaces, replacement owner stops a grant, and local mode shows its trust limit',async({page,browser})=>{
  test.setTimeout(90000)
  // 1. Local evaluation mode visibly declares its trust limit.
  await page.goto('http://127.0.0.1:3118/operations')
  await expect(page.locator('.dbLinks')).toContainText('Local evaluation · unverified loopback cookie')

  // 2. Verified mode with hashed owner keys via EA_OWNER_KEYS.
  const dir=mkdtempSync(join(tmpdir(),'ea-ops02-spec-'))
  const aliceKey='ea_owner_'+randomBytes(24).toString('hex')
  const carolKey='ea_owner_'+randomBytes(24).toString('hex')
  const keysFile=join(dir,'owners.json')
  writeFileSync(keysFile,JSON.stringify({owners:[
    {principal:'alice',keyHash:hashOwnerKey(aliceKey),workspaces:['ws-a']},
    {principal:'carol',keyHash:hashOwnerKey(carolKey),workspaces:['ws-a']},
  ]}))

  const origin='http://127.0.0.1:3124'
  let host,calls=0,client,ctx2
  const provider=createServer(async(req,res)=>{
    const service=new Server({name:'Counting test server',version:'1'},{capabilities:{tools:{}}})
    service.setRequestHandler(ListToolsRequestSchema,()=>({tools:[{name:'alpha',annotations:{readOnlyHint:true},
      inputSchema:{type:'object',properties:{}}}]}))
    service.setRequestHandler(CallToolRequestSchema,async()=>{
      calls++
      return {structuredContent:{status:'alpha ready'},content:[]}
    })
    const transport=new StreamableHTTPServerTransport({sessionIdGenerator:undefined,enableJsonResponse:true})
    res.on('close',()=>service.close())
    await service.connect(transport)
    await transport.handleRequest(req,res)
  }).listen(0,'127.0.0.1')
  try{
    await once(provider,'listening')
    host=spawn(process.execPath,['server.mjs'],{
      env:{...process.env,PORT:'3124',EA_OWNER_KEYS:keysFile},
      stdio:['ignore','pipe','inherit'],
    })
    for await(const line of host.stdout) if(line.toString().includes('Operations running at')) break

    await page.goto(origin+'/operations?view=live-graph')
    await expect(page.getByRole('heading',{name:'Owner sign in'})).toBeVisible()

    // Invalid key is refused.
    const signIn=page.getByRole('region',{name:'Owner sign in'})
    await signIn.getByLabel('Owner key').fill('ea_owner_'+'0'.repeat(48))
    await signIn.getByRole('button',{name:'Sign in'}).click()
    await expect(signIn.getByRole('alert')).toContainText('Invalid owner key')

    // Alice signs in cleanly; key is never stored in storage or URL.
    await signIn.getByLabel('Owner key').fill(aliceKey)
    await signIn.getByRole('button',{name:'Sign in'}).click()
    await expect(page.locator('.dbLinks')).toContainText('alice · ws-a')
    await expect(page.getByRole('button',{name:'Connect agent',exact:true})).toBeEnabled()
    expect(page.url()).not.toContain(aliceKey)

    const add=config=>page.evaluate(async config=>(await fetch('/ops/feeds',{method:'POST',
      headers:{'content-type':'application/json'},body:JSON.stringify({action:'add',config})})).json(),config)
    const {id}=await add({name:'Provider',type:'mcp',url:'http://127.0.0.1:'+provider.address().port+'/mcp'})
    await expect(page.locator('.netSources').getByRole('button',{name:'Provider'})).toContainText('Synced')
    const {credential}=await add({name:'Reader',type:'gateway',route:{local:false,discover:[id]}})
    client=new Client({name:'plain',version:'1'})
    await client.connect(new StreamableHTTPClientTransport(new URL(origin+'/ops/mcp'),
      {requestInit:{headers:{authorization:'Bearer '+credential}}}))
    const [{name}]=(await client.listTools()).tools.filter(tool=>tool.title==='alpha')
    const first=client.callTool({name,arguments:{}})
    const card=page.getByRole('article',{name:'Reader gateway'})
    await card.getByLabel('Allowed output fields',{exact:false}).fill('status')
    await card.getByRole('checkbox').check()
    await card.getByRole('button',{name:'Approve access'}).click()
    expect((await first).structuredContent).toEqual({status:'alpha ready'})
    expect(calls).toBe(1)

    // Authorized replacement owner Carol signs into ws-a in a separate browser context and stops the grant.
    ctx2=await browser.newContext()
    const carolPage=await ctx2.newPage()
    await carolPage.goto(origin+'/operations?view=live-graph')
    await carolPage.getByLabel('Owner key').fill(carolKey)
    await carolPage.getByRole('button',{name:'Sign in'}).click()
    await expect(carolPage.locator('.dbLinks')).toContainText('carol · ws-a')
    const carolCard=carolPage.getByRole('article',{name:'Reader gateway'})
    await expect(carolCard.locator('.gwGrant')).toContainText('Allowed')
    await carolCard.getByRole('button',{name:/End assignment/}).click()
    await expect(carolCard.locator('.gwGrant')).toHaveCount(0)
    expect((await client.callTool({name,arguments:{}})).isError).toBe(true)
    expect(calls).toBe(1)

    // Sign out returns Alice to Owner sign in.
    await page.getByRole('button',{name:'Sign out'}).click()
    await expect(page.getByRole('heading',{name:'Owner sign in'})).toBeVisible()
  }finally{
    await ctx2?.close()
    await client?.close()
    if(host&&host.exitCode===null&&host.signalCode===null){host.kill('SIGKILL');await once(host,'exit')}
    provider.closeAllConnections()
    provider.close()
    rmSync(dir,{recursive:true,force:true})
  }
})
