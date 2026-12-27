import {test,expect} from '@playwright/test'
import {spawn,execFileSync} from 'node:child_process'
import {once} from 'node:events'
import {fileURLToPath} from 'node:url'

test.use({baseURL:'http://127.0.0.1:3118'})
test.skip(!process.env.PLAY_GATEWAY,'Uses the local kind lab and unready ea-checkout')
test.setTimeout(90000)
const click=(page,name)=>page.getByRole('button',{name,exact:true}).click()
function deployment(namespace,name){
  const config=fileURLToPath(new URL('../../../.scratch/operations/kubeconfig',import.meta.url))
  const {metadata,spec,status}=JSON.parse(execFileSync('kubectl',[
    '--kubeconfig',config,'--context','kind-ea-824c','-n',namespace,'get','deployment',name,'-o','json',
  ],{encoding:'utf8',timeout:12000}))
  const count=status.readyReplicas??0
  return {uid:metadata.uid,label:namespace+'/'+name,count,desired:spec.replicas,sample:count+' / '+spec.replicas+' ready'}
}

async function register(page,name,external=false,task='Monitor the readiness of deployment ea-checkout in default',model='Qwen3 4B Instruct 2507'){
  await page.goto('/operations?view=live-graph')
  await click(page,'Connect agent')
  await expect(page.getByRole('button',{name:'Bring my own agent'})).toHaveAttribute('aria-pressed','true')
  await expect(page.getByRole('dialog')).not.toContainText('Qwen')
  if(!external){
    await click(page,'Run locally')
    await page.getByLabel('Task',{exact:true}).fill(task)
    await expect(page.getByRole('button',{name:'Run locally'})).toHaveAttribute('aria-pressed','true')
    await page.getByRole('combobox',{name:'Local model'}).selectOption({label:model},{timeout:10000})
  }
  await page.getByLabel('Agent name').fill(name)
  for(const box of await page.getByRole('group',{name:'What this agent can find'}).getByRole('checkbox').all()) await box.check()
  await expect(page.getByRole('combobox',{name:'Deployment',exact:true})).toHaveCount(0)
  await click(page,external?'Create connection key':'Start agent')
}

test('launch local monitor, approve the exact UID, revoke a live watch and inspect the call path',async({page})=>{
  await register(page,'Cluster operator')
  const agent=page.getByRole('article',{name:'Cluster operator gateway'})
  await expect(agent).toContainText('Needs approval',{timeout:15000})
  await expect(agent).toContainText('Qwen3 4B Instruct 2507')
  await expect(agent).toContainText('default/ea-checkout')
  await expect(agent).toContainText('deployment_readiness')
  await expect(agent).toContainText('UID')
  const log=page.locator('.netLog')
  await expect(log).not.toContainText('Invoked')
  await click(page,'Approve access')
  await expect(agent).toContainText('0 / 1 ready',{timeout:20000})
  await expect(agent).toContainText('Requested watch_deployment',{timeout:15000})
  await click(page,'Approve access')
  await expect(log.locator('button').filter({hasText:'Invoked'}).filter({hasText:'watch_deployment'}).first())
    .toBeVisible({timeout:35000})
  await click(page,'End execution')
  const withheld=log.locator('button').filter({hasText:'Withheld'}).filter({hasText:'watch_deployment'}).first()
  await expect(withheld).toBeVisible()
  await withheld.click()
  await click(page,'Follow call')
  await expect(log).toContainText('Invoked')
  await expect(log).toContainText('Withheld')
  await expect(log).not.toContainText('Released')
  await page.reload()
  await expect(log).toContainText('Withheld')
  await expect(log).not.toContainText('Revoked') // The page still follows the call.
  await click(page,'Clear selection')
  await expect(log).toContainText('Revoked')
  await expect(page.getByRole('button',{name:'Approve access'})).toHaveCount(0)
})

for(const [namespace,name] of [['default','ea-checkout'],['kube-system','coredns']]){
  test('external Python agent matches kubectl, graph and replay then loses access · '+name,async({page})=>{
    await verifyRead(page,namespace,name)
  })
}

