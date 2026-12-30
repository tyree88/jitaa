import {useEffect,useState} from 'react'
import {Registry} from './registry'
import {recordSync} from './sync.mjs'
import {Badge} from '../../ui/badge'
import {Button} from '../../ui/button'

const time = at=>new Date(at).toISOString().slice(11,23)+' UTC'

const external = {
  a2a:['A2A agent','Agent card · Skills','EA_A2A_CARD_URL','A trusted A2A v1 agent card URL. Only the public card is fetched.'],
  mcp:['MCP server','Streamable HTTP · Tools','EA_MCP_URL','A trusted Streamable HTTP endpoint. Sync lists tools without invoking them.'],
  agentcore:['Amazon Bedrock AgentCore','Managed runtimes · Proved with a fixture only','EA_AGENTCORE_REGION + EA_AGENTCORE_PROFILE','A region and a local AWS profile with permission to list agent runtimes.'],
}

export function useCatalog(session,enabled) {
  const [state,record] = useState({history:[]})
  const [loading,setLoading] = useState(true)
  const [revision,refresh] = useState(0)
  useEffect(()=>{
    if (!enabled) return
    let current=true
    let timer
    async function sync(first=false) {
      if (first || !document.hidden) {
        setLoading(true)
        try {
          const result=await session.send('workloads',{run:session.run})
          if (current) record(prev=>recordSync(prev,result,session.run))
        } catch {
          const failedAt=Date.now()
          if(current) record(prev=>recordSync(prev,null,session.run,failedAt))
        }
        finally { if(current) setLoading(false) }
      }
      if(current) timer=setTimeout(sync,15000)
    }
    sync(true)
    return ()=>{ current=false;clearTimeout(timer) }
  },[enabled,session.run,revision])
  return {...state,catalog:state.run===session.run ? state.catalog : undefined,loading,refresh:()=>refresh(n=>n+1)}
}

function Source({id,enabled,send}) {
  const [name,scope,variable,setup]=external[id]
  const [status,setStatus]=useState('')
  const [result,setResult]=useState()
  async function read(){
    setStatus('Syncing')
    try {
      setResult(await send('sources',{source:id}))
      setStatus('Synced')
    } catch { setStatus(result?'Stale':'Sync failed') }
  }
  return <article className="cxSource">
    <div><strong>{name}</strong><small>{scope}</small></div>
    <div><span data-state={status}>{enabled===undefined?'Checking':enabled?status||'Configured':'Not configured'}</span>
      {result && <small>{time(result.observedAt)}</small>}</div>
    <div className="opButtons">{enabled && <Button onClick={read} disabled={status==='Syncing'}>Sync {name}</Button>}</div>
    <details>
      <summary>{result?result.name+' · '+result.host+' · '+result.rows.length+' records':'Connection settings'}</summary>
      {result && result.rows.map((row,i)=><div className="cxRecord" key={i}><b>{row.name}</b><code>{row.detail}</code></div>)}
      {['Sync failed','Stale'].includes(status) && <p role="alert">Sync failed. Check the host configuration and source permissions.</p>}
      <p>{setup} Set on the host and restart the dashboard.</p><code>{variable}</code>
    </details>
  </article>
}

function Syncs({history}) {
  if (!history.length) return null
  return <section className="ivBox cxHistory" aria-label="Sync history">
    <div className="opRow"><h2>Sync history</h2><code>Last {history.length} in this tab</code></div>
    {history.map(row=>row.failed ?
      <p key={row.at} role="alert">{time(row.at)} · Sync failed</p> :
      <details key={row.id}>
        <summary><time>{time(row.at)}</time><b>{row.total} workloads</b>
          <span>{row.baseline?'First sync':row.added.length+' added · '+row.removed.length+' removed'}</span>
          <code>{row.duration} ms</code></summary>
        <code>A2A message · {row.id}</code>
        {['added','removed'].map(key=>row[key].map(t=>
          <div className="cxRecord" key={t.uid}><b>{key==='added'?'+':'−'} {t.namespace} / {t.kind} / {t.name}</b>
            <code>{t.uid}</code></div>))}
      </details>)}
  </section>
}

export function Connections({inventory,session,focus,feeds}) {
  const {catalog,loading,error,refresh}=inventory
  const {items=[],context,observedAt,a2a,mcp}=catalog || {}
  const [config,setConfig]=useState()
  const [failed,setFailed]=useState(false)
  const deployed=session.auth?.deployed
  useEffect(()=>{
    if(deployed) return
    let current=true
    session.send('sources',{source:'config'}).then(result=>{if(current)setConfig(result)})
      .catch(()=>{if(current)setFailed(true)})
    return ()=>{current=false}
  },[])
  return <div className="cx ov">
    <div className="ovTop"><div><h1>Connections</h1><p>The tools that agents can ask for, and the apps and agents that ask.</p></div>
      {!deployed&&<div className="opButtons"><Button kind="primary" disabled={loading} onClick={refresh}>{loading?'Syncing…':'Sync inventory'}</Button></div>}
    </div>
    <Registry inventory={inventory} session={session} feeds={feeds} focus={focus}/>
    {!deployed&&<section className="ivBox cxPipeline" aria-label="Inventory trace">
      <div className="opRow"><h2>Inventory sync</h2>
        <Badge live={!!catalog && !error}>{error?catalog?'Stale · Sync failed':'Sync failed':catalog?time(observedAt):'Connecting…'}</Badge>
      </div>
      {error && <p role="alert">The local inventory request failed. Check the agent, MCP process and Kubernetes context. {catalog && 'Showing the last successful sync.'}</p>}
      {catalog && <>
        <div className="cxFlow">
          <div><small>A2A · JSON-RPC {a2a.protocol}</small><b>{a2a.name}</b><code>SendMessage</code><span>{time(a2a.started)}</span></div>
          <div><small>MCP · stdio</small><b>{mcp.name}</b><code>{mcp.tool}</code><span>{time(mcp.invoked)}</span></div>
          <div><small>Kubernetes API</small><b>{context}</b><code>{items.length} workloads</code><span>{new Set(items.map(t=>t.namespace)).size} namespaces</span></div>
        </div>
        <div className="opRow"><p>Metadata only · {a2a.returned-a2a.started} ms end to end · Refreshes every 15 seconds</p>
          <button className="ivUse" onClick={()=>focus('Resources')}>{session.latest?'View investigation resources':'Browse resources'} ↗</button></div>
        <details><summary>Inspect sync evidence</summary>
          <dl>{Object.entries({'A2A message':a2a.id,'A2A reply':a2a.reply,'A2A context':a2a.context,
            'MCP tool':mcp.tool+' · v'+mcp.version,'Tool duration':(mcp.returned-mcp.invoked)+' ms',
            'Returned fields':'namespace, kind, name, uid'}).map(([key,value])=>
              <div key={key}><dt>{key}</dt><dd><code>{value}</code></dd></div>)}</dl>
          <a href="/.well-known/agent-card.json" target="_blank" rel="noreferrer">Open agent card ↗</a>
        </details>
      </>}
    </section>}
    <Syncs history={inventory.history}/>
    {(failed || Object.values(config||{}).some(Boolean)) && <section className="ivBox"><h2>Host directories</h2>
      <p>Sync reads advertised skills, tool definitions or runtime metadata. Each source requires host configuration. No remote task is launched. Directory only: nothing to approve or end here.</p>
      {failed ? <p role="alert">Could not load connector settings.</p> :
        Object.keys(external).filter(id=>config?.[id]).map(id=><Source key={id} id={id} enabled={config?.[id]} send={session.send}/>)}
    </section>}
  </div>
}
