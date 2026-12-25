import {test,expect} from '@playwright/test'
import {execFileSync,spawn} from 'node:child_process'
import {createServer} from 'node:http'
import {once} from 'node:events'
import {mkdtempSync,readFileSync,rmSync,writeFileSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {delimiter,join} from 'node:path'
import {Server} from '@modelcontextprotocol/sdk/server/index.js'
import {StreamableHTTPServerTransport} from '@modelcontextprotocol/sdk/server/streamableHttp.js'
import {CallToolRequestSchema,ListToolsRequestSchema} from '@modelcontextprotocol/sdk/types.js'
import {Client} from '@modelcontextprotocol/sdk/client/index.js'
import {StreamableHTTPClientTransport} from '@modelcontextprotocol/sdk/client/streamableHttp.js'

// A real MCP provider on loopback with made-up data, and a plain MCP client as the worker, with an approval for each tool.
async function investigate(page,origin,tools,run){
  const calls=Object.fromEntries(tools.map(tool=>[tool,0]))
  let held
  const provider=createServer(async(req,res)=>{
    const service=new Server({name:'Counting test server',version:'1'},{capabilities:{tools:{}}})
    service.setRequestHandler(ListToolsRequestSchema,()=>({tools:Object.keys(calls).map(name=>({name,
      annotations:{readOnlyHint:true},inputSchema:{type:'object',properties:{}}}))}))
    service.setRequestHandler(CallToolRequestSchema,async({params:{name}})=>{
      calls[name]++
      await held?.promise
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
    const listed=(await client.listTools()).tools
    const read=title=>client.callTool({name:listed.find(tool=>tool.title===title).name,arguments:{}})
    const card=page.getByRole('article',{name:'Reader gateway'})
    for(const tool of tools){
      const reply=read(tool)
      await expect(card).toContainText('Requested '+tool)
      await card.getByLabel('Allowed output fields',{exact:false}).fill('status')
      await card.getByRole('checkbox').check()
      await card.getByRole('button',{name:'Approve access'}).click()
      expect((await reply).structuredContent).toEqual({status:tool+' ready'})
    }
    await expect(card.locator('.gwGrant')).toHaveCount(tools.length)
    await run({calls,card,read,end:tool=>card.getByRole('button',{name:'End assignment · '+tool+' · Provider'}),
      hold(){held=Promise.withResolvers();return held.resolve}})
  }finally{
    held?.resolve()
    await client.close()
    provider.closeAllConnections()
    provider.close()
  }
}

test('the owner ends one of two assignments from the keyboard, and the session keeps the other',async({page})=>{
  await investigate(page,'http://127.0.0.1:3118',['alpha','beta'],async({calls,card,read,end})=>{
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
    // What was released before stays released, and nothing says that it was recalled.
    await expect(card).toContainText('3 invoked · 3 released')
    await expect(page.locator('.netLog .gwEvent',{hasText:'Released'})).toHaveCount(3)
    await expect(page.locator('.netLog')).not.toContainText('Withheld')
    // The other control ends the whole execution, so beta stops too.
    await card.getByRole('button',{name:'End execution',exact:true}).click()
    await expect(card.locator('.gwGrant')).toHaveCount(0)
    expect(await read('beta').then(reply=>reply.isError,()=>true)).toBe(true)
    expect(calls).toEqual({alpha:1,beta:2})
  })
})

test('an end is not confirmed until the authority answers, and a lost reply is not shown as a success',async({page})=>{
  test.setTimeout(90000)
  const dir=mkdtempSync(join(tmpdir(),'ea-assignment-ui-')),pid=join(dir,'pid')
  const python=execFileSync('python3',['-c','import sys; print(sys.executable)'],{encoding:'utf8'}).trim()
  // The unchanged authority process. The test learns its number, to hold it still and to stop it.
  writeFileSync(join(dir,'python3'),`#!/bin/sh\ncase "$*" in *gateway_authority.py) echo $$ >"${pid}";; esac\nexec "${python}" "$@"\n`,{mode:0o700})
  const host=spawn(process.execPath,['server.mjs'],{env:{...process.env,PORT:'3123',PATH:dir+delimiter+process.env.PATH},
    stdio:['ignore','pipe','inherit']})
  let authority
  try{
    for await(const line of host.stdout) if(line.toString().includes('Operations running at')) break
    await investigate(page,'http://127.0.0.1:3123',['alpha','beta','gamma'],async({calls,card,read,end,hold})=>{
      authority=Number(readFileSync(pid,'utf8'))
      const log=page.locator('.netLog'),ended=log.locator('.gwEvent',{hasText:'Assignment ended'})
      const open=hold(),late=read('alpha')
      await expect.poll(()=>calls.alpha).toBe(2)
      process.kill(authority,'SIGSTOP')
      await end('alpha').click()
      await expect(card.locator('.gwGrant summary').first()).toContainText('End not confirmed')
      await expect(card.getByRole('button',{name:'Ending · alpha'})).toBeDisabled()
      expect((await late).isError).toBe(true) // The worker does not wait for the authority or the provider.
      await expect(ended).toHaveCount(0)
      process.kill(authority,'SIGCONT')
      await expect(ended).toHaveCount(1)
      await expect(card.locator('.gwGrant')).toHaveCount(2)
      open()
      await expect(log).toContainText('Withheld')
      await expect(card).toContainText('4 invoked · 3 released')

      // The command arrives and its reply does not. The card says so, and the event stream brings the outcome.
      await page.route('**/ops/feeds',async route=>{
        if(route.request().postDataJSON()?.decision!=='end') return route.continue()
        await route.fetch()
        return route.abort()
      })
      await end('beta').click()
      await expect(card.getByRole('alert')).toContainText('Decision unconfirmed')
      await expect(ended).toHaveCount(2)
      await expect(card.locator('.gwGrant')).toHaveCount(1)
      expect((await read('beta')).isError).toBe(true)
      await page.unroute('**/ops/feeds')

      // The authority is lost before it answers. Nobody saw that end, and nothing is left to read with.
      process.kill(authority,'SIGSTOP')
      await end('gamma').click()
      await expect(card.locator('.gwGrant summary')).toContainText('End not confirmed')
      process.kill(authority,'SIGKILL')
      await expect(log).toContainText('End unconfirmed')
      await expect(page.locator('.netSources').getByRole('button',{name:'Reader'})).toContainText('Unavailable')
      await expect(ended).toHaveCount(2)
      expect(await read('gamma').then(reply=>reply.isError,()=>true)).toBe(true)
      expect(calls).toEqual({alpha:2,beta:1,gamma:1})
    })
  }finally{
    try{process.kill(authority,'SIGCONT')}catch{} // Else it never sees the signal that stops it.
    if(host.exitCode===null){host.kill();await once(host,'exit')}
    rmSync(dir,{recursive:true})
  }
})