async function verifyRead(page,namespace,name){
  const target=deployment(namespace,name)
  await register(page,'Python observer',true)
  await page.getByText('Show one-time connection key').click()
  const credential=await page.locator('dialog details pre').innerText()
  await click(page,'Open live graph')
  const python=spawn('python3',['-B','-c',`
import sys,json
from ephemeral_agents import Agent
with Agent("http://127.0.0.1:3118/ops/mcp",sys.stdin.readline().strip()) as agent:
    items=agent.discover_workloads("Deployment")
    args={"uid":next(t["uid"] for t in items if t["name"]=="${name}" and t["namespace"]=="${namespace}")}
    print(json.dumps(agent.call_tool("deployment_readiness",args)),flush=True)
    sys.stdin.readline()
    try:
        agent.call_tool("deployment_readiness",args)
        raise AssertionError("should be denied")
    except PermissionError:
        print("denied")
`],{env:{PATH:process.env.PATH,PYTHONPATH:fileURLToPath(new URL('../../../sdk/python',import.meta.url))}})
  const done=once(python,'close')
  let output=''
  python.stdout.on('data',data=>output+=data)
  python.stdin.on('error',()=>{})
  try{
    python.stdin.write(credential+'\n')
    const card=page.getByRole('article',{name:'Python observer gateway'})
    await expect(card).toContainText(target.uid)
    await expect(card).not.toContainText(target.sample)
    await click(page,'Approve access')
    await expect.poll(()=>output,{timeout:15000}).toContain('\n')
    expect(JSON.parse(output)).toEqual({count:target.count,desired:target.desired})
    await expect(card).toContainText(target.sample)
    await expect(page.locator('.netPath[data-event="Released"]')).toContainText(target.sample)
    const releases=page.locator('.netLog button').filter({hasText:'Released'})
    const detail=page.locator('.netInspector')
    await releases.click()
    await expect(detail).toContainText(target.uid)
    await expect(detail).toContainText(target.sample)
    const call=await detail.locator('div').filter({has:page.locator('dt',{hasText:/^call$/})}).locator('dd').innerText()
    await page.reload()
    await expect(card).toContainText(target.sample)
    await expect(releases).toHaveCount(1)
    await releases.click()
    await expect(detail).toContainText(call)
    await expect(detail).toContainText(target.sample)
    await page.setViewportSize({width:390,height:844})
    await click(page,'End execution')
    await expect(page.locator('.netLog')).toContainText('Revoked')
    python.stdin.end('retry\n')
    expect((await done)[0]).toBe(0)
    expect(output).toContain('denied')
    await expect(page.locator('.netLog')).toContainText('Blocked')
    await expect(page.locator('.netLog button').filter({hasText:'Invoked'})).toHaveCount(1)
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(390)
  }finally{python.kill()}
}

test('switch to another installed model and trace the selected weights',async({page})=>{
  await register(page,'Second monitor',false,'Monitor the readiness of deployment coredns in kube-system','Qwen3 0.6B')
  const agent=page.getByRole('article',{name:'Second monitor gateway'})
  await expect(agent).toContainText('Needs approval',{timeout:15000})
  await expect(agent).toContainText('Qwen3 0.6B')
  await click(page,'Approve access')
  const log=page.locator('.netLog')
  await expect(log).toContainText('Released',{timeout:15000})
  await expect(log).toContainText('Ended',{timeout:25000})
  await expect(log.locator('button').filter({hasText:'Invoked'})).toHaveCount(1)
  await expect(log).not.toContainText('watch_deployment')
  await page.reload()
  await page.locator('.netLog button').filter({hasText:'Released'}).first().click()
  await expect(page.locator('.netInspector')).toContainText('Qwen3 0.6B')
  await expect(page.locator('.netInspector')).not.toContainText('Qwen3 4B')
})

test('a task discovers workloads and requests probe access only after a released shortfall',async({page})=>{
  await register(page,'Diagnosis',false,'Why is my deployment unhealthy?')
  const card=page.getByRole('article',{name:'Diagnosis gateway'})
  const log=page.locator('.netLog')
  await expect(log).toContainText('Discovered',{timeout:25000})
  const expected=JSON.parse(execFileSync('kubectl',['--kubeconfig',
    fileURLToPath(new URL('../../../.scratch/operations/kubeconfig',import.meta.url)),
    'get','deployments','-A','-o','json'])).items.map(t=>t.metadata.uid)
  for(const uid of expected){
    await expect(card).toContainText('Requested deployment_readiness',{timeout:15000})
    await expect(card).toContainText(uid)
    await click(page,'Approve access')
    await expect(card).not.toContainText('UID '+uid,{timeout:15000})
  }
  await expect(card).toContainText('Requested deployment_probe',{timeout:10000})
  await expect(card.locator('.gwScope')).toContainText('default/ea-checkout')
  await expect(card.locator('.gwScope')).toContainText('probePort, declaredPort')
  await click(page,'Approve access')
  await expect(log).toContainText('Ended',{timeout:15000})
  await expect(page.locator('.gwResult')).toContainText('Probe ')
})

