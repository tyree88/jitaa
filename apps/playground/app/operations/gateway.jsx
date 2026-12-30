import {useLocalModel} from './model'
import {useEffect,useId,useLayoutEffect,useRef,useState} from 'react'
import {advise,ask,told} from './authority.mjs'
import {activity,assignments,called,cut,direct,ending,routedIds,standing} from './network.mjs'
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
  const lab=inventory.catalog&&!inventory.error
  if(lab) clusters.add('lab')
  const choices=[...servers,...watches,...(lab?[{id:'lab',name:'Local cluster',context:'lab'}]:[])]
  const tools=servers.find(s=>s.id===provider)?.records?.filter(t=>t.detail==='Read-only hint')||[]
  useEffect(()=>{dialog.current.showModal()},[])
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
  return <dialog ref={dialog} className="netDialog gwDialog" aria-label="Connect agent"
    onCancel={e=>{e.preventDefault();if(!busy) close()}}>
    {credential?<Key dynamic={provider==='connected'} credential={credential} done={created}/>:<form onSubmit={submit}>
      <code>MCP enforcement gateway</code>
      <h2>Connect an agent</h2>
      <div role="group" aria-label="Agent runtime" className="gwModes">
        <button type="button" aria-pressed={!local} disabled={busy} onClick={()=>{setMode('external');fail('')}}>Bring my own agent</button>
        <button type="button" aria-pressed={local} disabled={busy} onClick={()=>{setMode('local');setProvider('connected');fail('')}}>Run locally</button>
      </div>
      <p>{local?'Describe the task. The agent can request workload checks and read-only MCP tools from the connections that you choose below.':
        'Keep your agent and model in your application. Route calls through this gateway with the Python SDK or an MCP client. A key does not prove which process uses it, so this execution is session only.'}</p>
      <label>Agent name<input name="name" autoComplete="off" required maxLength={64}/></label>
      {local && <label>Task<textarea name="task" rows={3} maxLength={500} required placeholder="What should the agent investigate?"/></label>}
      {local && model.picker}
      {!local && servers.length>0 && <label>Discovery scope<select value={provider} onChange={e=>setProvider(e.target.value)}>
        <option value="connected">The connections I choose</option>
        {servers.filter(s=>!s.verified).map(s=><option key={s.id} value={s.id}>Fixed tool · {s.name} · {s.address}</option>)}
      </select></label>}
      {provider==='connected'?<>
        <code>{clusters.size} Kubernetes {clusters.size===1?'context':'contexts'} · {servers.length} synced MCP {servers.length===1?'server':'servers'}</code>
        {configured&&<p>{configured.count!==undefined&&<>{configured.count} MCP {configured.count===1?'entry':'entries'} configured on this machine. </>}
          {configured.partial&&'Some settings could not be read. '}Only synced servers can be chosen.</p>}
        <fieldset className="gwFind"><legend>What this agent can find</legend>
          {choices.map(s=><label className="gwTrust" key={s.id}><input type="checkbox" name="discover" value={s.id}/>{s.name} · {s.address||s.context}</label>)}
          <p>It sees the names in the connections that you choose here, and nothing of the others. The choice cannot change later.</p>
        </fieldset>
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
    <button disabled={feeds.state!=='Connected'||sample==='Adding…'} onClick={addSample}>Add sample agent</button>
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
  if(!model&&![...grants.filter(r=>r.request),...scope].some(r=>r.inputs?.length)) return null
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
function Now({events,source,unknown}){
  const {open,last}=activity(events,source.id)
  return <div className="gwNow">
    {unknown?last&&<p>Last known · {did(last)}</p>:source.gateway.inFlight>0?open.map(r=><p key={r.call}><b>Now</b> {did(r)}</p>):
      <p>{last?'No call in flight · Last '+did(last):'No call yet'}</p>}
  </div>
}

const listed=(rows,feeds)=>rows.map(a=>(a.delegation?'allowance':a.tool)+' of '+called(feeds,a.execution)+(a.waiting?' (waiting)':'')).join(', ')

// The owner lets this agent ask for grants of one approved read for others. The engine checks each of those requests.
function Pass({grant:r,name,others,allowance,off,busy,allow}){
  const done=r.passed // One allowance for each read, also after its end
  function submit(e){
    e.preventDefault()
    const form=new FormData(e.currentTarget)
    if(!off&&!busy&&!done) allow({recipients:form.getAll('to'),...Object.fromEntries(['grants','reads','seconds'].map(k=>[k,Number(form.get(k))]))})
  }
  return <details className="gwPass">
    <summary>{allowance?'Can be passed on':done?'Was passed on':'Let '+name+' pass on'} · {r.tool} · {r.connection}</summary>
    <form onSubmit={submit} aria-label={'Delegation of '+r.tool+' by '+name}>
      <p>{name} can then ask for a grant of this read for the agents that you choose. Nobody else can use it, and they cannot pass it on.</p>
      <fieldset><legend>Agents</legend>{others.map(s=><label key={s.id}><input type="checkbox" name="to" value={s.gateway.execution}/>{s.name}</label>)}
        {!others.length&&<p>No other agent is open.</p>}</fieldset>
      <label>Grants<input type="number" name="grants" min="1" max="255" defaultValue="1" required/></label>
      <label>Calls together<input type="number" name="reads" min="1" max="1000" defaultValue="5" required/></label>
      <label>Seconds<input type="number" name="seconds" min="1" max="300" defaultValue="120" required/></label>
      <button aria-disabled={off||busy||done}>{allowance?'Delegation allowed':done?'Delegation is over':'Allow delegation'}</button>
    </form>
  </details>
}

// Permission to ask, and no permission to read. Its end takes every grant below it along.
function Allowance({allowance:r,name,feeds,below,busy,unknown,end}){
  const id=useId(),now=useNow()
  return <div className="gwGrant">
    <details>
      <summary>{unknown??standing(r,feeds.decisions,now)} · Delegation of {r.tool} · {r.connection} to {r.recipients.map(to=>called(feeds,to)).join(', ')} {!unknown&&<Countdown deadline={r.deadline}/>}</summary>
      <code>Up to {r.grants} {r.grants===1?'grant':'grants'} · {r.reads} calls together</code>
      <code>From assignment {r.read}</code>
      <code>Allowance {r.assignment}</code>
    </details>
    <button className="gwRevoke" aria-describedby={id} aria-label={(busy?'Ending':'End allowance')+' · '+r.tool+' · '+name} aria-disabled={busy} onClick={end}>
      {busy?'Ending…':'End allowance · '+r.tool}</button>
    <small id={id}>{unknown?'What is below it now is not known.':below.length?'Ends this allowance and below it '+listed(below,feeds)+'.':'Ends this allowance. No grant is open below it.'} An own read of {name} is not affected.</small>
  </div>
}

// One approved request. It has its own limit, deadline and reference, and the owner can end it alone.
// It stays on the card until the authority confirms the end.
function Grant({grant:r,decisions,recipient,execution,busy,aside,end,marked,unknown,by,children}){
  const id=useId(),now=useNow()
  return <div className="gwGrant" aria-current={marked}>
  <details>
    <summary>{unknown??standing(r,decisions,now)} · {r.connection} · {r.tool} · {r.target} {r.upstream&&'· Delegated by '+by} {marked&&<b>Selected</b>} {!unknown&&<Countdown deadline={r.deadline}/>}</summary>
    {r.uid&&<code>Workload {r.uid}</code>}
    <code>Source {r.source}</code>
    <code>Read {r.tool}{given(r.inputs)} → {r.fields.join(', ')}</code>
    <code>Results go to {recipient} · Up to {r.reads} calls</code>
    <code>Execution {execution}</code>
    {r.request&&<code>Request {r.request}</code>}
    {r.upstream&&<code>Allowance {r.upstream}</code>}
    <code>Assignment {r.assignment}</code>
  </details>
  <button className="gwRevoke" aria-describedby={id+' '+aside} aria-label={(busy?'Ending':'End assignment')+' · '+r.tool+' · '+r.connection+' · '+r.target} aria-disabled={busy} onClick={end}>
    {busy?'Ending…':'End assignment · '+r.tool}</button>
  <small id={id}>Ends only {recipient} → gateway → {r.connection} · {r.tool} · {r.target}</small>
  {children}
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

function Access({session,source,feeds,selection={},select,hold}){
  const [error,fail]=useState('')
  const [busy,wait]=useState('')
  const aside=useId()
  const {name,gateway:g,state}=source
  const {events}=feeds,connected=feeds.state==='Connected',unknown=cut(feeds)
  const ends=ending(feeds,source),off=!connected||!!hold
  const requester=r=>(asked=>!asked||asked==='unknown'?'an agent that no record names':called(feeds,asked))(assignments(feeds).find(a=>a.assignment===r.assignment)?.requester)
  const waiting=['Needs approval','Approving'].includes(state)
  const chosen=selection.source===source.id
  // The session is still open, but nothing that the owner approved is left in it.
  const ended=!unknown&&state==='Connected'&&!g.grants?.length&&!g.allowances?.length&&assignments(feeds).some(a=>a.execution===g.execution)
  async function decide(decision,{request,form,assignment,terms}={}){
    fail('')
    wait(terms?decision+assignment:assignment??decision)
    try{
      const scope=form?{server:g.remote.server,tool:g.remote.tool,input:JSON.parse(form.get('args')),
        fields:form.get('fields').split(',').map(s=>s.trim()),trusted:form.get('trusted')==='on'}:undefined
      await session.send('feeds',{action:'decision',decision,id:source.id,execution:g.execution,request,assignment,scope,...terms})
    }catch(err){fail(err.status===400||err instanceof SyntaxError?'Check the inputs and allowed fields.':
      err.status===401?'Operator session expired. Sign in again. Existing grants were not revoked.':
      err.status===403?'Principal not authorized for this workspace. Existing grants were not revoked.':
      err.status===503&&err.revoked===false?(err.message||'Principal verifier unavailable. Existing grants were not revoked.'):
      err.status===409?'Refused. It is over or changed, or the engine did not allow it. Nothing else was affected.':
      'Decision unconfirmed. Check the latest gateway state.')}
    finally{wait('')}
  }
  const short=item=>[item.tool||item.requestedTool,item.connection,item.target].filter(Boolean).join(' · ')
  return <article className="gwAccess" data-state={unknown?undefined:ended?'Access ended':state} aria-label={name+' gateway'} aria-current={chosen}>
    <div className="opRow">
      <div className="gwName">
        <b>{name}</b><span>{unknown??(ended?'Access ended · agent still Connected':state)}</span>{chosen&&<b>Selected</b>}
        <code>{(g.model?'Local · '+g.model:'External agent')+(g.supervised?' · Supervised':' · Session only')}</code>
        {g.deadline&&!unknown&&!ended&&<Countdown deadline={g.deadline}/>}
      </div>
      <div className="opButtons">
        <code>{g.calls} {g.calls===1?'call':'calls'} · {g.inFlight} {waiting?'waiting':'in flight'}</code>
        {select&&<button aria-pressed={chosen} aria-label={'Select '+name} onClick={()=>select(chosen?{}:{source:source.id})}>{chosen?'Selected':'Select'}</button>}
        {!g.closed && <button className="gwRevoke" aria-describedby={aside} aria-disabled={busy==='revoke'} onClick={()=>{if(busy!=='revoke') decide('revoke')}}>
          {busy==='revoke'?'Ending execution…':'End execution'}</button>}
      </div>
    </div>
    <Now {...{events,source,unknown}}/>
    <Private session={session} source={source}/>
    <div className="gwTarget"><strong>{g.connection&&!g.uid&&!g.remote&&g.connection+' · '}{g.target}</strong>{g.sample&&<span>
      Last read · {g.sampleTarget} · {g.sample} · {new Date(g.sampleAt).toISOString().slice(11,19)} UTC
    </span>}
      {state==='Active' && <code>{g.invoked} invoked · {g.released} released</code>}</div>
    <Rows items={g.grants?.map(r=>({...r,id:r.request??r.assignment}))||[]} over={r=>short(r)+' · Assignment '+r.assignment+' is over'} row={r=>
      <Grant grant={r} decisions={feeds.decisions} recipient={name} execution={g.execution} aside={aside} marked={!!selection.source&&r.source===selection.source}
        unknown={unknown} by={requester(r)}
        busy={busy===r.assignment} end={()=>{if(busy!==r.assignment) decide('end',{assignment:r.assignment})}}>
        {g.engineTask&&!r.upstream&&<Pass grant={r} {...{name,off}} allowance={g.allowances?.find(a=>a.read===r.assignment)}
          others={feeds.sources.filter(s=>s.id!==source.id&&s.gateway?.execution&&!s.gateway.closed)} busy={busy==='delegate'+r.assignment}
          allow={terms=>decide('delegate',{assignment:r.assignment,terms})}/>}
      </Grant>}/>
    <Rows items={g.allowances?.map(r=>({...r,id:r.assignment}))||[]} over={r=>'Delegation of '+r.tool+' · Allowance '+r.assignment+' is over'} row={r=>
      <Allowance allowance={r} {...{name,feeds,unknown}} below={ends.filter(a=>a.upstream===r.assignment)}
        busy={busy===r.assignment} end={()=>{if(busy!==r.assignment) decide('end',{assignment:r.assignment})}}/>}/>
    <Rows items={waiting?[{...g,state,id:g.request}]:[]} over={r=>short(r)+' · Request '+r.id+(g.grants?.some(a=>a.request===r.id)?' is approved':' is over')} row={r=>
      <Request request={r} {...{name,busy,connected,hold,decide}} marked={!!selection.source&&r.requestedSource===selection.source}/>}/>
    {!g.closed&&(g.engineTask!==undefined||ends.length>0)&&<p className="gwAside">{g.engineTask?'Task '+g.engineTask+'. ':g.engineTask===null?'This engine has no tasks and no delegation. ':'No task of its own yet. '}
      End execution ends {unknown?'what is open then. That is not known now.':ends.length?listed(ends,feeds)+'.':'no open assignment.'}</p>}
    {!g.closed&&<p id={aside} className="gwAside">End stops only what goes through the gateway. {direct}</p>}
    {error&&<p role="alert">{error}</p>}
  </article>
}

function Assignments({feeds,selection,open}){
  useNow() // An assignment can reach its deadline without an event.
  const routes=selection.source&&routedIds(feeds.events,feeds.sources,selection.source)
  const all=assignments(feeds),chosen=all.filter(a=>!routes||a.source===selection.source||routes.has(a.assignment))
  // With what is above and below them, also when another agent holds it.
  const known=all.filter(a=>chosen.some(b=>b===a||b.upstream===a.assignment||a.upstream===b.assignment))
  const tasks=new Map(known.map(a=>[a.task,[]]))
  // Each grant below its allowance. One whose allowance has no record here stands alone and says so.
  const under=a=>known.some(b=>b.assignment===a.upstream)
  for(const a of known) if(!under(a)) tasks.get(a.task).push(a,...known.filter(b=>b.upstream===a.assignment))
  return known.length>0&&<details className="gwResult" open={open}>
    <summary>Assignments · {known.length} · Last confirmed by the engine and live state</summary>
    {[...tasks].map(([task,rows])=><section key={task} aria-label={task===null?'No tasks':'Task '+task}>
      <b>{task===null?'This engine has no tasks and no delegation':task==='unknown'?'Task not known':'Task '+task}</b>
      {rows.map(a=><div className="gwAssigned" data-below={under(a)} key={a.assignment}><code>{a.assignment}</code> {feeds.sources.find(s=>s.id===a.source)?.name}{a.tool&&' · '+a.tool}
      {a.delegation&&' · Allowance to delegate'}
      {a.upstream==='unknown'?' · What is above it is not known':a.upstream&&' · Under allowance '+a.upstream+(under(a)?'':', whose records are not known')+' · Asked for by '+called(feeds,a.requester)}
      {' · Last confirmed '}{a.confirmed==='unknown'?'unknown':a.confirmed.phase+' at '+new Date(a.confirmed.at).toISOString()}
      {' · Live state '}{cut(feeds)??a.live}</div>)}
    </section>)}
  </details>
}

// What the records prove about the selection, or about all. The words come from code, and the advice ends nothing.
function Facts({feeds,selection}){
  useNow() // A deadline can pass without an event.
  const source=feeds.sources.find(s=>s.id===selection.source),execution=source?.gateway?.execution
  const {facts,limits}=ask(feeds,source&&(execution?{execution}:{resource:source.id}))
  const held=execution?facts.find(f=>f.fact==='holds').value:[]
  const advice=held!=='unknown'&&held.length>0&&advise(feeds,held.map(r=>r.assignment))
  return <>
    {advice&&<p className="gwAdvice">Narrowest end of all this access. {advice.problem??told(feeds,[advice.fact])[0].text}</p>}
    {told(feeds,facts).map(f=><div className="gwFact" key={[f.execution,f.assignment,f.resource,f.fact].join()}>{f.text}<br/><small>{f.cited.join(' · ')||'No record'}</small></div>)}
    {limits.map(text=><p key={text}>{text}</p>)}
  </>
}

function AccessFacts(props){
  const [open,setOpen]=useState(false)
  return <details className="gwResult" aria-label="Access facts" onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary>Who can do what now, and the record of each fact</summary>
    {open&&<Facts {...props}/>}
  </details>
}

export function GatewayAccess({session,feeds,selection={},select,panel,hold}){
  const agents=feeds.sources.filter(s=>s.gateway?.execution)
  return <section className="gwAgents" aria-label="Gateway access">
    {agents.filter(s=>s.gateway.problem).map(s=>
      <p key={s.id} role="alert">{s.name} · {s.gateway.problem}</p>)}
    <Rows items={agents.filter(s=>!s.gateway.closed)} over={s=>s.name+' · Execution '+s.gateway.execution+' is over'} row={s=>
      <Access source={s} {...{session,feeds,selection,select,hold}}/>}/>
    {agents.filter(s=>s.gateway.closed&&s.gateway.model&&s.gateway.sample).map(s=>
      <details className="gwResult" key={s.id}>
        <summary>{s.name} · {s.state} · Last read · {s.gateway.sampleTarget} · {s.gateway.sample}</summary>
        <Private session={session} source={s}/>
        {feeds.events.filter(e=>e.execution===s.gateway.execution&&e.measurement).reverse().map(e=>
          <div key={e.seq}><code>{e.target} · {e.tool}</code> {e.measurement}</div>)}
      </details>)}
    <Assignments {...{feeds,selection}} open={panel==='Assignments'}/>
    {agents.length>0&&<AccessFacts {...{feeds,selection}}/>}
  </section>
}
