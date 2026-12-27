import {test} from 'node:test'
import assert from 'node:assert/strict'
import {createServer} from 'node:http'
import {once} from 'node:events'
import {setTimeout as delay} from 'node:timers/promises'
import {createInterface} from 'node:readline'
import {mkdtemp,rm,writeFile} from 'node:fs/promises'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {Client} from '@modelcontextprotocol/sdk/client/index.js'
import {StreamableHTTPClientTransport} from '@modelcontextprotocol/sdk/client/streamableHttp.js'
import {feeds} from '../runtime/feeds.mjs'
import {Gateway} from '../runtime/gateway.mjs'
import {listWorkloads} from '../runtime/research.mjs'

test('real Python SDK and Qwen use the private kind MCP server and lose access mid-watch',
  {skip:!process.env.PLAY_GATEWAY,timeout:90000},async t=>{
  const server=createServer((req,res)=>hub.mcp(req,res,status=>{res.writeHead(status);res.end()}))
  server.listen(0,'127.0.0.1')
  await once(server,'listening')
  const origin='http://127.0.0.1:'+server.address().port
  const hub=feeds(':memory:',origin)
  t.after(()=>{hub.close();server.closeAllConnections();server.close()})
  const catalog=await listWorkloads()
  const target=catalog.items.find(t=>t.kind==='Deployment'&&t.name==='ea-checkout'&&t.namespace==='default')
  assert.ok(target,'Leave the local lab checkout deployment unhealthy for this test')
  const command=input=>hub.command('owner',input,(status,body)=>({status,...body}),()=>catalog)
  const {models}=await command({action:'models'})
  const selected=models.find(m=>m.name==='Qwen3 4B Instruct 2507')
  assert.ok(selected)
  const {id}=await command({action:'add',config:{name:'Readiness',type:'gateway',route:{task:"Monitor the readiness of deployment ea-checkout in default",local:true,modelId:selected.id}}})
  const snapshot=()=>hub.snapshot('owner')
  const events=()=>snapshot().events
  async function wait(predicate){
    for(let i=0;i<1000;i++){
      if(predicate()) return
      if(snapshot().sources[0].gateway.closed) break
      await delay(50)
    }
    throw Error(JSON.stringify(events().map(e=>[e.operation,e.tool])))
  }
  const execution=snapshot().sources[0].gateway.execution
  const decide=decision=>command({id,execution,action:'decision',decision,request:snapshot().sources[0].gateway.request})
  await wait(()=>snapshot().sources[0].state==='Needs approval')
  assert.ok(!events().some(e=>e.operation==='Invoked'))
  assert.equal(snapshot().sources[0].gateway.model,selected.name)
  assert.ok(events().every(e=>e.model===selected.name && e.modelId===selected.id))
  assert.equal((await decide('approve')).status,200)
  const first=events().find(e=>e.operation==='Approved').call
  await wait(()=>snapshot().sources[0].state==='Needs approval')
  assert.equal(snapshot().sources[0].gateway.requestedTool,'watch_deployment')
  // A repeated approval is accepted and approves nothing else.
  assert.equal((await command({id,execution,request:first,action:'decision',decision:'approve'})).status,200)
  assert.equal(snapshot().sources[0].state,'Needs approval')
  assert.equal((await decide('approve')).status,200)
  await wait(()=>events().some(e=>e.operation==='Invoked'&&e.tool==='watch_deployment'))
  assert.equal(snapshot().sources[0].gateway.sample,'0 / 1 ready')
  assert.equal((await decide('revoke')).status,200)
  for(let i=0;i<50&&!events().some(e=>e.operation==='Withheld');i++) await delay(30)
  assert.ok(events().some(e=>e.operation==='Withheld'&&e.tool==='watch_deployment'))
  assert.ok(!events().some(e=>e.operation==='Released'&&e.tool==='watch_deployment'))
  assert.equal(snapshot().sources[0].state,'Revoked')
  const samples=events().filter(e=>e.measurement)
  assert.equal(samples.length,1)
  const [sample]=samples
  assert.equal(sample.operation,'Released')
  assert.equal(sample.uid,target.uid)
  assert.equal(sample.measurement,'0 / 1 ready')
  assert.deepEqual(events().filter(e=>e.call===sample.call).reverse().map(e=>e.operation),
    ['Requested','Waiting for approval','Approving','Approved','Invoked','Provider answered','Released'])
})