test('a namespace task asks for Pod restart counts without Deployment access',async({page})=>{
  await register(page,'Restart review',false,'Check pod restart counts in default','Qwen3 0.6B')
  const card=page.getByRole('article',{name:'Restart review gateway'})
  await expect(card).toContainText('Requested pod_restarts',{timeout:20000})
  await expect(card.locator('.gwScope')).toContainText('default/')
  await click(page,'Approve access')
  await expect(page.locator('.netLog')).toContainText('Released',{timeout:15000})
  await expect(page.locator('.netLog')).not.toContainText('deployment_readiness')
  await expect(page.locator('.netLog')).toContainText(/Ended|Waiting for approval.*Released/s)
  if(await card.isVisible()) await card.getByRole('button',{name:'End execution'}).click()
})

test('one local task requests a synced MCP read and a Kubernetes read through separate approvals',async({page})=>{
  const {createServer}=await import('node:http')
  const {McpServer}=await import('@modelcontextprotocol/sdk/server/mcp.js')
  const {StreamableHTTPServerTransport}=await import('@modelcontextprotocol/sdk/server/streamableHttp.js')
  const {z}=await import('zod')
  let calls=0
  const server=createServer(async(req,res)=>{
    const transport=new StreamableHTTPServerTransport({sessionIdGenerator:undefined,enableJsonResponse:true})
    const service=new McpServer({name:'Test',version:'1'})
    service.registerTool('read_status',{annotations:{readOnlyHint:true},outputSchema:{result:z.string()}},async()=>{
      calls++
      return {content:[],structuredContent:{result:'private MCP output'}}
    })
    res.on('close',()=>service.close())
    await service.connect(transport)
    await transport.handleRequest(req,res)
  })
  server.listen(0,'127.0.0.1')
  await once(server,'listening')
  try{
    await page.goto('/operations?view=connections')
    await click(page,'Connect source')
    await page.getByLabel('Source type').selectOption('mcp')
    await page.getByLabel('Connection name').fill('Service health')
    await page.getByLabel('MCP endpoint URL').fill('http://127.0.0.1:'+server.address().port+'/mcp')
    await click(page,'Connect')
    await expect(page.locator('.netSource')).toContainText('Synced')
    const config=fileURLToPath(new URL('../../../.scratch/operations/kubeconfig',import.meta.url))
    const context=execFileSync('kubectl',['--kubeconfig',config,'config','current-context'],{encoding:'utf8'}).trim()
    await register(page,'Two sources',false,'Use read_status on the Service health MCP server and check deployment ea-checkout readiness on cluster '+context)
    const card=page.getByRole('article',{name:'Two sources gateway'})
    await expect(card).toContainText('Requested read_status',{timeout:20000})
    await expect(card).toContainText('Advertised outputs · result')
    expect(calls).toBe(0)
    await card.getByLabel('Allowed output fields',{exact:false}).fill('result')
    await card.getByRole('checkbox').check()
    await click(page,'Approve access')
    await expect(card).toContainText('Requested deployment_readiness',{timeout:15000})
    expect(calls).toBe(1)
    await expect(card).toContainText('default/ea-checkout')
    await click(page,'Approve access')
    await expect(page.locator('.gwResult')).toContainText('0 / 1 ready',{timeout:15000})
    await expect(page.locator('.netLog button').filter({hasText:'Released'})).toHaveCount(2)
    await page.getByLabel('Filter source').selectOption({label:'Service health'})
    const activity=page.locator('.netLog')
    for(const event of ['Approved','Invoked','Released']) await expect(activity).toContainText(event)
    await expect(activity).toContainText('read_status')
    await expect(activity).not.toContainText('deployment_readiness')
    await expect(page.locator('body')).not.toContainText('private MCP output')
  }finally{server.closeAllConnections();server.close()}
})
