import {test,expect} from '@playwright/test'
import {execFileSync,spawn} from 'node:child_process'
import {createHash,randomUUID} from 'node:crypto'
import {createServer,request} from 'node:http'
import {once} from 'node:events'
import {mkdtempSync,readFileSync,rmSync,writeFileSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {delimiter,join} from 'node:path'
import {Server} from '@modelcontextprotocol/sdk/server/index.js'
import {StreamableHTTPServerTransport} from '@modelcontextprotocol/sdk/server/streamableHttp.js'
import {CallToolRequestSchema,ListToolsRequestSchema} from '@modelcontextprotocol/sdk/types.js'
import {Client} from '@modelcontextprotocol/sdk/client/index.js'
import {StreamableHTTPClientTransport} from '@modelcontextprotocol/sdk/client/streamableHttp.js'

// A real MCP provider on loopback with made-up data and its own log, and a plain MCP client as the worker, with an approval
// for each tool. More workers can join. The owner lets each worker find the providers, which are all there before the first.
async function investigate(page,origin,tools,run,more={}){
  let held
  const providers=[],clients=[],added=[],log=[],discover=[],others={}
  async function serve(tools){
    const calls=Object.fromEntries(tools.map(tool=>[tool,0]))
    const provider=createServer(async(req,res)=>{
      const service=new Server({name:'Counting test server',version:'1'},{capabilities:{tools:{}}})
      service.setRequestHandler(ListToolsRequestSchema,()=>({tools:Object.keys(calls).map(name=>({name,
        annotations:{readOnlyHint:true},inputSchema:{type:'object',properties:{}}}))}))
      service.setRequestHandler(CallToolRequestSchema,async({params:{name}})=>{
        calls[name]++
        log.push({tool:name,at:Date.now()})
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
  try{
    await page.goto(origin+'/operations?view=live-graph')
    await expect(page.getByRole('button',{name:'Connect agent',exact:true})).toBeEnabled()
    async function add(config){
      const source=await page.evaluate(async config=>(await fetch('/ops/feeds',{method:'POST',
        headers:{'content-type':'application/json'},body:JSON.stringify({action:'add',config})})).json(),config)
      added.push(source.id)
      return source
    }
    async function connect(name,tools){
      const {calls,url}=await serve(tools)
      discover.push((await add({name,type:'mcp',url})).id)
      await expect(page.locator('.netSources').getByRole('button',{name})).toContainText('Synced')
      return calls
    }
    const calls=await connect('Provider',tools)
    for(const name in more) others[name]=await connect(name,more[name])
    async function join(name){
      const {id,credential}=await add({name,type:'gateway',route:{local:false,discover}})
      const client=new Client({name:'plain',version:'1'})
      clients.push(client)
      await client.connect(new StreamableHTTPClientTransport(new URL(origin+'/ops/mcp'),
        {requestInit:{headers:{authorization:'Bearer '+credential}}}))
      let listed
      const read=title=>client.callTool({name:listed.find(tool=>tool.title===title).name,arguments:{}})
      const card=page.getByRole('article',{name:name+' gateway'})
      async function fill(tool){
        await expect(card).toContainText('Requested '+tool)
        await card.getByLabel('Allowed output fields',{exact:false}).fill('status')
        await card.getByRole('checkbox').check()
      }
      async function approve(tool){
        const reply=read(tool)
        await fill(tool)
        await card.getByRole('button',{name:'Approve access'}).click()
        expect((await reply).structuredContent).toEqual({status:tool+' ready'})
      }
      const list=async()=>{listed=(await client.listTools()).tools}
      await list()
      return {id,card,client,read,fill,approve,list,end:tool=>card.getByRole('button',{name:'End assignment · '+tool+' · Provider'})}
    }
    const reader=await join('Reader')
    for(const tool of tools) await reader.approve(tool)
    await expect(reader.card.locator('.gwGrant')).toHaveCount(tools.length)
    await run({...reader,calls,others,log,add,join,hold(){held=Promise.withResolvers();return held.resolve}})
  }finally{
    held?.resolve()
    for(const client of clients) await client.close()
    // The tests share one host, which holds a limited number of connections.
    for(const id of added) await page.request.post(origin+'/ops/feeds',{headers:{origin},data:{action:'remove',id}}).catch(()=>{})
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
  await investigate(page,'http://127.0.0.1:3118',['alpha','beta'],async({calls,card,read,others,list,approve})=>{
    const second=others.Second
    await list()
    await approve('gamma')
    await page.goto('http://127.0.0.1:3118/operations?view=connections')
    await page.getByText(/^Access of each agent/).click()
    const waiting=read('delta')
    await expect(card).toContainText('Requested delta')
    await expect(card).toContainText('End execution ends alpha of Reader, beta of Reader, gamma of Reader, delta of Reader (waiting).')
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
    const sent=()=>page.waitForRequest(r=>r.url().endsWith('/ops/feeds')&&r.postDataJSON()?.action==='add').then(r=>r.postDataJSON().config)
    const third={type:'mcp',name:'Third',url:'http://127.0.0.1:9/mcp'},submit=dialog.getByRole('button',{name:'Connect',exact:true})
    expect((await Promise.all([sent(),submit.click()]))[0]).toEqual(third)
    await expect(dialog.getByRole('alert')).toHaveText('Connection update failed. Check the host and reload to reconnect.')
    await dialog.getByRole('checkbox',{name:'Only a supervised execution can read here'}).check()
    expect((await Promise.all([sent(),submit.click()]))[0]).toEqual({...third,verified:true})
    await dialog.getByRole('button',{name:'Cancel'}).click()
    await rows.filter({hasText:'Provider'}).getByRole('button',{name:'Disconnect'}).click()
    await dialog.getByRole('button',{name:'Disconnect source'}).click()
    await expect(dialog.getByRole('alert')).toContainText('The engine did not confirm the end.')
  },{Second:['gamma','delta']})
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
    for(const [name,...said] of [['Provider','Mediated reads',/Last data \d\d:/,unknown,aside],['Reader','Mediated · Session only',aside],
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
      await expect(row(name).locator('.opButtons').getByRole('button')).toHaveText(buttons)
    }
    await page.getByText(/^Access of each agent/).click()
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
      await expect(card.locator('.gwGrant summary').first()).toContainText('End not confirmed')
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
        body:JSON.stringify({action:'add',config})}),{name:'Local',type:'gateway',route:{local:true,discover:[],modelId,task}})
      const local=page.getByRole('article',{name:'Local gateway'})
      await expect(local).toContainText('Loading model')
      await expect(local).toContainText('Local · Made up · Supervised')
      await expect(card).toContainText('External agent · Session only')
      await expect(body).not.toContainText(task)
      await local.getByRole('button',{name:'Show task and input values'}).click()
      await expect(local).toContainText(task)
      const saved=await save()
      expect(saved).not.toContain(task) // Also while the owner reads it
      expect(JSON.parse(saved).sources.map(s=>s.label)).toEqual(['Mediated reads','Mediated · Session only','Mediated · Supervised'])
      await local.getByRole('button',{name:'Hide task and input values'}).click()
      await expect(body).not.toContainText(task)
      await expect(page.getByText('Gap · ')).toHaveCount(0)

      // 19 more reads are allowed, and every other call is refused.
      for(let n=0;n<140;n++) await read('alpha')
      expect(calls).toEqual({alpha:20})
      await expect(card).toContainText('20 invoked · 20 released')
      await expect(page.getByText('Gap · ')).toContainText(/Reader · \d+ events/)
      await page.getByText('Last confirmed by the engine and live state').click()
      await expect(page.getByLabel('Gateway access')).toContainText(/Last confirmed approve at .* · Live state No calls left/)
      await expect(card.locator('.gwGrant summary').filter({hasText:'Provider · alpha'})).toContainText('No calls left')
      const text=await save(),file=JSON.parse(text)
      expect(text).not.toContain(task)
      const reader=file.sources.find(s=>s.name==='Reader')
      expect(reader.dropped.events).toBeGreaterThan(0)
      expect(reader.dropped.decisions).toBe(0)
      expect([file.stream,file.paused,file.filtered]).toEqual(['Connected',false,false])
      expect(file.assignments.map(a=>[a.confirmed.phase,a.live])).toEqual([['approve','No calls left']])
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

// What the host says now, and a command from another tab of the same owner.
const host=page=>page.evaluate(()=>new Promise(resolve=>{
  const stream=new EventSource('/ops/feeds')
  stream.onmessage=({data})=>{stream.close();resolve(JSON.parse(data))}
}))
const source=async(page,id)=>(await host(page)).sources.find(s=>s.id===id)
const command=(page,body)=>page.evaluate(async body=>(await fetch('/ops/feeds',{method:'POST',
  headers:{'content-type':'application/json'},body:JSON.stringify(body)})).status,body)
async function saved(page){
  const [file]=await Promise.all([page.waitForEvent('download'),page.getByRole('button',{name:'Export JSON'}).click()])
  return JSON.parse(readFileSync(await file.path(),'utf8'))
}
const chip=(page,name)=>page.locator('.netSources').getByRole('button',{name:new RegExp('^'+name)})
const panel=(page,name)=>page.getByRole('navigation',{name:/Investigation tools|Workspace/}).getByRole('button',{name,exact:true})
const origin='http://127.0.0.1:3118'

test('one selection of an agent, a connection or a call holds on every panel, after a reload and after a reconnect',async({page})=>{
  test.setTimeout(90000)
  await investigate(page,origin,['alpha'],async({id,card,approve,others,list,join,log})=>{
    const other=others.Other
    await list()
    await approve('gamma')
    const second=await join('Second')
    await second.approve('alpha')
    const rows=page.locator('.netLog button')
    const shown=async()=>new Set(await page.locator('.netLog button span:first-of-type').allInnerTexts())

    // An agent
    await chip(page,'Reader').click()
    await page.reload()
    await expect(chip(page,'Reader')).toHaveAttribute('aria-pressed','true')
    await chip(page,'Reader').click()
    await expect(chip(page,'Reader')).toHaveAttribute('aria-pressed','false')
    await card.getByRole('button',{name:'Select Reader'}).click()
    const url=new RegExp('[?&]source='+id+'(&|$)')
    await expect(page).toHaveURL(url)
    const selection=page.getByLabel('Selection',{exact:true})
    async function agent(){
      await expect(page).toHaveURL(url)
      await expect(selection).toContainText('Reader')
      await expect(card).toHaveAttribute('aria-current','true')
      await expect(second.card).toBeVisible() // Another agent stays within reach.
      await expect(second.card).not.toHaveAttribute('aria-current','true')
    }
    await agent()
    await expect(chip(page,'Reader')).toHaveAttribute('aria-pressed','true')
    expect(await shown()).toEqual(new Set(['Reader']))
    const assigned=page.locator('.gwAssigned')
    for(const [name,part,count] of [['Access map','.netActor',1],['Requests','.gwAccess',2],['Workers','.gwAccess',2],
      ['Assignments','.gwAssigned',2],['Decisions','.netCall',2],['Replay','.netCall',2],['Live graph','.netCall',2]]){
      await panel(page,name).click()
      await expect(page.getByRole('heading',{level:1})).toHaveText(name)
      await agent()
      await expect(page.locator(part)).toHaveCount(count)
      await expect(page.locator(part).last()).toBeVisible()
      // A filter is only where it has rows to filter.
      await expect(page.getByLabel('Search events')).toHaveCount(['Requests','Workers','Assignments'].includes(name)?0:1)
      await page.reload()
      await expect(page.getByRole('heading',{level:1})).toHaveText(name)
      await agent()
      await expect(page.locator(part)).toHaveCount(count)
    }
    await panel(page,'Connections').click()
    await panel(page,'Resources').click()
    await panel(page,'Live graph').click()
    await agent()
    await page.goBack()
    await page.goBack()
    await page.goBack()
    await agent()

    // What the records prove about the agent, each with its record. Its two reads end together only with its execution.
    await panel(page,'Assignments').click()
    const facts=page.getByLabel('Access facts'),fact=text=>facts.locator('.gwFact').filter({hasText:text})
    await facts.locator('summary').click()
    await expect(fact('Reader can use this through the gateway now: ')).toContainText(/alpha on Provider \([0-9a-f]{8}\) of Reader, gamma on Other/)
    await expect(fact('The owner approved alpha on Provider')).toContainText(/Engine record \d+/)
    await expect(fact('Reader has 19 calls left on alpha on Provider')).toContainText(/Engine record \d+/)
    await expect(fact('did or changed at the provider is not known').first()).toContainText('No record')
    await expect(facts).not.toContainText('Second')
    await expect(facts.locator('.gwAdvice')).toHaveText(/^Narrowest end of all this access\. Ending Reader, or disconnecting it, stops alpha .* of Reader, gamma .* of Reader$/)

    // A connection, with the calls of both agents and the records of the engine that name no connection
    await panel(page,'Live graph').click()
    await chip(page,'Provider').click()
    await expect(selection).toContainText('Provider')
    await panel(page,'Assignments').click()
    await expect(fact('These can use Provider through the gateway now: ')).toContainText(/of Reader, .* of Second/)
    await expect(facts.locator('.gwAdvice')).toHaveCount(0) // Its own Disconnect says what it ends.
    await panel(page,'Live graph').click()
    await expect(page.locator('.netCall')).toHaveCount(2)
    await expect(assigned).toHaveCount(2)
    const engine=rows.filter({hasText:/^\d.*(Reader|Second)\s*(approve|invoke|release)/s})
    await expect(engine).toHaveCount(6)
    await expect(page.locator('.netLog')).not.toContainText('gamma')
    await page.getByLabel('Evidence type').selectOption('Engine')
    await panel(page,'Decisions').click()
    await expect(page.getByLabel('Evidence type')).toHaveValue('Engine')
    await panel(page,'Live graph').click()
    await page.getByLabel('Evidence type').selectOption('')

    // One call, compared with the export, the engine and the log of the provider
    await page.locator('.netCall').filter({hasText:'Reader'}).click()
    const steps=page.locator('.netSteps li')
    await expect(steps.filter({hasText:'Engine'})).toHaveText([/approve/,/invoke/,/release/])
    await expect(steps.filter({hasText:'Gateway'})).toHaveText([/Requested/,/Waiting for approval/,/Approving/,/Approved/,/Invoked/,/Released/])
    await expect(steps.filter({hasText:'Provider answered'})).toHaveCount(1)
    await page.reload()
    await expect(steps).toHaveCount(10)
    const file=await saved(page)
    expect(file.calls).toHaveLength(1)
    const [followed]=file.calls
    expect(page.url()).toContain('call='+followed.call)
    expect([followed.source,followed.tool,followed.outcome,followed.receipt]).toEqual([id,'alpha','Released','unknown'])
    const {decisions}=await host(page)
    expect(decisions.filter(row=>row.call===followed.call).map(row=>row.operation).sort()).toEqual(['invoke','release'])
    const phase=name=>followed.phases.find(p=>p.operation===name).at
    const between=log.filter(row=>row.at>=phase('Invoked')&&row.at<=phase('Provider answered'))
    expect(between.map(row=>row.tool)).toEqual(['alpha'])
    expect(log.map(row=>row.tool)).toEqual(['alpha','gamma','alpha'])
    expect(other).toEqual({gamma:1})

    // The connection of the page to the host is cut, another tab ends the read, and the page comes back with the same selection and the live state.
    const grant=(await source(page,id)).gateway,assignment=grant.grants.find(g=>g.tool==='alpha').assignment
    const relay=createServer((req,res)=>req.pipe(request(origin+req.url,{method:req.method,headers:{...req.headers,host:new URL(origin).host,origin}},
      reply=>{res.writeHead(reply.statusCode,reply.headers);reply.pipe(res)}).on('error',()=>res.destroy())))
    relay.listen(0,'127.0.0.1')
    await once(relay,'listening')
    const {port}=relay.address()
    await page.goto(page.url().replace(origin,'http://127.0.0.1:'+port))
    await expect(steps).toHaveCount(10)
    relay.close()
    relay.closeAllConnections()
    await expect(page.locator('main')).toContainText('Disconnected')
    // The page has old data, so it claims no present access.
    await expect(card.locator('.gwGrant').first()).toContainText(/Not known since [\d:.]+ UTC/)
    await expect(page.getByLabel('Gateway access')).not.toContainText('Allowed')
    await expect(page.locator('.netSources').getByRole('button',{name:'Reader'})).toContainText('Last known Active')
    await expect(page.locator('.netLineage')).toContainText(/Authority nowNot known since/)
    // The confirmation of a disconnect claims no more than the card.
    await panel(page,'Connections').click()
    for(const name of ['Reader','Provider']){
      await page.locator('.netSource').filter({has:page.getByText(name,{exact:true})}).getByRole('button',{name:'Disconnect'}).click()
      const dialog=page.getByRole('dialog',{name:'Source settings'})
      await expect(dialog).toContainText('what is open then. That is not known now.')
      await expect(dialog.getByRole('listitem')).toHaveText([/Not known since [\d:.]+ UTC$/,/Not known since [\d:.]+ UTC$/])
      await dialog.getByRole('button',{name:'Cancel'}).click()
    }
    await panel(page,'Live graph').click()
    const reply=await page.request.post(origin+'/ops/feeds',{headers:{origin},data:{action:'decision',decision:'end',id,execution:grant.execution,assignment}})
    expect(reply.status()).toBe(200)
    await expect(card.locator('.gwGrant')).toHaveCount(2)
    relay.listen(port,'127.0.0.1')
    await expect(card.locator('.gwGrant')).toHaveCount(1,{timeout:15000})
    await expect(steps.filter({hasText:'Assignment ended'})).toHaveCount(1)
    expect(page.url()).toContain('call='+followed.call)
    await page.goto(page.url().replace('http://127.0.0.1:'+port,origin))
    relay.close()
    relay.closeAllConnections()

    // A selection that is gone selects nothing else, also not an agent with the same name.
    await selection.getByRole('button',{name:'All calls'}).click()
    await card.getByRole('button',{name:'Select Reader'}).click()
    expect(await command(page,{action:'remove',id})).toBe(200)
    await join('Reader')
    await expect(card).toBeVisible()
    await expect(selection).toContainText('is gone')
    await expect(card).not.toHaveAttribute('aria-current','true')
    await expect(rows).toHaveCount(0)
    await selection.getByRole('button',{name:'Clear selection'}).click()
    await expect(selection).toHaveCount(0)
    await expect(page).toHaveURL(origin+'/operations?view=live-graph')
    await expect(rows).not.toHaveCount(0)
  },{Other:['gamma']})
})

for(const width of [1440,390]) test('two agents wait at once and the owner approves one and ends the read of the other from the keyboard · '+width,async({page})=>{
  test.setTimeout(60000)
  await page.setViewportSize({width,height:900})
  await investigate(page,origin,['alpha','beta'],async({card,read,calls,end,join,hold})=>{
    const second=await join('Second')
    // Tab until the control has the focus, and see that the focus shows.
    async function reach(target){
      for(let n=0;n<150;n++){
        if(await target.evaluate(e=>e===document.activeElement)) break
        await page.keyboard.press('Tab')
      }
      await expect(target).toBeFocused()
      await expect(target).toBeInViewport()
      expect(await target.evaluate(e=>getComputedStyle(e).outlineStyle)).toBe('solid')
    }
    await expect(second.card).toContainText('No call yet')
    const asked=second.read('beta')
    await expect(second.card).toContainText('Needs approval')
    await expect(second.card).toContainText('Second · beta · Provider · Waiting for approval')
    await expect(second.card).toContainText('Second called beta on Provider. The first use of a read in an execution needs your approval. The agent gave no reason.')
    await expect(card).toContainText('No call in flight · Last Reader · beta · Provider · Released')
    await expect(card).not.toContainText('needs your approval')

    const open=hold(),late=read('alpha')
    await expect(card).toContainText('Now Reader · alpha · Provider · Invoked')
    await page.evaluate(()=>document.activeElement.blur())
    await reach(end('alpha'))
    await page.keyboard.press('Enter')
    expect((await late).isError).toBe(true)
    await expect(card.locator('.gwGrant')).toHaveCount(1)
    await expect(second.card).toContainText('Requested beta')
    // The focus stands where the ended read was, on a text and on no other control.
    await expect(page.locator(':focus')).toHaveText(/alpha · Provider · .* is over/)
    await page.keyboard.press('Enter')
    await expect(card.locator('.gwGrant')).toHaveCount(1)

    await reach(second.card.getByLabel('Allowed output fields',{exact:false}))
    await page.keyboard.type('status')
    await reach(second.card.getByRole('checkbox'))
    await page.keyboard.press('Space')
    await reach(second.card.getByRole('button',{name:'Approve access'}))
    await page.keyboard.press('Enter')
    await expect.poll(()=>calls.beta).toBe(2)
    open()
    expect((await asked).structuredContent).toEqual({status:'beta ready'})
    expect((await read('beta')).structuredContent).toEqual({status:'beta ready'})
    expect(calls).toEqual({alpha:2,beta:3})
    // The rest of the investigation, with the same keys
    await page.evaluate(()=>document.activeElement.blur())
    await reach(card.getByRole('button',{name:'Select Reader'}))
    await page.keyboard.press('Enter')
    await expect(page.getByLabel('Selection',{exact:true})).toContainText('Reader')
    const call=page.locator('.netCall').first()
    await reach(call)
    await page.keyboard.press('Enter')
    await expect(page.locator('.netSteps li')).not.toHaveCount(0)
    await reach(page.locator('.netLog button').first())
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
    await page.evaluate(()=>document.activeElement.blur())
    if(width<700){
      await reach(page.getByRole('button',{name:'Navigation'}))
      await page.keyboard.press('Enter')
    }
    await reach(panel(page,'Decisions'))
    await page.keyboard.press('Enter')
    await expect(page.getByRole('heading',{level:1})).toHaveText('Decisions')
    await expect(page.getByLabel('Selection',{exact:true})).toContainText('Reader')
    await expect(page.locator('.netSteps li')).not.toHaveCount(0)
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
    await page.evaluate(()=>document.activeElement.blur())
    await reach(second.card.getByRole('button',{name:'End execution'}))
    await page.keyboard.press('Enter')
    await expect(second.card).toHaveCount(0)
    await expect(page.locator(':focus')).toHaveText(/Second · .* is over/)
    await expect(card.locator('.gwGrant')).toHaveCount(1)
  })
})

test('a disconnect names every read and allowance that ends with it, also of another agent, and ends only those',async({page})=>{
  test.skip(process.env.EPHEMERAL_ENGINE!=='rust','Only the Rust engine has delegation.')
  test.setTimeout(60000)
  await investigate(page,origin,['alpha','beta'],async({id,card,client,read,calls,others,join})=>{
    const helper=await join('Helper'),second=others.Second,other=await join('Other')
    for(const tool of ['alpha','gamma']) await other.approve(tool)
    const helperExecution=(await source(page,helper.id)).gateway.execution
    async function passOn(agent,tool){
      const {execution,grants}=(await source(page,agent.id)).gateway
      expect(await command(page,{action:'decision',decision:'delegate',id:agent.id,execution,recipients:[helperExecution],
        assignment:grants.find(g=>g.tool===tool).assignment,grants:1,reads:5,seconds:60})).toBe(200)
      const allowance=(await source(page,agent.id)).gateway.allowances.find(a=>a.tool===tool).assignment
      expect((await agent.client.callTool({name:'delegate_read',arguments:{allowance,worker:helperExecution,reads:3,seconds:30}})).isError).not.toBe(true)
    }
    for(const tool of ['alpha','beta']){
      await passOn({id,client},tool)
      expect((await helper.read(tool)).structuredContent).toEqual({status:tool+' ready'})
    }
    await page.goto(origin+'/operations?view=connections')
    await page.getByText(/^Access of each agent/).click()
    const dialog=page.getByRole('dialog',{name:'Source settings'}),rows=dialog.getByRole('listitem')
    const open=name=>page.locator('.netSource').filter({has:page.getByText(name,{exact:true})}).getByRole('button',{name:'Disconnect'}).click()
    const row=(name,tool,allowance='')=>new RegExp('^'+name+' · Provider · '+tool+' · .*'+(allowance&&' · Allowance to delegate')+' · Allowed$')
    const branch=[row('Reader','alpha'),row('Reader','beta'),row('Reader','alpha',true),row('Reader','beta',true),row('Helper','alpha'),row('Helper','beta')]

    // The first agent takes along what the second one got from it, and nothing of the third. Its card says the same.
    await open('Reader')
    await expect(dialog).toContainText('Ends this execution with 4 reads and 2 allowances. Other executions go on without the reads listed here.')
    await expect(rows).toHaveText(branch)
    await expect(card).toContainText('End execution ends alpha of Reader, beta of Reader, allowance of Reader, allowance of Reader, alpha of Helper, beta of Helper.')
    await dialog.getByRole('button',{name:'Cancel'}).click()

    // The connection takes the reads of all three along, and the allowances.
    await open('Provider')
    await expect(dialog).toContainText('Ends 5 reads and 2 allowances in 3 executions. Each execution keeps its session and its reads on other sources.')
    await expect(rows).toHaveText([...branch,row('Other','alpha')])
    await dialog.getByRole('button',{name:'Cancel'}).click()

    await open('Reader')
    await dialog.getByRole('button',{name:'Disconnect source'}).click()
    await expect(dialog).toHaveCount(0)
    await expect(card).toHaveCount(0)
    await expect(helper.card.locator('.gwGrant')).toHaveCount(0)
    const before={...calls}
    for(const tool of ['alpha','beta']) expect((await helper.read(tool)).isError).toBe(true)
    expect(calls).toEqual(before)
    for(const tool of ['alpha','gamma']) expect((await other.read(tool)).structuredContent).toEqual({status:tool+' ready'})
    expect([calls,second]).toEqual([{alpha:4,beta:2},{gamma:2}])
  },{Second:['gamma']})
})

test('the disconnect of a provider ends the allowances on it, as it says, and no read on another one',async({page})=>{
  test.skip(process.env.EPHEMERAL_ENGINE!=='rust','Only the Rust engine has delegation.')
  await investigate(page,origin,['alpha'],async({id,card,client,read,calls,others,join,list,approve})=>{
    const second=others.Second,helper=await join('Helper')
    await list()
    await approve('gamma')
    const {execution,grants}=(await source(page,id)).gateway,to=(await source(page,helper.id)).gateway.execution
    for(const g of grants) expect(await command(page,{action:'decision',decision:'delegate',id,execution,recipients:[to],
      assignment:g.assignment,grants:1,reads:5,seconds:60})).toBe(200)
    for(const {assignment} of (await source(page,id)).gateway.allowances){
      expect((await client.callTool({name:'delegate_read',arguments:{allowance:assignment,worker:to,reads:3,seconds:30}})).isError).not.toBe(true)
    }
    await page.goto(origin+'/operations?view=connections')
    await page.getByText(/^Access of each agent/).click()
    await page.locator('.netSource').filter({has:page.getByText('Provider',{exact:true})}).getByRole('button',{name:'Disconnect'}).click()
    const dialog=page.getByRole('dialog',{name:'Source settings'})
    await expect(dialog).toContainText('Ends 2 reads and 1 allowance in 2 executions.')
    await expect(dialog.getByRole('listitem')).toHaveText([/^Reader · Provider · alpha · .* · Allowed$/,
      /^Reader · Provider · alpha · .* · Allowance to delegate · Allowed$/,/^Helper · Provider · alpha · .* · Allowed$/])
    await dialog.getByRole('button',{name:'Disconnect source'}).click()
    await expect(dialog).toHaveCount(0)
    await expect(card).toContainText('End execution ends gamma of Reader, allowance of Reader, gamma of Helper.')
    for(const one of [read,helper.read]){
      expect((await one('alpha')).isError).toBe(true)
      expect((await one('gamma')).structuredContent).toEqual({status:'gamma ready'})
    }
    expect([calls,second]).toEqual([{alpha:1},{gamma:3}])
  },{Second:['gamma']})
})

for(const width of [1440,390]) test('the owner lets one agent pass a read on, follows the call to the provider and ends the branch from the keyboard · '+width,async({page})=>{
  test.setTimeout(60000)
  await page.setViewportSize({width,height:900})
  await investigate(page,origin,['alpha'],async({id,card,client,read,calls,join,hold})=>{
    const helper=await join('Helper'),other=await join('Other')
    await other.approve('alpha')
    async function press(target,key='Enter'){
      for(let n=0;n<200;n++){
        if(await target.evaluate(e=>e===document.activeElement)) break
        await page.keyboard.press('Tab')
      }
      await expect(target).toBeFocused()
      await expect(target).toBeInViewport()
      expect(await target.evaluate(e=>getComputedStyle(e).outlineStyle)).toBe('solid')
      await page.keyboard.press(key)
    }
    const lineage=page.locator('.netLineage'),pass=card.getByText('Let Reader pass on')
    const own=async()=>(await source(page,id)).gateway
    if(process.env.EPHEMERAL_ENGINE!=='rust'){
      await expect(card).toContainText('This engine has no tasks and no delegation. Install the Rust engine and start the dashboard with EPHEMERAL_ENGINE=rust for both. End execution ends alpha of Reader.')
      await expect(pass).toHaveCount(0)
      await press(page.locator('.netCall').filter({hasText:'Reader'}))
      await expect(lineage).toContainText('TaskThis engine has no tasks and no delegation')
      await expect(lineage).toContainText('Allowance aboveNone. The owner approved this itself.')
      expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
      return
    }
    await press(pass)
    await press(card.getByRole('checkbox',{name:'Helper'}),'Space')
    await press(card.getByRole('button',{name:'Allow delegation'}))
    await expect(card.getByRole('button',{name:'Delegation allowed'})).toBeFocused()
    const stop=card.getByRole('button',{name:'End allowance · alpha · Reader'})
    const branch=card.locator('.gwGrant').filter({hasText:'Allowance '})
    await expect(branch).toContainText('Ends this allowance. No grant is open below it. An own read of Reader is not affected.')
    const [allowance]=(await own()).allowances,{execution}=(await source(page,helper.id)).gateway
    expect([allowance.recipients,allowance.grants,allowance.reads]).toEqual([[execution],1,5])

    // The first agent asks with a call of its own, and the other one reads without a prompt.
    const asked=await client.callTool({name:'delegate_read',arguments:{allowance:allowance.assignment,worker:execution,reads:3,seconds:60}})
    const {grant}=asked.structuredContent
    expect((await helper.read('alpha')).structuredContent).toEqual({status:'alpha ready'})
    expect(calls).toEqual({alpha:3})
    await expect(branch).toContainText('Ends this allowance and below it alpha of Helper. An own read of Reader is not affected.')
    const {engineTask}=await own()
    await expect(card).toContainText('Task '+engineTask+'. End execution ends alpha of Reader, allowance of Reader, alpha of Helper.')

    await expect(helper.card).toContainText('Delegated by Reader')
    await expect(helper.card).toContainText('No task of its own yet. End execution ends alpha of Helper.')

    // From the attempt back to the task, as the records of the engine say it
    await press(page.locator('.netCall').filter({hasText:'Helper'}))
    const {decisions}=await host(page),given=decisions.find(row=>row.operation==='approve'&&row.assignment===grant)
    expect([given.task,given.upstream,given.requester]).toEqual([engineTask,allowance.assignment,(await own()).execution])
    for(const text of ['AgentHelper · Execution '+execution,'Task'+given.task,'Allowance above'+given.upstream+' · Reader · allow at ',
      'Grant'+grant+' · approve at ','Asked for byReader','Authority nowAllowed until ']) await expect(lineage).toContainText(text)
    await expect(page.locator('.netSteps li')).toHaveText([/Engine · approve/,/Engine · delegate/,/Gateway · Delegated grant/,/Gateway · Requested/,
      /Engine · invoke/,/Gateway · Invoked/,/Provider answered/,/Engine · release/,/Gateway · Released/])
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)

    // The allowance ends while the provider has the next call.
    const open=hold(),late=helper.read('alpha')
    await expect.poll(()=>calls.alpha).toBe(4)
    await page.evaluate(()=>document.activeElement.blur())
    await press(stop)
    expect((await late).isError).toBe(true)
    open()
    await expect(page.locator(':focus')).toHaveText(/Delegation of alpha · Allowance .* is over/)
    await expect(helper.card.locator('.gwGrant')).toHaveCount(0)
    // The engine would refuse a second allowance for this read, so the page does not offer it.
    await expect(card.getByRole('button',{name:'Delegation is over'})).toBeDisabled()
    for(const one of [read,other.read]) expect((await one('alpha')).structuredContent).toEqual({status:'alpha ready'})
    expect((await helper.read('alpha')).isError).toBe(true)
    expect(calls).toEqual({alpha:6})
    await press(page.getByRole('button',{name:'All calls'}))
    const withheld=page.locator('.netCall').filter({hasText:'Withheld'})
    await press(withheld)
    await expect(page.locator('.netCalls')).toContainText('The provider got this call. The end of the access does not undo what it did.')
    await expect(lineage).toContainText('Grant'+grant+' · cancelled at ')
    await expect(lineage).toContainText('Authority nowNot allowed')
    const group=page.getByLabel('Task '+engineTask)
    await page.getByText('Last confirmed by the engine and live state').click()
    await expect(group.locator('.gwAssigned')).toHaveCount(2) // Of the selected agent, with the allowance above it
    await page.getByRole('button',{name:'Clear selection'}).click()
    await expect(group.locator('.gwAssigned')).toHaveCount(3)
    await expect(group.locator('[data-below=true]')).toContainText('Helper · Under allowance '+allowance.assignment+' · Asked for by Reader · Last confirmed cancelled')
    await expect(group).not.toContainText('Other')
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
  })
})

test('a focused control keeps its target when the request, the assignment or the agent behind it changes',async({page})=>{
  test.setTimeout(60000)
  await investigate(page,origin,['alpha','beta'],async({id,card,read,calls,list,join,end})=>{
    await list()
    const {execution,grants}=(await source(page,id)).gateway
    const old=body=>command(page,{action:'decision',id,execution,...body})

    // Another tab denies the request under the focus, and the next request comes up in the same place.
    const first=read('gamma')
    await expect(card).toContainText('Requested gamma')
    const {request}=(await source(page,id)).gateway
    const next=read('delta')
    await card.getByRole('button',{name:'Deny request'}).focus()
    expect(await old({decision:'deny',request})).toBe(200)
    expect((await first).isError).toBe(true)
    await expect(card).toContainText('Requested delta')
    await page.keyboard.press('Enter')
    await page.keyboard.press('Space')
    await page.waitForTimeout(300)
    let now=(await source(page,id)).gateway
    expect([now.state,now.requestedTool]).toEqual(['Needs approval','delta'])
    await expect(page.locator(':focus')).toHaveText(/gamma · Other · .* is over/)
    expect(await old({decision:'deny',request})).toBe(409)
    expect(await old({decision:'approve',request,scope:{server:now.remote.server,tool:'delta',input:{},fields:['status'],trusted:true}})).not.toBe(200)
    expect((await source(page,id)).gateway.requestedTool).toBe('delta')
    await card.getByRole('button',{name:'Deny request'}).click()
    expect((await next).isError).toBe(true)

    // Another tab ends the read under the focus.
    await end('alpha').focus()
    expect(await old({decision:'end',assignment:grants[0].assignment})).toBe(200)
    await expect(end('alpha')).toHaveCount(0)
    await page.keyboard.press('Enter')
    await expect(page.locator(':focus')).toHaveText(/alpha · Provider · .* is over/)
    expect((await source(page,id)).gateway.grants.map(g=>g.assignment)).toEqual([grants[1].assignment])
    expect((await read('beta')).structuredContent).toEqual({status:'beta ready'})

    // The event that the owner inspects stays when another call arrives.
    const second=await join('Second')
    const inspector=page.locator('.netInspector')
    await page.locator('.netLog button').filter({hasText:/^\d.*Reader\s*Released/s}).first().click()
    await inspector.getByRole('button',{name:'Follow call'}).focus()
    const inspected=await inspector.locator('div').filter({has:page.locator('dt',{hasText:/^call$/})}).locator('dd').innerText()
    await second.approve('beta')
    await inspector.getByRole('button',{name:'Follow call'}).focus()
    await page.keyboard.press('Enter')
    expect(page.url()).toContain('call='+inspected)
    await page.getByRole('button',{name:'Clear selection'}).click()
    // Also when the owner chose no event, so that the page shows the latest one
    const latest=await inspector.locator('dd').allInnerTexts()
    await inspector.getByRole('button',{name:'Follow call'}).focus()
    await read('beta')
    await expect(page.locator('.netLog button').first()).toContainText('Reader')
    expect(await inspector.locator('dd').allInnerTexts()).toEqual(latest)

    // An agent with the same name takes the place of the one under the focus.
    await card.getByRole('button',{name:'End execution'}).focus()
    expect(await command(page,{action:'remove',id})).toBe(200)
    const twin=await join('Reader')
    await expect(card).toContainText('Connected')
    await page.keyboard.press('Enter')
    await expect(page.locator(':focus')).toHaveText(new RegExp('Reader · Execution '+execution+' is over'))
    expect(await old({decision:'revoke'})).toBe(404)
    expect((await source(page,twin.id)).gateway.closed).toBe(false)
    await twin.approve('beta')
    await expect(page.getByText('Execution '+execution+' is over')).toHaveCount(0)
    expect(calls).toEqual({alpha:1,beta:5})
  },{Other:['gamma','delta']})
})

test('a paused view and a replay send no approval, and their stop controls act on the live state',async({page})=>{
  test.setTimeout(60000)
  await investigate(page,origin,['alpha','beta'],async({card,read,calls,end,join})=>{
    const second=await join('Second')
    await page.getByRole('button',{name:'Pause view'}).click()
    const rows=page.locator('.netLog button'),before=await rows.count()
    const asked=second.read('beta')
    await second.fill('beta')
    const approve=second.card.getByRole('button',{name:'Approve access'})
    await second.card.getByLabel('Allowed output fields',{exact:false}).press('Enter')
    await approve.click({force:true})
    await approve.press('Enter')
    await page.waitForTimeout(500)
    expect(calls).toEqual({alpha:1,beta:1})
    await expect(approve).toBeDisabled()
    await expect(second.card).toContainText('Resume the view to approve.')
    // Ending works, on the live state, and the paused rows stay as they are.
    await end('alpha').click()
    await expect(card.locator('.gwGrant')).toHaveCount(1)
    expect((await read('alpha')).isError).toBe(true)
    await expect(rows).toHaveCount(before)
    await page.getByRole('button',{name:'Resume'}).click()
    await expect(rows).not.toHaveCount(before)
    await approve.click() // With what the owner typed before
    expect((await asked).structuredContent).toEqual({status:'beta ready'})

    await card.getByRole('button',{name:'Select Reader'}).click()
    await panel(page,'Replay').click()
    const slider=page.getByRole('slider',{name:'Replay position'})
    const all=await rows.count()
    await slider.focus()
    await page.keyboard.press('Home')
    await expect(rows).toHaveCount(1)
    await page.keyboard.press('ArrowRight')
    await expect(rows).toHaveCount(2)
    const denied=second.read('alpha')
    await second.fill('alpha')
    await second.card.getByLabel('Allowed output fields',{exact:false}).press('Enter')
    await approve.click({force:true})
    await page.waitForTimeout(500)
    expect(calls).toEqual({alpha:1,beta:2})
    await expect(second.card).toContainText('A replay sends no approval.')
    await second.card.getByRole('button',{name:'Deny request'}).click()
    expect((await denied).isError).toBe(true)
    await read('beta')
    await expect(rows).toHaveCount(2) // New rows do not move the replay.
    await expect(slider).not.toHaveAttribute('max',String(all))
    await slider.press('End')
    await expect.poll(()=>rows.count()).toBeGreaterThan(all)
    await card.getByRole('button',{name:'End execution'}).click()
    await expect(card).toHaveCount(0)
    await expect(second.card.locator('.gwGrant')).toHaveCount(1)
    expect(calls).toEqual({alpha:1,beta:3})
  })
})

test('the owner chooses in the form what an agent can find, and nothing is chosen at first',async({page})=>{
  await investigate(page,origin,['alpha'],async()=>{
    await page.getByRole('button',{name:'Connect agent',exact:true}).click()
    const dialog=page.getByRole('dialog',{name:'Connect agent'}),find=dialog.getByRole('group',{name:'What this agent can find'})
    await expect(find.getByRole('checkbox',{name:/^Provider ·/})).not.toBeChecked()
    await find.getByRole('checkbox',{name:/^Second ·/}).check()
    await dialog.getByLabel('Agent name').fill('Chosen')
    await dialog.getByRole('button',{name:'Create connection key'}).click()
    await dialog.getByText('Show one-time connection key').click()
    const key=await dialog.locator('details pre').innerText(),client=new Client({name:'plain',version:'1'})
    try{
      await client.connect(new StreamableHTTPClientTransport(new URL(origin+'/ops/mcp'),{requestInit:{headers:{authorization:'Bearer '+key}}}))
      expect((await client.listTools()).tools.map(tool=>tool.title??tool.name)).toEqual(['discover_workloads','gamma'])
    }finally{
      await client.close()
      const {id}=(await host(page)).sources.find(s=>s.name==='Chosen')
      await command(page,{action:'remove',id})
    }
  },{Second:['gamma']})
})

for(const width of [1440,390]) test('one approval for every process of an app, a process that asks again, and the stop of it all · '+width,async({page})=>{
  await page.setViewportSize({width,height:900})
  await investigate(page,origin,['alpha'],async({calls})=>{
    const provider=(await host(page)).sources.find(s=>s.name==='Provider').id
    const {id,token}=await (await page.request.post(origin+'/ops/feeds',{headers:{origin},
      data:{action:'add',config:{type:'app',name:'Shop',discover:[provider]}}})).json(),clients=[]
    const start=async()=>{
      const client=new Client({name:'shop',version:'1'})
      await client.connect(new StreamableHTTPClientTransport(new URL(origin+'/ops/mcp'),{requestInit:{headers:{authorization:'Bearer '+token}}}))
      clients.push(client)
      const {name}=(await client.listTools()).tools.find(tool=>tool.title==='alpha')
      return ()=>client.callTool({name,arguments:{}}).then(reply=>!reply.isError,()=>false)
    }
    try{
      await page.goto(origin+'/operations?view=access')
      const one=await start(),first=one(),form=page.getByRole('form',{name:'Request alpha of Shop · process 1'})
      await expect(page).toHaveTitle(/^\(1\) /)
      if(width===390) await page.getByRole('button',{name:'Review the request of Shop · process 1'}).click()
      await form.getByLabel('Allowed output fields',{exact:false}).fill('status')
      await form.getByRole('checkbox').check()
      await expect(form.getByLabel('Approve for')).toHaveValue('') // One process, until the owner says more.
      await form.getByLabel('Approve for').selectOption('3600')
      await form.getByRole('button',{name:'Approve access'}).click()
      expect(await first).toBe(true)
      const two=await start()
      expect(await two()).toBe(true)
      await expect(page).not.toHaveTitle(/^\(/)

      const row=page.getByRole('region',{name:'Approved for every process'}).getByRole('row',{name:/Shop/})
      await expect(row).toContainText('alpha')
      await page.getByRole('button',{name:'Cut alpha of Shop · process 1',exact:true}).click()
      await expect(page.getByText('A new process of this app still gets alpha.')).toBeVisible()
      expect(await one()).toBe(false)
      await page.getByRole('button',{name:'Let Shop · process 1 ask again for alpha',exact:true}).click()
      await expect.poll(one).toBe(true)

      const stop=row.getByRole('button',{name:'Stop alpha for every process of Shop'})
      await stop.scrollIntoViewIfNeeded()
      await expect(stop).toBeInViewport({ratio:1})
      await stop.click()
      const count=calls.alpha
      await page.getByRole('dialog',{name:'Stop for every process'}).getByRole('button',{name:'Stop for every process'}).click()
      await expect(row).toHaveCount(0)
      expect([await one(),await two(),calls.alpha]).toEqual([false,false,count])
    }finally{
      await Promise.all(clients.map(client=>client.close().catch(()=>{})))
      await command(page,{action:'remove',id})
    }
  })
})
