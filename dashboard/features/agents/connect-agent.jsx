import {useEffect,useState} from 'react'
import {useLocalModel} from './local-model'
import {AgentKey} from './agent-key'
import {ReadScope} from '../approvals/read-scope'
import {Button} from '../../ui/button'
import {Dialog} from '../../ui/dialog'
import {Check,Field} from '../../ui/field'

function Register({session,inventory,feeds,close,created,discover}){
  const [mode,setMode]=useState('external')
  const local=mode==='local'
  const model=useLocalModel(session,local)
  const [provider,setProvider]=useState('connected')
  const [credential,show]=useState()
  const [error,fail]=useState('')
  const [busy,wait]=useState(false)
  const [configured,setConfigured]=useState()
  const deployed=session.auth?.deployed
  const [key,setKey]=useState(deployed?'app':'run')
  const app=!local&&provider==='connected'&&key==='app'
  useEffect(()=>{
    if(deployed) return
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
      const result=await session.send('feeds',{action:'add',config:app?{type:'app',name:form.name,discover:route.discover}:{type:'gateway',name:form.name,route}})
      if(result.credential||result.token) show(result.credential||result.token)
      else created()
    }catch(err){
      fail(err.status===422?'This model is unavailable. Reopen the dialog to refresh the model list.':
        err.status===409?'Use a unique name or remove an old connection.':
        err.status===400||err instanceof SyntaxError?'Check the agent name, task and tool settings.':
        'Could not confirm registration. Check Connections before retrying.')
    }finally{wait(false)}
  }
  return <Dialog className="gwDialog" label="Connect agent" busy={busy} close={close}>
    {credential?<AgentKey app={app} dynamic={provider==='connected'} credential={credential} done={created}/>:<form onSubmit={submit}>
      <code>MCP enforcement gateway</code>
      <h2>Connect an agent</h2>
      {!deployed&&<div role="group" aria-label="Agent runtime" className="gwModes">
        <Button type="button" aria-pressed={!local} disabled={busy} onClick={()=>{setMode('external');fail('')}}>Bring my own agent</Button>
        <Button type="button" aria-pressed={local} disabled={busy} onClick={()=>{setMode('local');setProvider('connected');fail('')}}>Run locally</Button>
      </div>}
      <p>{local?'Describe the task. The agent can request workload checks and read-only MCP tools from the connections that you choose below.':
        'Keep your agent and model in your application. Route calls through this gateway with the Python SDK or an MCP client. A key does not prove which process uses it, so this execution is session only.'}</p>
      <Field label="Agent name" name="name" autoComplete="off" required maxLength={64}/>
      {local && <Field label="Task" as="textarea" name="task" rows={3} maxLength={500} required placeholder="What should the agent investigate?"/>}
      {local && model.picker}
      {!local && servers.length>0 && <Field label="Discovery scope" as="select" value={provider} onChange={e=>setProvider(e.target.value)}>
        <option value="connected">The connections I choose</option>
        {servers.filter(s=>!s.verified).map(s=><option key={s.id} value={s.id}>Fixed tool · {s.name} · {s.address}</option>)}
      </Field>}
      {!local&&provider==='connected'&&<>
        <Field label="Connection key" as="select" value={key} onChange={e=>setKey(e.target.value)}>
          <option value="app">Lasting key · an app that connects again and again</option>
          <option value="run">One-time key · one run, within 5 minutes</option>
        </Field>
        {app&&<p>The key works until you disconnect the app or issue a new one. It gives no access: each process asks for its own reads, and you approve them.</p>}
      </>}
      {provider==='connected'?<>
        <code>{!deployed&&clusters.size+' Kubernetes '+(clusters.size===1?'context':'contexts')+' · '}{servers.length} synced MCP {servers.length===1?'server':'servers'}</code>
        {configured&&<p>{configured.count!==undefined&&<>{configured.count} MCP {configured.count===1?'entry':'entries'} configured on this machine. </>}
          {configured.partial&&'Some settings could not be read. '}Only synced servers can be chosen.</p>}
        <fieldset className="gwFind"><legend>What this agent can find</legend>
          {choices.filter(s=>!app||s.id!=='lab').map(s=><Check key={s.id} className="gwTrust" name="discover" value={s.id}>{s.name} · {s.address||s.context}</Check>)}
          <p>It sees the names in the connections that you choose here, and nothing of the others. The choice cannot change later.</p>
        </fieldset>
        <div className="opButtons"><Button type="button" disabled={busy} onClick={discover}>{deployed?'Connect a source first':'Find configured servers and contexts'} ↗</Button></div>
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
      focus('Access')
    }catch(err){setSample(err.status===409?'Could not add it. Remove a connection first: a workspace has room for 16, and one named Sample orders can be in the way.':'Could not start the sample. Check Connections.')}
  }
  return <>
    {sample&&<span role="status">{sample}</span>}
    <Button disabled={feeds.state!=='Connected'||sample==='Adding…'} onClick={addSample}>Add sample agent</Button>
    <Button kind="primary" disabled={feeds.state!=='Connected'} onClick={()=>set(true)}>Connect agent</Button>
    {open && <Register {...{session,feeds,inventory}} close={()=>set(false)} discover={()=>{
      set(false)
      focus('Connections')
      requestAnimationFrame(()=>document.getElementById('machine')?.scrollIntoView({block:'start'}))
    }} created={()=>{set(false);focus('Access')}}/>}
  </>
}
