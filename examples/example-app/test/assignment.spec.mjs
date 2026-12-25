import {test,expect} from '@playwright/test'
import {execFileSync,spawn} from 'node:child_process'
import {createHash,randomUUID} from 'node:crypto'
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
  let held
  const providers=[]
  async function serve(tools){
    const calls=Object.fromEntries(tools.map(tool=>[tool,0]))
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
    providers.push(provider)
    await once(provider,'listening')
    return {calls,url:'http://127.0.0.1:'+provider.address().port+'/mcp'}
  }
  const client=new Client({name:'plain',version:'1'})
  try{
    await page.goto(origin+'/operations?view=live-graph')
    await expect(page.getByRole('button',{name:'Connect agent',exact:true})).toBeEnabled()
    const add=config=>page.evaluate(async config=>(await fetch('/ops/feeds',{method:'POST',
      headers:{'content-type':'application/json'},body:JSON.stringify({action:'add',config})})).json(),config)
    async function connect(name,tools){
      const {calls,url}=await serve(tools)
      await add({name,type:'mcp',url})
      await expect(page.locator('.netSources').getByRole('button',{name})).toContainText('Synced')
      return calls
    }
    const calls=await connect('Provider',tools)
    const {credential}=await add({name:'Reader',type:'gateway',route:{local:false}})
    await client.connect(new StreamableHTTPClientTransport(new URL(origin+'/ops/mcp'),
      {requestInit:{headers:{authorization:'Bearer '+credential}}}))
    let listed
    const read=title=>client.callTool({name:listed.find(tool=>tool.title===title).name,arguments:{}})
    const card=page.getByRole('article',{name:'Reader gateway'})
    async function approve(tool){
      const reply=read(tool)
      await expect(card).toContainText('Requested '+tool)
      await card.getByLabel('Allowed output fields',{exact:false}).fill('status')
      await card.getByRole('checkbox').check()
      await card.getByRole('button',{name:'Approve access'}).click()
      expect((await reply).structuredContent).toEqual({status:tool+' ready'})
    }
    const list=async()=>{listed=(await client.listTools()).tools}
    await list()
    for(const tool of tools) await approve(tool)
    await expect(card.locator('.gwGrant')).toHaveCount(tools.length)
    await run({calls,card,read,add,connect,list,approve,end:tool=>card.getByRole('button',{name:'End assignment · '+tool+' · Provider'}),
      hold(){held=Promise.withResolvers();return held.resolve}})
  }finally{
    held?.resolve()
    await client.close()
    for(const provider of providers){
      provider.closeAllConnections()
      provider.close()
    }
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

test('the owner sees which reads a disconnect ends, and only those end',async({page})=>{
  await investigate(page,'http://127.0.0.1:3118',['alpha','beta'],async({calls,card,read,connect,list,approve})=>{
    const second=await connect('Second',['gamma','delta'])
    await list()
    await approve('gamma')
    await page.goto('http://127.0.0.1:3118/operations?view=connections')
    const waiting=read('delta')
    await expect(card).toContainText('Requested delta')
    const rows=page.locator('.netSource')
    await rows.filter({hasText:'Provider'}).getByRole('button',{name:'Disconnect'}).click()
    const dialog=page.getByRole('dialog',{name:'Source settings'})
    await expect(dialog).toContainText('Ends 2 reads in 1 execution. Each execution keeps its session and its reads on other sources.')
    await expect(dialog.getByRole('listitem')).toHaveText([/^Reader · Provider · alpha · .* · Allowed$/,/^Reader · Provider · beta · .* · Allowed$/])
    await dialog.getByRole('button',{name:'Cancel'}).click()
    await rows.filter({hasText:'Reader'}).getByRole('button',{name:'Disconnect'}).click()
    await expect(dialog).toContainText('Ends this execution with 4 reads. Other executions go on.')
    await dialog.getByRole('button',{name:'Cancel'}).click()
    await rows.filter({hasText:'Second'}).getByRole('button',{name:'Disconnect'}).click()
    await expect(dialog.getByRole('listitem')).toHaveText([/^Reader · Second · gamma · .* · Allowed$/,/^Reader · Second · delta · .* · Waiting for approval$/])
    await dialog.getByRole('button',{name:'Disconnect source'}).click()
    await expect(dialog).toHaveCount(0)
    expect((await waiting).isError).toBe(true)
    await expect(card.locator('.gwGrant')).toHaveCount(2)
    await expect(card).not.toContainText('Requested')
    expect((await read('gamma')).isError).toBe(true)
    expect((await read('alpha')).structuredContent).toEqual({status:'alpha ready'})
    expect([calls,second]).toEqual([{alpha:2,beta:1},{gamma:1,delta:0}])
    // Only a disconnect may say that a source is gone. The text is checked here, the reply in assignment.test.mjs.
    await page.route('**/ops/feeds',route=>['add','remove'].includes(route.request().postDataJSON()?.action)?
      route.fulfill({status:503,json:{}}):route.continue())
    await page.getByRole('button',{name:'Connect source',exact:true}).click()
    await dialog.getByLabel('Source type').selectOption('mcp')
    await dialog.getByLabel('Connection name').fill('Third')
    await dialog.getByLabel('MCP endpoint URL').fill('http://127.0.0.1:9/mcp')
    await dialog.getByRole('button',{name:'Connect',exact:true}).click()
    await expect(dialog.getByRole('alert')).toHaveText('Connection update failed. Check the host and reload to reconnect.')
    await dialog.getByRole('button',{name:'Cancel'}).click()
    await rows.filter({hasText:'Provider'}).getByRole('button',{name:'Disconnect'}).click()
    await dialog.getByRole('button',{name:'Disconnect source'}).click()
    await expect(dialog.getByRole('alert')).toContainText('The engine did not confirm the end.')
  })
})

test('each connection says what can be seen and stopped there, and shows no control that does nothing',async({page})=>{
  await investigate(page,'http://127.0.0.1:3118',['alpha'],async({card,add,end})=>{
    await add({name:'Card',type:'a2a',url:'http://127.0.0.1:3118/.well-known/agent-card.json'})
    // The host has no such profile, so the listing fails before any request to AWS.
    await add({name:'Runtimes',type:'aws',profile:'no-such-profile-'+randomUUID(),region:'us-east-1'})
    const {token}=await add({name:'Traces',type:'agent'})
    const route='Ends only Reader → gateway → Provider · alpha · ',aside='A direct call with the agent’s own access is not affected.'
    await expect(card.locator('.gwGrant')).toContainText(route)
    await expect(card).toContainText(aside)
    await expect(end('alpha')).toHaveAccessibleDescription(new RegExp('^'+route+'.*'+aside))
    await expect(card.getByRole('button',{name:'End execution'})).toHaveAccessibleDescription(new RegExp(aside))

    await page.goto('http://127.0.0.1:3118/operations?view=connections')
    const row=name=>page.locator('.netSource').filter({has:page.getByText(name,{exact:true})})
    const nothing='Nothing to approve or end. No call goes through the gateway on this connection.'
    const unknown='No reports received, activity unknown'
    for(const [name,...said] of [['Provider','Mediated reads',/Last data \d\d:/,unknown,aside],['Reader','Mediated',aside],
      ['Card','Directory only',/Last data \d\d:/,unknown,nothing],
      ['Runtimes','Directory only · Proved with a fixture only','Listing failed',unknown,nothing],['Traces','Reported only',unknown,nothing]]){
      for(const text of said) await expect(row(name)).toContainText(text)
    }
    await expect(row('Traces')).not.toContainText(/\b0\b/)
    // A report changes when something was last heard, and adds no control.
    const now=Date.now()+'000000'
    const reply=await page.request.post('http://127.0.0.1:3118/ops/v1/traces',{headers:{authorization:'Bearer '+token},
      data:{resourceSpans:[{scopeSpans:[{spans:[{traceId:'1'.repeat(32),spanId:'1'.repeat(16),startTimeUnixNano:now,endTimeUnixNano:now,
        attributes:[['gen_ai.agent.name','Reader'],['gen_ai.tool.name','alpha']].map(([key,stringValue])=>({key,value:{stringValue}}))}]}]}]}})
    expect(reply.status()).toBe(200)
    await expect(row('Traces')).toContainText(/Last report \d\d:/)
    for(const [name,buttons] of [['Card',['Trace key','Disconnect']],['Runtimes',['Retry','Trace key','Disconnect']],['Traces',['Trace key','Disconnect']]]){
      await expect(row(name).getByRole('button')).toHaveText(buttons)
    }
    await expect(page.getByRole('button',{name:/^(Approve|Deny|End|Revoke)/})).toHaveText(['End execution','End assignment · alpha'])
    const dialog=page.getByRole('dialog',{name:'Source settings'})
    for(const [name,text] of [['Card',nothing],['Traces',nothing],['Provider',aside]]){
      await row(name).getByRole('button',{name:'Disconnect'}).click()
      await expect(dialog).toContainText(text)
      await dialog.getByRole('button',{name:'Cancel'}).click()
    }
    for(const width of [1440,390]){
      await page.setViewportSize({width,height:900})
      expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
    }

    await page.goto('http://127.0.0.1:3118/operations?view=live-graph')
    const chip=name=>page.locator('.netSources').getByRole('button',{name:new RegExp('^'+name)})
    await expect(chip('Card')).toContainText('Directory only')
    await expect(chip('Traces')).toContainText('Reported only')
    await chip('Traces').click()
    await expect(page.locator('.netReach')).toContainText(nothing)
    await page.locator('.netLog button').filter({hasText:'Reader'}).click()
    await expect(page.locator('.netInspector')).toContainText('The report proves no permission, gateway decision or delivery.')
    await expect(page.locator('.netInspector').getByRole('button')).toHaveText(['Follow trace'])
    await chip('Reader').click()
    await expect(page.locator('.netReach')).toContainText('Each read can be approved, denied and ended')
    for(const width of [390,1440]){
      await page.setViewportSize({width,height:900})
      // The line above the assignments is a line of text, not a column of letters.
      expect((await page.getByText('Last confirmed by the engine and live state').boundingBox()).height).toBeLessThan(80)
      expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
    }
    await card.getByRole('button',{name:'End execution'}).click()
    await expect(page.locator('.netReach')).toContainText('Nothing to approve or end. This execution is over.')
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

test('the page hides the task text, shows the gap and exports the record of the view',async({page})=>{
  test.setTimeout(90000)
  const dir=mkdtempSync(join(tmpdir(),'ea-record-ui-')),stop=join(dir,'stop')
  // A made-up model that never loads, so the local agent keeps its real task and reads nothing.
  const weights='no model',modelId=createHash('sha256').update(weights).digest('hex')
  writeFileSync(join(dir,'made-up.gguf'),weights)
  writeFileSync(join(dir,'llama-server'),`#!/bin/sh\nwhile [ ! -e "${stop}" ]; do sleep 0.2; done\nexit 1\n`,{mode:0o700})
  writeFileSync(join(dir,'models.json'),JSON.stringify([{name:'Made up',path:join(dir,'made-up.gguf'),sha256:modelId}]))
  const host=spawn(process.execPath,['server.mjs'],{env:{...process.env,PORT:'3123',PATH:dir+delimiter+process.env.PATH,
    EA_GATEWAY_MODELS:join(dir,'models.json')},stdio:['ignore','pipe','inherit']})
  try{
    for await(const line of host.stdout) if(line.toString().includes('Operations running at')) break
    await investigate(page,'http://127.0.0.1:3123',['alpha'],async({calls,card,read})=>{
      const save=async()=>{
        const [file]=await Promise.all([page.waitForEvent('download'),page.getByRole('button',{name:'Export JSON'}).click()])
        expect(file.suggestedFilename()).toMatch(/^live-graph-.*\.json$/)
        return readFileSync(await file.path(),'utf8')
      }
      const task='Check task-'+randomUUID(),body=page.locator('body')
      await page.evaluate(async config=>fetch('/ops/feeds',{method:'POST',headers:{'content-type':'application/json'},
        body:JSON.stringify({action:'add',config})}),{name:'Local',type:'gateway',route:{local:true,modelId,task}})
      const local=page.getByRole('article',{name:'Local gateway'})
      await expect(local).toContainText('Loading model')
      await expect(body).not.toContainText(task)
      await local.getByRole('button',{name:'Show task and input values'}).click()
      await expect(local).toContainText(task)
      expect(await save()).not.toContain(task) // Also while the owner reads it
      await local.getByRole('button',{name:'Hide task and input values'}).click()
      await expect(body).not.toContainText(task)
      await expect(page.getByText('Gap · ')).toHaveCount(0)

      // 19 more reads are allowed, and every other call is refused.
      for(let n=0;n<140;n++) await read('alpha')
      expect(calls).toEqual({alpha:20})
      await expect(card).toContainText('20 invoked · 20 released')
      await expect(page.getByText('Gap · ')).toContainText(/Reader · \d+ events/)
      await page.getByText('Last confirmed by the engine and live state').click()
      await expect(page.getByLabel('Gateway access')).toContainText(/Last confirmed approve at .* · Live state Allowed/)
      const text=await save(),file=JSON.parse(text)
      expect(text).not.toContain(task)
      const reader=file.sources.find(s=>s.name==='Reader')
      expect(reader.dropped.events).toBeGreaterThan(0)
      expect(reader.dropped.decisions).toBe(0)
      expect([file.stream,file.paused,file.filtered]).toEqual(['Connected',false,false])
      expect(file.assignments.map(a=>[a.confirmed.phase,a.live])).toEqual([['approve','Allowed']])
      // The feed lost the oldest rows of the gateway, and the history of the engine still has all 20 releases.
      const releases=file.calls.filter(c=>c.phases.some(p=>p.kind==='Engine'&&p.operation==='release'))
      expect(releases).toHaveLength(20)
      expect(releases[0]).toMatchObject({outcome:'unknown',incomplete:true})
      expect(releases[0].receipt).toBeUndefined()

      // The export is the record of the view.
      await page.getByLabel('Evidence type').selectOption('Engine')
      const part=JSON.parse(await save())
      expect(part.filtered).toBe(true)
      expect([...new Set(part.rows.map(row=>row.kind))]).toEqual(['Engine'])
      writeFileSync(stop,'')
      await expect(page.locator('.netSources').getByRole('button',{name:'Local'})).toContainText('Unavailable')
    })
  }finally{
    writeFileSync(stop,'')
    if(host.exitCode===null){host.kill();await once(host,'exit')}
    rmSync(dir,{recursive:true})
  }
})
