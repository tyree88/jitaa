import {Machine,ReviewServer,Verified,connectionName} from './machine'
import {called,cut,direct,ending,evidence,label,merge,reach,stamp} from './network.mjs'
import {ConnectAgent,GatewayAccess} from './gateway'
import {useState,useEffect,useRef} from 'react'
import './network.css'

export const types={
  k8s:['Kubernetes','List and watch objects in one namespace using a trusted kubeconfig on this host. Discovery collects metadata. Agents need your approval for each live read scope.'],
  agent:['Agent telemetry','Receive traces from an instrumented agent via OpenTelemetry.'],
  a2a:['A2A agent','Read a public v1 agent card every minute. Add a trace exporter for execution activity.'],
  mcp:['MCP server','List tools over Streamable HTTP every minute. Agents can request approved read-only calls. Add a trace exporter for calls made by other clients.'],
  aws:['AWS AgentCore','List runtimes every minute using the host’s AWS profile. AWS API usage may incur charges. Traces require an exporter.'],
  platform:['Managed platform','Receive OpenTelemetry traces from your platform or a local collector.'],
}

export function useFeeds(ready){
  const [data,setData]=useState({sources:[],events:[],decisions:[],state:'Connecting'})
  useEffect(()=>{
    if(!ready) return
    setData(prev=>({...prev,state:'Connecting'}))
    const stream=new EventSource('/ops/feeds')
    stream.onmessage=({data})=>{
      const message=JSON.parse(data)
      setData(previous=>({...merge(previous,message),state:'Connected',at:Date.now()}))
    }
    // The browser tries again by itself, but not after a refusal: a new host does not know this session.
    stream.onerror=()=>setData(previous=>({...previous,state:'Disconnected',closed:stream.readyState===EventSource.CLOSED}))
    return ()=>stream.close()
  },[ready])
  return data
}

export function Reach({source:{type,gateway}}){
  const {observe,control}=reach[type]
  return <div className="netReach"><p><b>Observe</b> {observe}</p>
    <p><b>Control</b> {gateway?.closed?'Nothing to approve or end. This execution is over.':control}</p></div>
}

function Setup({token,close}){
  const [copied,set]=useState(false)
  const endpoint=location.origin+'/ops/v1/traces'
  const env=['OTEL_TRACES_EXPORTER=otlp','OTEL_EXPORTER_OTLP_TRACES_PROTOCOL=http/protobuf',
    'OTEL_EXPORTER_OTLP_TRACES_ENDPOINT='+endpoint,'OTEL_EXPORTER_OTLP_TRACES_HEADERS=Authorization=Bearer%20'+token].join('\n')
  return <>
    <h2>Send traces to this source</h2>
    <p>Configure your instrumented process on this machine or a local collector. For a remote platform, forward through a collector that can reach this loopback address.</p>
    <code>{endpoint}</code>
    <p>This write-only key is shown once. Keep it private. Issuing a new one invalidates the previous key.</p>
    <details><summary>Show exporter settings</summary><pre>{env}</pre></details>
    <p>OTLP/HTTP · Protobuf or JSON · Bearer authorization. The graph reads service.name, gen_ai.agent.name, gen_ai.operation.name, gen_ai.tool.name, RPC and target metadata. Filter sensitive data at the exporter.</p>
    <div className="opButtons">
      <button className="opPrimary" onClick={async()=>{
        try{await navigator.clipboard.writeText(env);set('Copied')}catch{set('Select the settings above to copy manually')}
      }}>Copy exporter settings</button>
      <button onClick={close}>Done</button>
    </div>
    {copied && <p role="status">{copied}</p>}
  </>
}