test('live discovery releases identities only, and a second UID needs a distinct owner decision',
  {skip:!process.env.PLAY_GATEWAY,timeout:30000},async t=>{
  const {Client}=await import('@modelcontextprotocol/sdk/client/index.js')
  const {StreamableHTTPClientTransport}=await import('@modelcontextprotocol/sdk/client/streamableHttp.js')
  const server=createServer((req,res)=>hub.mcp(req,res,status=>{res.writeHead(status);res.end()}))
  server.listen(0,'127.0.0.1')
  await once(server,'listening')
  const origin='http://127.0.0.1:'+server.address().port
  const hub=feeds(':memory:',origin)
  const client=new Client({name:'Task agent',version:'1'})
  t.after(async()=>{await client.close();hub.close();server.closeAllConnections();server.close()})
  const catalog=await listWorkloads()
  const command=input=>hub.command('owner',input,(status,data)=>({status,...data}),()=>catalog)
  const {id,credential}=await command({action:'add',config:{name:'Discovery',type:'gateway',route:{local:false,discover:['lab']}}})
  await client.connect(new StreamableHTTPClientTransport(new URL(origin+'/ops/mcp'),{requestInit:{
    headers:{authorization:'Bearer '+credential}}}))
  const view=()=>hub.snapshot('owner').sources[0].gateway
  const decide=(decision,request)=>command({action:'decision',id,execution:view().execution,decision,request})
  const read=uid=>client.callTool({name:'deployment_readiness',arguments:{uid}})
  const discover=()=>client.callTool({name:'discover_workloads',arguments:{kind:'Deployment'}})
  const [known]=(await listWorkloads('Deployment')).items
  assert.equal((await read(known.uid)).isError,true)
  const {workloads}=(await discover()).structuredContent
  assert.ok(workloads.length>=2)
  for(const item of workloads) assert.deepEqual(Object.keys(item).sort(),['cluster','connection','kind','name','namespace','source','uid'])
  assert.equal((await read('absent')).isError,true)
  assert.equal((await client.callTool({name:'deployment_readiness',arguments:{uid:known.uid,namespace:known.namespace}})).isError,true)
  assert.equal((await client.callTool({name:'pod_restarts',arguments:{uid:known.uid}})).isError,true)
  assert.equal(view().invoked,0)
  assert.deepEqual(view().grants,[])
  const pending=async uid=>{
    for(let n=0;n<100;n++){
      const record=view()
      if(record.state==='Needs approval'&&record.uid===uid) return record.request
      await delay(20)
    }
    throw Error('Missing decision for '+uid)
  }
  const [a,b]=workloads
  const first=read(a.uid)
  const request=await pending(a.uid)
  const second=read(b.uid)
  assert.equal((await decide('approve')).status,409)
  assert.equal((await decide('approve',request)).status,200)
  assert.ok((await first).structuredContent)
  const next=await pending(b.uid)
  assert.notEqual(next,request)
  assert.equal((await decide('approve',request)).status,200)
  assert.equal((await decide('deny',request)).status,409)
  assert.equal(view().request,next)
  assert.equal(view().invoked,1)
  assert.ok((await read(a.uid)).structuredContent)
  assert.equal(view().request,next)
  assert.equal((await decide('revoke')).status,200)
  assert.equal((await second).isError,true)
  assert.equal((await discover()).isError,true)
  assert.equal((await read(a.uid)).isError,true)
  assert.equal(view().invoked,2)
  assert.equal(view().released,2)
})

