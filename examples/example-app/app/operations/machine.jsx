import {useEffect,useRef,useState} from 'react'

export function connectionName(value){
  return value.replace(/[^\p{L}\p{N} ._:@/-]/gu,' ').trim().slice(0,64)
}

export function Machine({session,feeds,open}){
  const [data,set]=useState()
  const [revision,refresh]=useState(0)
  const [search,filter]=useState('')
  const [app,select]=useState('')
  const send=session.send
  useEffect(()=>{
    let current=true
    set(undefined)
    send('feeds',{action:'machine'}).then(result=>{if(current)set(result)})
      .catch(()=>{if(current)set({error:true})})
    return ()=>{current=false}
  },[revision,send])
  const contexts=Object.entries(data?.contexts||{})
  const servers=data?.servers||[]
  const includes=(...parts)=>parts.join(' ').toLowerCase().includes(search.trim().toLowerCase())
  const clusters=contexts.filter(([key,label])=>(!app||app==='Kubernetes')&&includes(label,'Kubernetes',key==='lab'?'Local lab':'Kubeconfig'))
  const entries=servers.filter(s=>(!app||app===s.app)&&includes(s.app,s.label,s.transport,s.address))
  const unavailable=servers.filter(s=>s.problem).length
  const synced=feeds.sources.filter(s=>s.type==='mcp'&&s.state==='Synced').length
  const offline=feeds.state!=='Connected'
  return <section className="ivBox netRegistry machine" id="machine" aria-label="On this machine">
    <div className="opRow"><h2>On this machine</h2>
      <div className="opButtons"><button disabled={!data} onClick={()=>{select('');refresh(r=>r+1)}}>Rescan</button></div>
    </div>
    {!data?<p role="status">Checking local configuration…</p>:data.error?<p role="alert">Could not read local configuration. Reload the dashboard and try again.</p>:<>
      <div className="machineSummary">
        <code>{contexts.length} Kubernetes {contexts.length===1?'context':'contexts'}</code>
        <code>{servers.length} MCP {servers.length===1?'entry':'entries'}{unavailable?' · '+unavailable+' unavailable':''}</code>
        <code>{synced} MCP {synced===1?'server':'servers'} synced in workspace</code>
      </div>
      <p>Each app’s configuration is listed separately. Scanning starts no servers. Agents can discover tools only after a server syncs.</p>
      {data.issue&&<p role="alert">{data.issue}</p>}
      {data.issues.length>0&&<p role="alert">Could not read settings for {data.issues.join(', ')}.</p>}
      <div className="netControls">
        <input type="search" aria-label="Search configured sources" placeholder="Search contexts, servers or commands" value={search} onChange={e=>filter(e.target.value)}/>
        <select aria-label="Configuration source" value={app} onChange={e=>select(e.target.value)}>
          <option value="">All configurations</option>
          {['Kubernetes',...new Set(servers.map(s=>s.app))].map(source=><option key={source}>{source}</option>)}
        </select>
      </div>
      <div className="machineList" key={search+app}>
        {clusters.map(([key,label])=>{
          const watches=feeds.sources.filter(s=>s.context===key&&s.type==='k8s')
          return <div key={key} className="machineRow">
            <div><strong>{label}</strong><small>Kubernetes · {key==='lab'?'Local lab':'Kubeconfig'}</small></div>
            <code>{watches.length?watches.map(w=>w.address+' · '+w.state).join(', '):data.namespaces?.[key]||'default'}</code>
            <div className="opButtons"><button disabled={offline} onClick={()=>open({action:'add',choices:data,context:key})}>
              {watches.length?'Add watch':'Review context'}</button></div>
          </div>
        })}
        {entries.map(row=>{
          const source=feeds.sources.find(s=>s.machine===row.id)
          const active=source&&['Connecting','Synced'].includes(source.state)
          return <div key={row.id} className="machineRow">
            <div><strong>{row.label}</strong><small>{row.app} · {row.transport}</small></div>
            <code>{row.problem||row.address}</code>
            {active?<code data-state={source.state}>{source.state}</code>:row.problem?<small>Unavailable</small>:
              <div className="opButtons"><button disabled={offline} aria-label={'Review '+row.app+' '+row.label}
                onClick={()=>open({action:'connect',row,source})}>{source?'Reconnect':'Review'}</button></div>}
          </div>
        })}
        {!clusters.length&&!entries.length&&<p>{app||search?'No matching configurations.':'No local entries found. Use Connect source to add a server manually.'}</p>}
      </div>
    </>}
  </section>
}

export function Verified({chosen}){
  return <label className="gwTrust"><input type="checkbox" name="verified" defaultChecked={chosen}/>Only a supervised execution can read here. An agent that connects with a key is refused.</label>
}

export function ReviewServer({session,intent:{row,source},close}){
  const dialog=useRef()
  const [pending,wait]=useState(false)
  const [error,fail]=useState('')
  const local=row.transport==='stdio'
  useEffect(()=>{dialog.current.showModal()},[])
  async function submit(e){
    e.preventDefault()
    const form=new FormData(e.currentTarget)
    wait(true)
    try{
      await session.send('feeds',{action:'connect',config:{name:form.get('name'),id:row.id,version:row.version,confirmed:form.has('confirmed'),verified:form.has('verified')}})
      close()
      document.querySelector('.netRegistry')?.scrollIntoView({block:'start'})
    }catch(err){
      fail(err.status===422?'Settings changed or became unavailable. Cancel and rescan before connecting.':
        err.status===409?'Already connected, name in use or workspace full. Check My connections.':
        err.status===400?'Check the connection name and confirm your selection.':'Could not confirm connection. Check My connections before retrying.')
      wait(false)
    }
  }
  return <dialog className="netDialog gwDialog" ref={dialog} aria-label="Review MCP server"
    onCancel={e=>{e.preventDefault();if(!pending)close()}}>
    <form onSubmit={submit}>
      <code>{row.app} · {row.transport} · {row.address}</code>
      <h2>Connect {row.label}?</h2>
      <p>{local?'Starts a separate process as your user with the arguments and environment configured in '+row.app+'. Package runners may download and execute code. Review the full command in that app first.':
        'Contacts this endpoint over Streamable HTTP. Sign-in sessions from other apps are unavailable here.'}</p>
      <p>Lists tools now and every minute until disconnect or host restart. Agents share this connection and need separate approval for each new read scope.</p>
      <label>Connection name<input name="name" autoComplete="off" required maxLength={64} defaultValue={source?.name||connectionName(row.app+' / '+row.label)}/></label>
      <label className="gwTrust"><input type="checkbox" name="confirmed" required/>I trust this {local?'command and its configured settings':'endpoint'} and want to connect it.</label>
      <Verified chosen={source?.verified}/>
      {error&&<p role="alert">{error}</p>}
      <div className="opButtons"><button className="opPrimary" disabled={pending}>{pending?'Connecting…':local?'Start and connect':'Connect server'}</button>
        <button type="button" disabled={pending} onClick={close}>Cancel</button></div>
    </form>
  </dialog>
}