// What a disconnect would end now
function Affected({source,feeds}){
  const rows=ending(feeds,source),allowances=rows.filter(r=>r.delegation).length,reads=rows.length-allowances
  const agents=new Set(rows.map(r=>r.agent)).size
  const count=[(reads||!allowances)&&reads+(reads===1?' read':' reads'),allowances&&allowances+(allowances===1?' allowance':' allowances')].filter(Boolean).join(' and ')
  const unknown=cut(feeds)
  const others=rows.some(r=>r.agent!==source.id)?'Other executions go on without the reads listed here.':'Other executions go on.'
  return <>
    <p>{!reach[source.type].label.startsWith('Mediated')?reach[source.type].control:source.gateway?(source.gateway.closed?'This execution has already ended.':unknown?'Ends this execution with what is open then. That is not known now.':'Ends this execution with '+count+'. '+others):
      unknown?'Ends what is open then. That is not known now.':rows.length?'Ends '+count+' in '+agents+(agents===1?' execution':' executions')+'. Each execution keeps its session and its reads on other sources.':
      'No execution has an approved or waiting read on this source.'}{rows.length>0&&' '+direct}</p>
    {rows.length>0&&<ul>{rows.map(r=><li key={r.assignment??r.request}>{called(feeds,r.execution)} · {r.connection} · {r.tool} · {r.target}{r.delegation&&' · Allowance to delegate'} · {unknown??r.label}</li>)}</ul>}
  </>
}

function Dialog({intent,session,feeds,close}){
  const dialog=useRef()
  const [type,set]=useState('k8s')
  const [choices,load]=useState(intent.choices)
  const [context,pick]=useState(intent.context)
  const [token,show]=useState()
  const [error,fail]=useState('')
  const [pending,wait]=useState(false)
  const {action,source}=intent
  useEffect(()=>{
    dialog.current.showModal()
    if(action==='add'&&!intent.choices) session.send('feeds',{action:'contexts'}).then(load).catch(()=>load({contexts:{},kinds:[]}))
  },[])
  async function submit(e){
    e.preventDefault()
    wait(true)
    fail('')
    try{
      const config=action==='add'?Object.fromEntries(new FormData(e.currentTarget)):undefined
      if(config?.verified) config.verified=true
      const result=await session.send('feeds',{action,id:source?.id,config})
      if(result.token) show(result.token)
      else close()
    }catch(err){
      fail(err.status===409?'Choose a unique name. Each workspace holds up to 16 connections.':
        action==='remove'&&err.status===503?'The source is disconnected and its reads have stopped. The engine did not confirm the end. Check the live graph.':
        err.status===400?'Check the source fields. URLs must use public HTTPS or 127.0.0.1 and have no credentials, query or fragment.':
        'Connection update failed. Check the host and reload to reconnect.')
    }finally{wait(false)}
  }
  return <dialog className="netDialog" ref={dialog} aria-label="Source settings"
    onCancel={e=>{e.preventDefault();if(!pending) close()}}>
    {token?<Setup token={token} close={close}/>:<form onSubmit={submit}>
      {action==='add'?<>
        <h2>Connect a source</h2>
        {!intent.context&&<label>Source type<select name="type" value={type} onChange={e=>{set(e.target.value);fail('')}}>
          {Object.entries(types).map(([id,[name]])=><option key={id} value={id}>{name}</option>)}
        </select></label>}
        {intent.context&&<input type="hidden" name="type" value="k8s"/>}
        <p>{types[type][1]}</p>
        <label>Connection name<input name="name" defaultValue={intent.context?connectionName(choices.contexts[intent.context]):""} required maxLength="64" autoComplete="off"/></label>
        {type==='k8s' && <>
          <label>Kubernetes context<select name="context" required defaultValue={intent.context} onChange={e=>pick(e.target.value)}>
            {Object.entries(choices?.contexts||{}).map(([id,label])=>
              <option key={id} value={id}>{label}{id==='lab'?' · Local lab':''}</option>)}
          </select></label>
          <p>{!choices?'Loading contexts…':!choices.kinds.length?'Could not load the Kubernetes client. ':
            'Uses the local lab or contexts in KUBECONFIG and ~/.kube/config. '}Choose trusted contexts only. Their authentication plugins may run.</p>
          <div className="netPair"><label>Namespace<input name="namespace" required key={context} defaultValue={choices?.namespaces?.[context]||"default"} maxLength="63"/></label>
          <label>Resource kind<select name="kind" required>
            {choices?.kinds.map(kind=><option key={kind}>{kind}</option>)}
          </select></label></div>
        </>}
        {['a2a','mcp'].includes(type) && <>
          <label>{type==='a2a'?'Agent card URL':'MCP endpoint URL'}<input type="url" name="url" required maxLength="512" autoComplete="off"/></label>
          <p>Use a trusted public HTTPS or loopback 127.0.0.1 URL. No credentials, tokens or redirects. For private services, use a local bridge.</p>
        </>}
        {type==='aws' && <>
          <label>AWS profile<input name="profile" required autoComplete="off"/></label>
          <label>Region<input name="region" required autoComplete="off"/></label>
          <p>Grant the named profile bedrock-agentcore:ListAgentRuntimes. Credentials stay on the host.</p>
        </>}
        {['k8s','mcp'].includes(type)&&<Verified/>}
        <p>Saved locally for this browser. Collection continues while the host runs, including when this tab is closed.</p>
      </>:<>
        <h2>{action==='remove'?'Disconnect ':action==='retry'?'Retry ':'Issue a trace key for '}{source.name}?</h2>
        <p>{action==='remove'?'Stops collection, invalidates the key and removes this source’s local history. Remote services are unchanged.':
          action==='rotate'?'Any previous exporter key for this connection stops working immediately.':'Restarts discovery with the saved settings.'}</p>
        {action==='remove'&&<Affected source={source} feeds={feeds}/>}
      </>}
      {error && <p role="alert">{error}</p>}
      <div className="opButtons">
        <button type="submit" className="opPrimary" disabled={pending||action==='add'&&type==='k8s'&&!Object.keys(choices?.contexts||{}).length}>
          {pending?'Saving…':{add:'Connect',rotate:'Issue key',remove:'Disconnect source',retry:'Retry now'}[action]}</button>
        <button type="button" onClick={close} disabled={pending}>Cancel</button>
      </div>
    </form>}
  </dialog>
}

