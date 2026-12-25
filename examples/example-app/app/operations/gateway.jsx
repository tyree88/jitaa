import {useLocalModel} from './model'
import {useEffect,useId,useLayoutEffect,useRef,useState} from 'react'
import {activity,assignments,direct,routedIds,standing} from './network.mjs'
import './gateway.css'

function Key({credential,dynamic,done}){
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
    <pre>{'from ephemeral_agents import Agent\n\nwith Agent() as agent:\n    tools = agent.list_tools()'+
      (dynamic?'\n    # Register these tools in your agent loop.\n    for tool in tools:\n        print(tool["name"], tool["inputSchema"])':'\n    result = agent.call_tool(tools[0]["name"])')}</pre>
    <div className="opButtons">
      <button onClick={async()=>{
        try{await navigator.clipboard.writeText(env);setStatus('Copied EA_MCP_GATEWAY and EA_MCP_KEY')}
        catch{setStatus('Set EA_MCP_GATEWAY and EA_MCP_KEY with the endpoint and key above.')}
      }}>Copy environment</button>
      <button className="opPrimary" onClick={done}>Open live graph</button>
    </div>
    <p role="status">{status}</p>
  </>
}

function ReadScope({remote}){
  return <>
    {remote?.inputs?.length>0&&<code>Advertised inputs · {remote.inputs.join(', ')}</code>}
    {remote?.outputs?.length>0&&<code>Advertised outputs · {remote.outputs.join(', ')}</code>}
        <label>Fixed tool arguments · JSON object<input name="args" required defaultValue="{}" maxLength={1024}/></label>
        <label>Allowed output fields · comma separated<input name="fields" required maxLength={512}/></label>
        <p>Use public, flat scalar arguments only. Only approve values safe to share with this server. Only the listed scalar fields from structuredContent can reach the agent.</p>
        <label className="gwTrust"><input type="checkbox" name="trusted" required/>I verified that this server and tool are trusted and read-only. A tool hint alone cannot guarantee that.</label>
  </>
}

