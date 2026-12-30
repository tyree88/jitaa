import {useEffect,useState} from 'react'
import {useLocalModel} from './local-model'
import {ReadScope} from '../approvals/read-scope'
import {Button} from '../../ui/button'
import {Dialog} from '../../ui/dialog'
import {Check,Field} from '../../ui/field'

function AgentKey({credential,dynamic,done}){
  const [status,setStatus]=useState('')
  const endpoint=location.origin+'/ops/mcp'
  const env='export EA_MCP_GATEWAY='+endpoint+'\nexport EA_MCP_KEY='+credential
  return <>
    <h2>Connect your agent</h2>
    <p>Use the Python SDK or any MCP client with Streamable HTTP and a Bearer header. This key opens one session. Connect within 5 minutes. Each new access request waits up to 45 seconds for your approval. A denial or a timeout refuses that read for the rest of the session. The other reads go on.</p>
    <code>{endpoint}</code>
    <details><summary>Show one-time connection key</summary><pre>{credential}</pre></details>
    <p>Install from the repository root and provide the environment to your agent process only. Keep the key out of code, prompts and shell history.</p>
    <pre>python3 -m pip install ./sdk/python</pre>
    {dynamic&&<p>Give your agent the task in your app. Use tools/list for connected MCP reads. For Kubernetes, call discover_workloads and pass the returned source and UID to the read tool.</p>}
    <pre>{'from jitaa_client import Agent\n\nwith Agent() as agent:\n    tools = agent.list_tools()'+
      (dynamic?'\n    # Register these tools in your agent loop.\n    for tool in tools:\n        print(tool["name"], tool["inputSchema"])':'\n    result = agent.call_tool(tools[0]["name"])')}</pre>
    <div className="opButtons">
      <Button onClick={async()=>{
        try{await navigator.clipboard.writeText(env);setStatus('Copied EA_MCP_GATEWAY and EA_MCP_KEY')}
        catch{setStatus('Set EA_MCP_GATEWAY and EA_MCP_KEY with the endpoint and key above.')}
      }}>Copy environment</Button>
      <Button kind="primary" onClick={done}>Open live graph</Button>
    </div>
    <p role="status">{status}</p>
  </>
}