export function Registry({session,feeds,focus,inventory}){
  const [intent,open]=useState()
  return <><section className="ivBox netRegistry" aria-label="My connections">
    <div className="opRow"><h2>My connections <code>{feeds.sources.length}</code></h2>
      <div className="opButtons">
        <button onClick={()=>focus('Live graph')}>View live graph ↗</button>
        <ConnectAgent {...{session,feeds,inventory,focus}}/>
        <button disabled={feeds.state!=='Connected'} onClick={()=>open({action:'add'})}>Connect source</button>
      </div>
    </div>
    {feeds.state!=='Connected'?<p role="status">{feeds.state} · Waiting for the event stream</p>:
      !feeds.sources.length && <p>Connect Kubernetes, an agent, an MCP server or a managed platform. The inventory section shows the latest local sync status.</p>}
    <GatewayAccess {...{session,feeds}}/>
    {feeds.sources.map(s=><article className="netSource" key={s.id} data-type={s.type}>
      <div className="opRow">
        <div><strong>{s.name}</strong> <code>{label(s)}</code><small>{s.gateway?'MCP gateway · '+s.gateway.target+(s.gateway.model?' · '+s.gateway.model:''):types[s.type][0]+' · '+(s.context?s.context+' / ':'')+s.address}</small></div>
        <div><b data-failed={!!s.problem}>{s.state}</b>
          <small>{s.gateway?s.gateway.execution?.slice(0,8):evidence(s).join(' · ')}</small></div>
        <div className="opButtons">
          {s.problem && !s.machine && <button onClick={()=>open({source:s,action:'retry'})}>Retry</button>}
          {!s.gateway && s.type!=='k8s' && <button onClick={()=>open({source:s,action:'rotate'})}>Trace key</button>}
          <button onClick={()=>open({source:s,action:'remove'})}>Disconnect</button>
        </div>
      </div>
      <Reach source={s}/>
      {s.verified&&<p>Only a supervised execution can read here.</p>}
      {s.state==='Paused'&&<p>Review this server under On this machine to reconnect after a restart.</p>}
      {s.problem&&<p role="alert">{s.problem}</p>}
      {s.records && <details><summary>{s.records.length} {({mcp:'tools',a2a:'skills',aws:'runtimes',k8s:'objects'})[s.type]} · Inspect inventory</summary>
        {s.records.map((r,i)=><div className="cxRecord" key={r.uid||i}><b>{r.name}</b><code>{r.detail||r.uid+' · rv '+r.version}</code></div>)}
      </details>}
    </article>)}
  </section>
    <Machine {...{session,feeds,open}}/>
    {intent?.action==='connect'?<ReviewServer {...{intent,session}} close={()=>open(null)}/>:
      intent && <Dialog intent={intent} session={session} feeds={feeds} close={()=>open(null)}/>}
  </>
}