test('dashboard namespace watches and host contexts stay separate even with identical UIDs',
  {skip:!process.env.PLAY_GATEWAY,timeout:30000},async t=>{
  // Use the existing lab under two context selectors, without provisioning a cluster.
  const {fileURLToPath}=await import('node:url')
  const previous=process.env.KUBECONFIG
  process.env.KUBECONFIG=fileURLToPath(new URL('../../../.scratch/operations/kubeconfig',import.meta.url))
  t.after(()=>{if(previous===undefined) delete process.env.KUBECONFIG
    else process.env.KUBECONFIG=previous})
  const {Client}=await import('@modelcontextprotocol/sdk/client/index.js')
  const {StreamableHTTPClientTransport}=await import('@modelcontextprotocol/sdk/client/streamableHttp.js')
  const server=createServer((req,res)=>hub.mcp(req,res,status=>{res.writeHead(status);res.end()}))
  server.listen(0,'127.0.0.1')
  await once(server,'listening')
  const origin='http://127.0.0.1:'+server.address().port
  const hub=feeds(':memory:',origin)
  const client=new Client({name:'Feed agent',version:'1'})
  t.after(async()=>{await client.close();hub.close();server.closeAllConnections();server.close()})
  const command=input=>hub.command('owner',input,(status,data)=>({status,...data}))
  const source=id=>hub.snapshot('owner').sources.find(s=>s.id===id)
  const {contexts}=await command({action:'contexts'})
  const watch=async(name,context)=>{
    const {id,status}=await command({action:'add',config:{type:'k8s',context,name,kind:'Deployment',namespace:'default'}})
    assert.equal(status,201)
    for(let i=0;i<200&&!source(id)?.records;i++) await delay(25)
    assert.ok(source(id).records.length)
    return id
  }
  const first=await watch('Lab feed','lab')
  const second=await watch('Host feed','host/'+contexts.lab)
  const alternate=await watch('Alternate lab feed','lab')
  const {id,credential}=await command({action:'add',config:{name:'Reader',type:'gateway',route:{local:false,discover:['lab',first,second,alternate]}}})
  await client.connect(new StreamableHTTPClientTransport(new URL(origin+'/ops/mcp'),{requestInit:{
    headers:{authorization:'Bearer '+credential}}}))
  const discover=kind=>client.callTool({name:'discover_workloads',arguments:{kind}})
  assert.deepEqual((await discover('Pod')).structuredContent.workloads,[])
  const {workloads}=(await discover('Deployment')).structuredContent
  assert.ok(workloads.every(t=>t.namespace==='default'))
  const {uid}=workloads[0]
  assert.deepEqual(workloads.filter(t=>t.uid===uid).map(t=>t.source),[first,second,alternate])
  const directory=(await client.listTools()).tools.find(t=>t.name==='discover_workloads')
  const group=id=>directory._meta.connections.find(c=>c.id===id).contextGroup
  assert.equal(group(first),group(alternate))
  assert.notEqual(group(first),group(second))
  const read=source=>client.callTool({name:'deployment_readiness',arguments:{uid,source}})
  assert.equal((await read()).isError,true)
  const pending=read(second)
  const view=()=>source(id).gateway
  for(let i=0;i<100&&!view().request;i++) await delay(20)
  assert.equal(view().connection,'Host feed')
  assert.equal(view().invoked,0)
  const approve=request=>command({action:'decision',id,execution:view().execution,request,decision:'approve'})
  const original=view().request
  assert.equal((await approve(original)).status,200)
  assert.ok((await pending).structuredContent)
  const another=read(first)
  for(let i=0;i<100&&!view().request;i++) await delay(20)
  assert.equal((await approve(original)).status,200)
  assert.equal(view().state,'Needs approval')
  assert.equal(view().connection,'Lab feed')
  assert.equal(view().invoked,1)
  await command({action:'remove',id:first})
  assert.equal((await another).isError,true)
  assert.equal(view().state,'Active')
  assert.deepEqual(view().grants.map(g=>g.source),[second])
})