function Register({session,inventory,feeds,close,created,discover}){
  const [mode,setMode]=useState('external')
  const local=mode==='local'
  const model=useLocalModel(session,local)
  const [provider,setProvider]=useState('connected')
  const [credential,show]=useState()
  const [error,fail]=useState('')
  const [busy,wait]=useState(false)
  const [configured,setConfigured]=useState()
  useEffect(()=>{
    let current=true
    session.send('feeds',{action:'machine'}).then(data=>{
      if(current) setConfigured({count:data.servers.length,partial:data.issues.length>0})
    }).catch(()=>{if(current)setConfigured({partial:true})})
    return ()=>{current=false}
  },[session.send])
  const servers=feeds.sources.filter(s=>s.type==='mcp'&&s.state==='Synced')
  const watches=feeds.sources.filter(s=>s.type==='k8s'&&['Watching','Listed'].includes(s.state))
  const clusters=new Set(watches.map(s=>s.context))
  const lab=inventory.catalog&&!inventory.error
  if(lab) clusters.add('lab')
  const choices=[...servers,...watches,...(lab?[{id:'lab',name:'Local cluster',context:'lab'}]:[])]
  const tools=servers.find(s=>s.id===provider)?.records?.filter(t=>t.detail==='Read-only hint')||[]
  async function submit(e){
    e.preventDefault()
    const data=new FormData(e.currentTarget),form=Object.fromEntries(data)
    fail('')
    wait(true)
    try{
      const route=provider==='connected'?{local,discover:data.getAll('discover'),...(local&&{modelId:model.id,task:form.task})}:{
        server:provider,tool:form.tool,input:JSON.parse(form.args),
        fields:form.fields.split(',').map(v=>v.trim()),trusted:form.trusted==='on',
      }
      const result=await session.send('feeds',{action:'add',config:{type:'gateway',name:form.name,route}})
      if(result.credential) show(result.credential)
      else created()
    }catch(err){
      fail(err.status===422?'This model is unavailable. Reopen the dialog to refresh the model list.':
        err.status===409?'Use a unique name or remove an old connection.':
        err.status===400||err instanceof SyntaxError?'Check the agent name, task and tool settings.':
        'Could not confirm registration. Check Connections before retrying.')
    }finally{wait(false)}
  }
  return <Dialog className="gwDialog" label="Connect agent" busy={busy} close={close}>
    {credential?<AgentKey dynamic={provider==='connected'} credential={credential} done={created}/>:<form onSubmit={submit}>
      <code>MCP enforcement gateway</code>
      <h2>Connect an agent</h2>
      <div role="group" aria-label="Agent runtime" className="gwModes">
        <Button type="button" aria-pressed={!local} disabled={busy} onClick={()=>{setMode('external');fail('')}}>Bring my own agent</Button>
        <Button type="button" aria-pressed={local} disabled={busy} onClick={()=>{setMode('local');setProvider('connected');fail('')}}>Run locally</Button>
      </div>
      <p>{local?'Describe the task. The agent can request workload checks and read-only MCP tools from the connections that you choose below.':
        'Keep your agent and model in your application. Route calls through this gateway with the Python SDK or an MCP client. A key does not prove which process uses it, so this execution is session only.'}</p>
      <Field label="Agent name" name="name" autoComplete="off" required maxLength={64}/>
      {local && <Field label="Task" as="textarea" name="task" rows={3} maxLength={500} required placeholder="What should the agent investigate?"/>}
      {local && model.picker}
      {!local && servers.length>0 && <Field label="Discovery scope" as="select" value={provider} onChange={e=>setProvider(e.target.value)}>
        <option value="connected">The connections I choose</option>
        {servers.filter(s=>!s.verified).map(s=><option key={s.id} value={s.id}>Fixed tool · {s.name} · {s.address}</option>)}
      </Field>}
      {provider==='connected'?<>
        <code>{clusters.size} Kubernetes {clusters.size===1?'context':'contexts'} · {servers.length} synced MCP {servers.length===1?'server':'servers'}</code>
        {configured&&<p>{configured.count!==undefined&&<>{configured.count} MCP {configured.count===1?'entry':'entries'} configured on this machine. </>}
          {configured.partial&&'Some settings could not be read. '}Only synced servers can be chosen.</p>}
        <fieldset className="gwFind"><legend>What this agent can find</legend>
          {choices.map(s=><Check key={s.id} className="gwTrust" name="discover" value={s.id}>{s.name} · {s.address||s.context}</Check>)}
          <p>It sees the names in the connections that you choose here, and nothing of the others. The choice cannot change later.</p>
        </fieldset>
        <div className="opButtons"><Button type="button" disabled={busy} onClick={discover}>Find configured servers and contexts ↗</Button></div>
        <p>{!local&&'Give the agent its task in your application. '}Discovery uses synced workload identities and tool listings. You approve each new read scope before a live call.</p>
      </>:<>
        <Field label="Read tool" as="select" name="tool" required>{tools.map(t=><option key={t.name}>{t.name}</option>)}</Field>
        {!tools.length&&<p>No tools with a read-only hint. Choose another provider.</p>}
        <ReadScope/>
      </>}
      {provider!=='connected'&&<p>Approve the fixed read when requested. Access lasts up to 5 minutes or 20 calls.</p>}
      {error && <p role="alert">{error}</p>}
      <div className="opButtons">
        <Button kind="primary" disabled={busy||(local&&!model.id)||(provider!=='connected'&&!tools.length)}>
          {local?'Start agent':'Create connection key'}</Button>
        <Button type="button" onClick={close} disabled={busy}>Cancel</Button>
      </div>
    </form>}
  </Dialog>
}

export function ConnectAgent({session,feeds,inventory,focus}){
  const [open,set]=useState(false)
  const [sample,setSample]=useState('')
  async function addSample(){
    setSample('Adding…')
    try{
      await session.send('feeds',{action:'sample'})
      setSample('')
      focus('Live graph')
    }catch(err){setSample(err.status===409?'Remove an old connection first.':'Could not start the sample. Check Connections.')}
  }
  return <>
    {sample&&<span role="status">{sample}</span>}
    <Button disabled={feeds.state!=='Connected'||sample==='Adding…'} onClick={addSample}>Add sample agent</Button>
    <Button kind="primary" disabled={feeds.state!=='Connected'} onClick={()=>set(true)}>Connect agent</Button>
    {open && <Register {...{session,feeds,inventory}} close={()=>set(false)} discover={()=>{
      set(false)
      focus('Connections')
      requestAnimationFrame(()=>document.getElementById('machine')?.scrollIntoView({block:'start'}))
    }} created={()=>{set(false);focus('Live graph')}}/>}
  </>
}