function Register({session,inventory,feeds,close,created,discover}){
  const dialog=useRef()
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
  if(inventory.catalog&&!inventory.error) clusters.add('lab')
  const tools=servers.find(s=>s.id===provider)?.records?.filter(t=>t.detail==='Read-only hint')||[]
  useEffect(()=>{dialog.current.showModal()},[])
  async function submit(e){
    e.preventDefault()
    const form=Object.fromEntries(new FormData(e.currentTarget))
    fail('')
    wait(true)
    try{
      const route=provider==='connected'?{local,...(local&&{modelId:model.id,task:form.task})}:{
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
  return <dialog ref={dialog} className="netDialog gwDialog" aria-label="Connect agent"
    onCancel={e=>{e.preventDefault();if(!busy) close()}}>
    {credential?<Key dynamic={provider==='connected'} credential={credential} done={created}/>:<form onSubmit={submit}>
      <code>MCP enforcement gateway</code>
      <h2>Connect an agent</h2>
      <div role="group" aria-label="Agent runtime" className="gwModes">
        <button type="button" aria-pressed={!local} disabled={busy} onClick={()=>{setMode('external');fail('')}}>Bring my own agent</button>
        <button type="button" aria-pressed={local} disabled={busy} onClick={()=>{setMode('local');setProvider('connected');fail('')}}>Run locally</button>
      </div>
      <p>{local?'Describe the task. The agent can request workload checks and read-only MCP tools from your connected sources.':
        'Keep your agent and model in your application. Route calls through this gateway with the Python SDK or an MCP client.'}</p>
      <label>Agent name<input name="name" autoComplete="off" required maxLength={64}/></label>
      {local && <label>Task<textarea name="task" rows={3} maxLength={500} required placeholder="What should the agent investigate?"/></label>}
      {local && model.picker}
      {!local && servers.length>0 && <label>Discovery scope<select value={provider} onChange={e=>setProvider(e.target.value)}>
        <option value="connected">All connected Kubernetes and MCP sources</option>
        {servers.map(s=><option key={s.id} value={s.id}>Fixed tool · {s.name} · {s.address}</option>)}
      </select></label>}
      {provider==='connected'?<>
        <code>{clusters.size} Kubernetes {clusters.size===1?'context':'contexts'} · {servers.length} synced MCP {servers.length===1?'server':'servers'}</code>
        {configured&&<p>{configured.count!==undefined&&<>{configured.count} MCP {configured.count===1?'entry':'entries'} configured on this machine. </>}
          {configured.partial&&'Some settings could not be read. '}Only synced servers are available to this agent.</p>}
        <div className="opButtons"><button type="button" disabled={busy} onClick={discover}>Find configured servers and contexts ↗</button></div>
        <p>{!local&&'Give the agent its task in your application. '}Discovery uses synced workload identities and tool listings. You approve each new read scope before a live call.</p>
      </>:<>
        <label>Read tool<select name="tool" required>{tools.map(t=><option key={t.name}>{t.name}</option>)}</select></label>
        {!tools.length&&<p>No tools with a read-only hint. Choose another provider.</p>}
        <ReadScope/>
      </>}
      {provider!=='connected'&&<p>Approve the fixed read when requested. Access lasts up to 5 minutes or 20 calls.</p>}
      {error && <p role="alert">{error}</p>}
      <div className="opButtons">
        <button className="opPrimary" disabled={busy||(local&&!model.id)||(provider!=='connected'&&!tools.length)}>
          {local?'Start agent':'Create connection key'}</button>
        <button type="button" onClick={close} disabled={busy}>Cancel</button>
      </div>
    </form>}
  </dialog>
}

export function ConnectAgent({session,feeds,inventory,focus}){
  const [open,set]=useState(false)
  return <>
    <button className="opPrimary" disabled={feeds.state!=='Connected'} onClick={()=>set(true)}>Connect agent</button>
    {open && <Register {...{session,feeds,inventory}} close={()=>set(false)} discover={()=>{
      set(false)
      focus('Connections')
      requestAnimationFrame(()=>document.getElementById('machine')?.scrollIntoView({block:'start'}))
    }} created={()=>{set(false);focus('Live graph')}}/>}
  </>
}

function useNow(){
  const [now,set]=useState(Date.now)
  useEffect(()=>{
    const timer=setInterval(()=>set(Date.now()),1000)
    return ()=>clearInterval(timer)
  },[])
  return now
}

function Countdown({deadline}){
  const now=useNow()
  const remaining=Math.max(0,Math.ceil((deadline-now)/1000))
  return <code>{remaining?Math.floor(remaining/60)+':'+String(remaining%60).padStart(2,'0')+' left':'Time is over'}</code>
}

const given=inputs=>inputs?.length?' · Inputs '+inputs.join(', '):''

// The task text and the input values are not in the stream. They come only for this action and leave with it.
function Private({session,source}){
  const [shown,show]=useState()
  const [error,fail]=useState(false)
  const {execution,model,grants,scope}=source.gateway
  if(!model&&![...grants,...scope].some(r=>r.inputs?.length)) return null
  async function reveal(){
    fail(false)
    if(shown) return show()
    try{show(await session.send('feeds',{action:'reveal',id:source.id,execution}))}
    catch{fail(true)}
  }
  return <div className="gwPrivate">
    <button aria-expanded={!!shown} onClick={reveal}>{shown?'Hide':'Show'} task and input values</button>
    {shown?.task&&<p className="gwTask">{shown.task}</p>}
    {shown&&Object.entries(shown.inputs).map(([request,input])=><code key={request}>Request {request} {JSON.stringify(input)}</code>)}
    {error&&<p role="alert">Could not read the private values.</p>}
  </div>
}

function Over({children}){
  const text=useRef()
  useLayoutEffect(()=>text.current.focus(),[])
  return <p className="gwOver" tabIndex={-1} ref={text}>{children}</p>
}

// The row under the focus keeps its place after its item is gone, as a text without a control. So the focus is not lost,
// and no key that the owner presses now reaches the next row.
function Rows({items,row,over}){
  const [held,hold]=useState()
  const gone=held&&!items.some(item=>item.id===held.item.id)
  const focused=useRef()
  function settle(next){
    focused.current=next
    // Not while a mouse button is down: a row that goes at the press moves the target of the click.
    if(gone&&document.querySelector(':active')) window.addEventListener('mouseup',()=>setTimeout(()=>hold(focused.current)),{once:true})
    else hold(next)
  }
  function leave(e){
    if(document.hasFocus()&&!e.currentTarget.contains(e.relatedTarget)) settle()
  }
  return (gone?items.toSpliced(held.at,0,held.item):items).map((item,at)=><div key={item.id} onFocus={()=>settle({item,at})} onBlur={leave}>
    {gone&&item===held.item?<Over>{over(item)}</Over>:row(item)}</div>)
}

const did=r=>[r.actor,r.tool,r.connectionName,r.target,r.operation].filter(Boolean).join(' · ')
// What the agent does now, from the events of the gateway.
function Now({events,source}){
  const {open,last}=activity(events,source.id)
  return <div className="gwNow">
    {source.gateway.inFlight>0?open.map(r=><p key={r.call}><b>Now</b> {did(r)}</p>):
      <p>{last?'No call in flight · Last '+did(last):'No call yet'}</p>}
  </div>
}

// One approved request. It has its own limit, deadline and reference, and the owner can end it alone.
// It stays on the card until the authority confirms the end.
function Grant({grant:r,recipient,execution,busy,aside,end,marked}){
  const id=useId(),now=useNow()
  return <div className="gwGrant" aria-current={marked}>
  <details>
    <summary>{standing(r,now)} · {r.connection} · {r.tool} · {r.target} {marked&&<b>Selected</b>} <Countdown deadline={r.deadline}/></summary>
    {r.uid&&<code>Workload {r.uid}</code>}
    <code>Source {r.source}</code>
    <code>Read {r.tool}{given(r.inputs)} → {r.fields.join(', ')}</code>
    <code>Results go to {recipient} · Up to {r.reads} calls</code>
    <code>Execution {execution}</code>
    <code>Request {r.request}</code>
    <code>Assignment {r.assignment}</code>
  </details>
  <button className="gwRevoke" aria-describedby={id+' '+aside} aria-label={(busy?'Ending':'End assignment')+' · '+r.tool+' · '+r.connection+' · '+r.target} aria-disabled={busy} onClick={end}>
    {busy?'Ending…':'End assignment · '+r.tool}</button>
  <small id={id}>Ends only {recipient} → gateway → {r.connection} · {r.tool} · {r.target}</small>
  </div>
}

// The one request that waits for the owner. Its controls name it, so they never decide the next one.
function Request({request:g,name,busy,connected,hold,marked,decide}){
  const pending=g.state==='Needs approval',off=!!busy||!connected||!!hold||!pending
  function approve(e){
    e.preventDefault()
    if(!off) decide('approve',{request:g.id,form:g.remote&&new FormData(e.currentTarget)})
  }
  return <form className="gwScope" onSubmit={approve} aria-label={'Request '+g.requestedTool+' of '+name}>
    <b>Requested {g.requestedTool}{marked&&' · Selected'}</b>
    <p>{name} called {g.requestedTool} on {g.connection||g.target}. The first use of a read in an execution needs your approval. The agent gave no reason.</p>
    <span>Only this tool and target · Up to 20 calls · 5 minutes from this approval</span>
    <code>Results go to {name} · Execution {g.execution} · Request {g.id}</code>
    {g.uid&&<code>{g.connection!==g.context&&g.connection+' · '}{g.context} · {g.target} · UID {g.uid}</code>}
    {g.remote?<div className="gwReview">
      <strong>{g.connection} · {g.target}</strong>
      <ReadScope remote={g.remote}/>
    </div>:g.scope.map(r=><code key={r.tool}>{r.tool}{given(r.inputs)} → {r.projection.join(', ')}</code>)}
    {hold&&<p>{hold}</p>}
    <div className="opButtons">
      <button className="opPrimary" aria-disabled={off}>Approve access</button>
      <button type="button" aria-disabled={!!busy||!pending} onClick={()=>{if(!busy&&pending) decide('deny',{request:g.id})}}>Deny request</button>
    </div>
  </form>
}

function Access({session,source,connected,events,selection={},select,hold}){
  const [error,fail]=useState('')
  const [busy,wait]=useState('')
  const aside=useId()
  const {name,gateway:g,state}=source
  const waiting=['Needs approval','Approving'].includes(state)
  const chosen=selection.source===source.id
  async function decide(decision,{request,form,assignment}={}){
    fail('')
    wait(assignment??decision)
    try{
      const scope=form?{server:g.remote.server,tool:g.remote.tool,input:JSON.parse(form.get('args')),
        fields:form.get('fields').split(',').map(s=>s.trim()),trusted:form.get('trusted')==='on'}:undefined
      await session.send('feeds',{action:'decision',decision,id:source.id,execution:g.execution,request,assignment,scope})
    }catch(err){fail(err.status===400||err instanceof SyntaxError?'Check the inputs and allowed fields.':
      err.status===409?'Refused. It is over or changed, or the engine did not allow it. Nothing else was affected.':
      'Decision unconfirmed. Check the latest gateway state.')}
    finally{wait('')}
  }
  const short=item=>[item.tool||item.requestedTool,item.connection,item.target].filter(Boolean).join(' · ')
  return <article className="gwAccess" data-state={state} aria-label={name+' gateway'} aria-current={chosen}>
    <div className="opRow">
      <div className="gwName">
        <b>{name}</b><span>{state}</span>{chosen&&<b>Selected</b>}
        <code>{g.model?'Local · '+g.model:'External agent'}</code>
        {g.deadline&&<Countdown deadline={g.deadline}/>}
      </div>
      <div className="opButtons">
        <code>{g.calls} {g.calls===1?'call':'calls'} · {g.inFlight} {waiting?'waiting':'in flight'}</code>
        {select&&<button aria-pressed={chosen} aria-label={'Select '+name} onClick={()=>select(chosen?{}:{source:source.id})}>{chosen?'Selected':'Select'}</button>}
        {!g.closed && <button className="gwRevoke" aria-describedby={aside} aria-disabled={busy==='revoke'} onClick={()=>{if(busy!=='revoke') decide('revoke')}}>
          {busy==='revoke'?'Ending execution…':'End execution'}</button>}
      </div>
    </div>
    <Now events={events} source={source}/>
    <Private session={session} source={source}/>
    <div className="gwTarget"><strong>{g.connection&&!g.uid&&!g.remote&&g.connection+' · '}{g.target}</strong>{g.sample&&<span>
      Last read · {g.sampleTarget} · {g.sample} · {new Date(g.sampleAt).toISOString().slice(11,19)} UTC
    </span>}
      {state==='Active' && <code>{g.invoked} invoked · {g.released} released</code>}</div>
    <Rows items={g.grants?.map(r=>({...r,id:r.request}))||[]} over={r=>short(r)+' · Assignment '+r.assignment+' is over'} row={r=>
      <Grant grant={r} recipient={name} execution={g.execution} aside={aside} marked={!!selection.source&&r.source===selection.source}
        busy={busy===r.assignment} end={()=>{if(busy!==r.assignment) decide('end',{assignment:r.assignment})}}/>}/>
    <Rows items={waiting?[{...g,state,id:g.request}]:[]} over={r=>short(r)+' · Request '+r.id+(g.grants?.some(a=>a.request===r.id)?' is approved':' is over')} row={r=>
      <Request request={r} {...{name,busy,connected,hold,decide}} marked={!!selection.source&&r.requestedSource===selection.source}/>}/>
    {!g.closed&&<p id={aside} className="gwAside">End stops only what goes through the gateway. {direct}</p>}
    {error&&<p role="alert">{error}</p>}
  </article>
}

function Assignments({feeds,selection,open}){
  useNow() // An assignment can reach its deadline without an event.
  const routes=selection.source&&routedIds(feeds.events,feeds.sources,selection.source)
  const known=assignments(feeds).filter(a=>!routes||a.source===selection.source||routes.has(a.assignment))
  return known.length>0&&<details className="gwResult" open={open}>
    <summary>Assignments · {known.length} · Last confirmed by the engine and live state</summary>
    {known.map(a=><div className="gwAssigned" key={a.assignment}><code>{a.assignment}</code> {feeds.sources.find(s=>s.id===a.source)?.name}{a.tool&&' · '+a.tool}
      {' · Last confirmed '}{a.confirmed==='unknown'?'unknown':a.confirmed.phase+' at '+new Date(a.confirmed.at).toISOString()}
      {' · Live state '}{a.live}</div>)}
  </details>
}

export function GatewayAccess({session,feeds,selection={},select,panel,hold}){
  const agents=feeds.sources.filter(s=>s.gateway?.execution)
  return <section className="gwAgents" aria-label="Gateway access">
    {agents.filter(s=>s.gateway.problem).map(s=>
      <p key={s.id} role="alert">{s.name} · {s.gateway.problem}</p>)}
    <Rows items={agents.filter(s=>!s.gateway.closed)} over={s=>s.name+' · Execution '+s.gateway.execution+' is over'} row={s=>
      <Access source={s} connected={feeds.state==='Connected'} events={feeds.events} {...{session,selection,select,hold}}/>}/>
    {agents.filter(s=>s.gateway.closed&&s.gateway.model&&s.gateway.sample).map(s=>
      <details className="gwResult" key={s.id}>
        <summary>{s.name} · {s.state} · Last read · {s.gateway.sampleTarget} · {s.gateway.sample}</summary>
        <Private session={session} source={s}/>
        {feeds.events.filter(e=>e.execution===s.gateway.execution&&e.measurement).reverse().map(e=>
          <div key={e.seq}><code>{e.target} · {e.tool}</code> {e.measurement}</div>)}
      </details>)}
    <Assignments {...{feeds,selection}} open={panel==='Assignments'}/>
  </section>
}