// One Kubernetes API server without a kubelet in one container, and an account that can only read one namespace.
// Its standard output is the audit log of that account. It ends when its standard input closes, so also with this process.
async function cluster(t,replicas){
  const {spawn,execFileSync}=await import('node:child_process')
  const image='rancher/k3s@sha256:df13d70f3ae9f8b4fc60516ef6c78d6f7da7367e41016611ed9a7f2e9b804f9a' // v1.37.4-k3s1
  const name='ea-206-'+crypto.randomUUID().slice(0,8),reader='system:serviceaccount:shop:reader',lines=[]
  const audit={apiVersion:'audit.k8s.io/v1',kind:'Policy',omitStages:['RequestReceived','ResponseStarted'],
    rules:[{level:'Metadata',users:[reader]},{level:'None'}]}
  const server=spawn('docker',['run','--rm','-i','--name',name,'--cap-drop=ALL','--security-opt=no-new-privileges',
    '--read-only','--memory=1000m','--publish=127.0.0.1::6443',...['/tmp','/run','/etc/rancher','/var/log','/var/lib/cni',
      '/var/lib/kubelet','/var/lib/rancher/k3s:exec'].map(path=>'--tmpfs='+path),'--entrypoint=/bin/sh',image,'-c',
    'printf %s "$0" > /tmp/audit.json; k3s server "$@" & server=$!; cat > /dev/null; kill $server; wait $server',
    JSON.stringify(audit),'--disable-agent','--disable-scheduler','--disable-cloud-controller','--disable-kube-proxy',
    '--disable-network-policy','--disable-helm-controller','--flannel-backend=none',
    '--disable=coredns,servicelb,traefik,local-storage,metrics-server',
    '--kube-apiserver-arg=audit-policy-file=/tmp/audit.json','--kube-apiserver-arg=audit-log-path=-'],
  {stdio:['pipe','pipe','ignore'],detached:true})
  const ended=once(server,'close')
  t.after(async()=>{server.stdin.end();await ended})
  createInterface({input:server.stdout}).on('line',line=>lines.push(JSON.parse(line)))
  const docker=(args,input)=>execFileSync('docker',args,{input,encoding:'utf8',timeout:60000,stdio:['pipe','pipe','ignore']})
  const kube=(args,input)=>docker(['exec','-i',name,'kubectl',...args],input).trim()
  for(let i=0;;i++){
    try{if(kube(['get','--raw','/readyz'])==='ok') break}catch{}
    assert.ok(i<120&&server.exitCode===null,'Docker and the k3s image are required')
    await delay(500)
  }
  const meta={name:'reader',namespace:'shop'},rbac='rbac.authorization.k8s.io'
  kube(['create','-f','-'],[
    {apiVersion:'v1',kind:'Namespace',metadata:{name:'shop'}},
    {apiVersion:'v1',kind:'ServiceAccount',metadata:meta},
    {apiVersion:rbac+'/v1',kind:'Role',metadata:meta,rules:[
      {apiGroups:['apps'],resources:['deployments'],verbs:['list','watch']},
      {apiGroups:['apps'],resources:['deployments/status'],verbs:['get']}]},
    {apiVersion:rbac+'/v1',kind:'RoleBinding',metadata:meta,roleRef:{apiGroup:rbac,kind:'Role',name:'reader'},
      subjects:[{kind:'ServiceAccount',...meta}]},
    {apiVersion:'apps/v1',kind:'Deployment',metadata:{name:'checkout',namespace:'shop'},spec:{replicas,
      selector:{matchLabels:{app:'checkout'}},template:{metadata:{labels:{app:'checkout'}},
        spec:{containers:[{name:'never-started',image:'never-pulled'}]}}}},
  ].map(o=>JSON.stringify(o)).join('\n---\n'))
  kube(['wait','-n','shop','deployment/checkout','--for=jsonpath={.status.observedGeneration}=1','--timeout=50s'])
  return {uid:kube(['get','deployment','checkout','-n','shop','-o','jsonpath={.metadata.uid}']),
    // Watches come from the listing. Every other request of the account is a read of the gateway or the first listing.
    calls:()=>lines.filter(e=>e.verb!=='watch').map(e=>e.verb+' '+e.requestURI.split('?')[0].split('/shop/')[1]),
    entry:{server:'https://127.0.0.1:'+docker(['port',name,'6443']).trim().split(':').pop(),'certificate-authority-data':
      Buffer.from(docker(['exec',name,'cat','/var/lib/rancher/k3s/server/tls/server-ca.crt'])).toString('base64')},
    user:{token:kube(['create','token','reader','-n','shop','--duration=1h'])}}
}

