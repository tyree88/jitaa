import {test,expect} from '@playwright/test'
import {spawn} from 'node:child_process'
import {once} from 'node:events'
import {createServer} from 'node:http'
import {createInterface} from 'node:readline'
import {writeFile} from 'node:fs/promises'
import {McpServer} from '@modelcontextprotocol/sdk/server/mcp.js'
import {StreamableHTTPServerTransport} from '@modelcontextprotocol/sdk/server/streamableHttp.js'

test.use({baseURL:'http://127.0.0.1:3118'})
const click=(root,name)=>root.getByRole('button',{name,exact:true}).click()

// The upstream service counts calls independently of the gateway. Each
// receipt comes from one of two long-lived SDK processes.
async function provider(calls,hold){
  const server=createServer(async(req,res)=>{
    const transport=new StreamableHTTPServerTransport({sessionIdGenerator:undefined,enableJsonResponse:true})
    const service=new McpServer({name:'Counter',version:'1'})
    for(const tool of ['alpha','beta']){
      service.registerTool(tool,{annotations:{readOnlyHint:true}},async()=>{
        calls.push(tool)
        if(hold.active) await hold.promise
        return {content:[{type:'text',text:'private'}],structuredContent:{serial:calls.length,hidden:'private'}}
      })
    }
    res.on('close',()=>service.close())
    await service.connect(transport)
    await transport.handleRequest(req,res)
  })
  server.listen(0,'127.0.0.1')
  await once(server,'listening')
  return server
}

async function register(page,name,children){
  await click(page,'Connect agent')
  const dialog=page.getByRole('dialog')
  await dialog.getByLabel('Agent name').fill(name)
  await click(dialog,'Create connection key')
  await dialog.getByText('Show one-time connection key').click()
  const key=await dialog.locator('details pre').innerText()
  await click(dialog,'Open live graph')
  const child=spawn('python3',['-Bu','-c',`
import json, sys
from ephemeral_agents import Agent
with Agent("http://127.0.0.1:3118/ops/mcp",sys.stdin.readline().strip()) as agent:
    names={t.get("title"):t["name"] for t in agent.list_tools()}
    for line in sys.stdin:
        try:
            result=agent.call_tool(names[line.strip()])
        except PermissionError:
            result=None
        print(json.dumps(result))
`],{env:{PATH:process.env.PATH,PYTHONPATH:'../../sdk/python'},stdio:['pipe','pipe','inherit']})
  children.push(child)
  child.stdin.on('error',()=>{})
  const lines=createInterface({input:child.stdout})[Symbol.asyncIterator]()
  child.stdin.write(key+'\n')
  const card=page.getByRole('article',{name:name+' gateway'})
  return {card,read(tool){
    child.stdin.write(tool+'\n')
    return lines.next()
  }}
}

test('OPS01 · the owner can end A’s two reads and keep B working',async({page})=>{
  test.setTimeout(60000)
  const calls=[],children=[],rows=[]
  const hold=Promise.withResolvers()
  const server=await provider(calls,hold)
  try{
    // The comparison must work without a cluster.
    await page.route('**/ops/workloads',route=>route.abort())
    await page.goto('/operations?view=connections')
    await click(page,'Connect source')
    await page.getByLabel('Source type').selectOption('mcp')
    await page.getByLabel('Connection name').fill('Counter')
    await page.getByLabel('MCP endpoint URL').fill('http://127.0.0.1:'+server.address().port+'/mcp')
    await click(page,'Connect')
    await expect(page.getByRole('region',{name:'My connections'})).toContainText('Synced')
    await click(page,'Live graph')
    const a=await register(page,'Worker A',children)
    const b=await register(page,'Worker B',children)
    async function observe(worker,tool,initial,allowed){
      const before=calls.length
      const pending=worker.read(tool)
      if(initial){
        await expect(worker.card).toContainText('Requested '+tool)
        expect(calls.length).toBe(before)
        await worker.card.getByLabel(/Allowed output fields/).fill('serial')
        await worker.card.getByRole('checkbox').check()
        await click(worker.card,'Approve access')
      }
      const line=await pending
      expect(line.done).toBe(false)
      const receipt=JSON.parse(line.value)
      expect(calls.slice(before)).toEqual(allowed?[tool]:[])
      expect(receipt).toEqual(allowed?{serial:before+1}:null)
      rows.push({calls:calls.length-before,received:receipt!==null})
    }
    for(const [worker,tool] of [[a,'alpha'],[a,'beta'],[b,'alpha']]) await observe(worker,tool,true,true)
    const log=page.locator('.netLog')
    await expect(log.getByRole('button').filter({hasText:'Released'})).toHaveCount(3)
    await expect(a.card).toContainText('2 active grants')
    hold.active=true
    const inFlight=a.read('alpha')
    await expect.poll(()=>calls.slice(3)).toEqual(['alpha'])
    await click(a.card,'Revoke access')
    await expect(log).toContainText('Revoked')
    hold.resolve()
    const reply=await inFlight
    expect(reply.done).toBe(false)
    expect(JSON.parse(reply.value)).toBeNull()
    await expect(log).toContainText('Withheld')
    rows.push({calls:calls.length-3,received:false})
    await observe(a,'alpha',false,false)
    await observe(a,'beta',false,false)
    await observe(b,'alpha',false,true)
    await expect(log.getByRole('button').filter({hasText:'Released'})).toHaveCount(4)
    await expect(log.getByRole('button').filter({hasText:'Invoked'})).toHaveCount(5)
    await expect(log).not.toContainText('private')
    if(process.env.EA_BASELINE_OUTPUT) await writeFile(process.env.EA_BASELINE_OUTPUT,JSON.stringify(rows))
  }finally{
    hold.resolve()
    for(const child of children) child.kill()
    server.closeAllConnections()
    server.close()
  }
})

test('Operations evaluation reads the Rust spec and exposes a copyable prompt',async({page})=>{
  await page.addInitScript(()=>{
    Object.defineProperty(navigator,'clipboard',{value:{writeText:async text=>{window.copied=text}}})
  })
  await page.goto('/operations?view=evaluation')
  await expect(page.getByRole('heading',{name:'Rust migration plan'})).toBeVisible()
  await page.getByText('M5 · Assignment lifecycle',{exact:false}).first().click()
  await expect(page.getByText(/Rust owns approval, budgets/)).toBeVisible()
  await click(page,'Copy agent prompt')
  const text=await page.evaluate(()=>window.copied)
  expect(text).toContain('Never approve #125 yourself')
  await page.setViewportSize({width:390,height:844})
  await page.getByText('Read agent prompt').click()
  await expect(page.locator('.ev pre')).toHaveText(text)
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(390)
})