test('two real clusters stay separate and a context that gets a new server keeps no approval',
  {skip:!process.env.PLAY_K3S,timeout:240000},async t=>{
  const [east,west]=await Promise.all([cluster(t,2),cluster(t,3)])
  const dir=await mkdtemp(join(tmpdir(),'ea-206-')),previous=process.env.KUBECONFIG
  process.env.KUBECONFIG=join(dir,'config')
  t.after(async()=>{if(previous===undefined) delete process.env.KUBECONFIG
    else process.env.KUBECONFIG=previous
    await rm(dir,{recursive:true})})
  const bind=contexts=>writeFile(process.env.KUBECONFIG,JSON.stringify({apiVersion:'v1',kind:'Config',
    clusters:[{name:'east',cluster:east.entry},{name:'west',cluster:west.entry}],
    users:[{name:'east',user:east.user},{name:'west',user:west.user}],
    contexts:Object.entries(contexts).map(([name,to])=>({name,context:{cluster:to,user:to}}))}),{mode:0o600})
  await bind({first:'east',second:'west'})
  // The real answer of the cluster arrives, and then waits here until the test lets the gateway have it.
  const connect=Gateway.prototype.connect
  let held
  Gateway.prototype.connect=async function(rule){
    const client=await connect.call(this,rule)
    return {callTool:async(...args)=>{
      const reply=await client.callTool(...args)
      held?.arrived.resolve(reply)
      await held?.barrier.promise
      return reply
    }}
  }
  t.after(()=>{Gateway.prototype.connect=connect})
  const server=createServer((req,res)=>hub.mcp(req,res,status=>{res.writeHead(status);res.end()}))
  server.listen(0,'127.0.0.1')
  await once(server,'listening')
  const origin='http://127.0.0.1:'+server.address().port
  const hub=feeds(':memory:',origin),client=new Client({name:'Two clusters',version:'1'})
  t.after(async()=>{await client.close();hub.close();server.closeAllConnections();server.close()})
  const command=input=>hub.command('owner',input,(status,data)=>({status,...data}))
  const source=id=>hub.snapshot('owner').sources.find(s=>s.id===id)
  const until=async(ready,what)=>{for(let i=0;!ready();i++){assert.ok(i<400,what);await delay(25)}}
  const watch=async context=>{
    const {id,status}=await command({action:'add',config:{type:'k8s',context:'host/'+context,name:context,kind:'Deployment',namespace:'shop'}})
    assert.equal(status,201)
    await until(()=>source(id).records?.length,'No listing of '+context)
    return id
  }
  const first=await watch('first'),second=await watch('second')
  const {id,credential}=await command({action:'add',config:{name:'Reader',type:'gateway',route:{local:false,discover:[first,second]}}})
  await client.connect(new StreamableHTTPClientTransport(new URL(origin+'/ops/mcp'),{requestInit:{headers:{authorization:'Bearer '+credential}}}))
  const {workloads}=(await client.callTool({name:'discover_workloads',arguments:{kind:'Deployment'}})).structuredContent
  const view=()=>source(id).gateway
  const read=(uid,source)=>client.callTool({name:'deployment_readiness',arguments:{uid,source}})
  const approve=async()=>{
    await until(()=>view().request,'No request')
    return command({action:'decision',id,execution:view().execution,request:view().request,decision:'approve'})
  }
  const both=()=>({east:east.calls().length,west:west.calls().length})

  await t.test('same name on two clusters',async()=>{
    assert.deepEqual(workloads.map(w=>[w.name,w.source,w.uid]),[['checkout',first,east.uid],['checkout',second,west.uid]])
    assert.equal((await read(west.uid,first)).isError,true)
    const before=both(),answer=read(west.uid,second)
    await until(()=>view().request,'No request')
    assert.equal(view().connection,'second')
    assert.deepEqual(both(),before)
    await approve()
    assert.deepEqual((await answer).structuredContent,{count:0,desired:3})
    await until(()=>west.calls().length>before.west,'No audit record')
    assert.equal(east.calls().length,before.east)
    t.diagnostic('second read west only: '+JSON.stringify({before,after:both()}))
  })

  await t.test('a new server under the same context name',async()=>{
    held={arrived:Promise.withResolvers(),barrier:Promise.withResolvers()}
    const answer=read(east.uid,first)
    await approve()
    assert.deepEqual((await held.arrived.promise).structuredContent,{count:0,desired:2})
    const released=view().released
    await delay(1000) // The audit log of the answered read is complete.
    const before=both()
    await bind({first:'west',second:'west'})
    held.barrier.resolve()
    const withheld=await answer
    held=undefined
    const again=await read(east.uid,first)
    await delay(1000)
    t.diagnostic('held answer: '+JSON.stringify(withheld.structuredContent??withheld.content)+
      ', released: '+(view().released-released)+', next read refused: '+!!again.isError)
    t.diagnostic('calls before and after the change: '+JSON.stringify({before,after:both(),west:west.calls().slice(before.west)}))
    assert.deepEqual({released:view().released-released,held:!!withheld.isError,again:!!again.isError,calls:both()},
      {released:0,held:true,again:true,calls:before})
  })

  await t.test('the old server under the same context name again',async()=>{
    const before=both()
    await bind({first:'east',second:'west'})
    assert.equal((await read(east.uid,first)).isError,true)
    await delay(1000)
    assert.deepEqual(both(),before)
    assert.deepEqual(view().grants.filter(g=>g.source===first),[])
  })
})
