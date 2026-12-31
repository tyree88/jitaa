import {useEffect,useState} from 'react'
import {Verified,connectionName} from './machine'
import {AgentKey} from '../agents/agent-key'
import {called,cut,direct,ending,reach} from '../live-graph/network.mjs'
import {Button} from '../../ui/button'
import {Dialog} from '../../ui/dialog'
import {Field} from '../../ui/field'

export const types={
  k8s:['Kubernetes','List and watch objects in one namespace using a trusted kubeconfig on this host. Discovery collects metadata. Agents need your approval for each live read scope.'],
  agent:['Agent telemetry','Receive traces from an instrumented agent via OpenTelemetry.'],
  a2a:['A2A agent','Read a public v1 agent card every minute. Add a trace exporter for execution activity.'],
  mcp:['MCP server','List tools over Streamable HTTP every minute. Agents can request approved read-only calls. Add a trace exporter for calls made by other clients.'],
  aws:['AWS AgentCore','List runtimes every minute using the host’s AWS profile. AWS API usage may incur charges. Traces require an exporter.'],
  platform:['Managed platform','Receive OpenTelemetry traces from your platform or a local collector.'],
}

// These read with the credentials of the account that runs the dashboard, so only a local one offers them.
const hosted=['k8s','aws']

function Setup({token,deployed,close}){
  const [copied,set]=useState(false)
  const endpoint=location.origin+'/ops/v1/traces'
  const env=['OTEL_TRACES_EXPORTER=otlp','OTEL_EXPORTER_OTLP_TRACES_PROTOCOL=http/protobuf',
    'OTEL_EXPORTER_OTLP_TRACES_ENDPOINT='+endpoint,'OTEL_EXPORTER_OTLP_TRACES_HEADERS=Authorization=Bearer%20'+token].join('\n')
  return <>
    <h2>Send traces to this source</h2>
    <p>{deployed?'Configure your instrumented process or a collector.':'Configure your instrumented process on this machine or a local collector. For a remote platform, forward through a collector that can reach this loopback address.'}</p>
    <code>{endpoint}</code>
    <p>This write-only key is shown once. Keep it private. Issuing a new one invalidates the previous key.</p>
    <details><summary>Show exporter settings</summary><pre>{env}</pre></details>
    <p>OTLP/HTTP · Protobuf or JSON · Bearer authorization. The graph reads service.name, gen_ai.agent.name, gen_ai.operation.name, gen_ai.tool.name, RPC and target metadata. Filter sensitive data at the exporter.</p>
    <div className="opButtons">
      <Button kind="primary" onClick={async()=>{
        try{await navigator.clipboard.writeText(env);set('Copied')}catch{set('Select the settings above to copy manually')}
      }}>Copy exporter settings</Button>
      <Button onClick={close}>Done</Button>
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
    <p>{source.type==='app'||!reach[source.type].label.startsWith('Mediated')?reach[source.type].control:source.gateway?(source.gateway.closed?'This execution has already ended.':unknown?'Ends this execution with what is open then. That is not known now.':'Ends this execution with '+count+'. '+others):
      unknown?'Ends what is open then. That is not known now.':rows.length?'Ends '+count+' in '+agents+(agents===1?' execution':' executions')+'. Each execution keeps its session and its reads on other sources.':
      'No execution has an approved or waiting read on this source.'}{rows.length>0&&' '+direct}</p>
    {rows.length>0&&<ul>{rows.map(r=><li key={r.assignment??r.request}>{called(feeds,r.execution)} · {r.connection} · {r.tool} · {r.target}{r.delegation&&' · Allowance to delegate'} · {unknown??r.label}</li>)}</ul>}
  </>
}

export function SourceDialog({intent,session,feeds,close}){
  const deployed=session.auth?.deployed
  const [type,set]=useState(deployed?'mcp':'k8s')
  const [choices,load]=useState(intent.choices)
  const [context,pick]=useState(intent.context)
  const [token,show]=useState()
  const [error,fail]=useState('')
  const [pending,wait]=useState(false)
  const {action,source}=intent
  useEffect(()=>{
    if(action==='add'&&!intent.choices&&!deployed) session.send('feeds',{action:'contexts'}).then(load).catch(()=>load({contexts:{},kinds:[]}))
  },[])
  async function submit(e){
    e.preventDefault()
    wait(true)
    fail('')
    try{
      const config=action==='add'?Object.fromEntries(new FormData(e.currentTarget)):undefined
      if(config?.verified) config.verified=true
      if(config?.token==='') delete config.token
      const result=await session.send('feeds',{action,id:source?.id,config})
      if(result.token) show(result.token)
      else close()
    }catch(err){
      fail(err.status===409?'Choose a unique name. Each workspace holds up to 16 connections.':
        action==='remove'&&err.status===503?'The source is disconnected and its reads have stopped. The engine did not confirm the end. Check the live graph.':
        err.status===400?'Check the source fields. URLs must use public HTTPS, or a host that the server allows, and have no credentials, query or fragment.':
        'Connection update failed. Check the host and reload to reconnect.')
    }finally{wait(false)}
  }
  return <Dialog label="Source settings" busy={pending} close={close}>
    {token?source?.type==='app'?<AgentKey credential={token} app dynamic done={close} finish="Done"/>:<Setup {...{token,deployed,close}}/>:<form onSubmit={submit}>
      {action==='add'?<>
        <h2>Connect a source</h2>
        {!intent.context&&<Field label="Source type" as="select" name="type" value={type} onChange={e=>{set(e.target.value);fail('')}}>
          {Object.entries(types).filter(([id])=>!deployed||!hosted.includes(id)).map(([id,[name]])=><option key={id} value={id}>{name}</option>)}
        </Field>}
        {intent.context&&<input type="hidden" name="type" value="k8s"/>}
        <p>{types[type][1]}</p>
        <Field label="Connection name" name="name" defaultValue={intent.context?connectionName(choices.contexts[intent.context]):""} required maxLength="64" autoComplete="off"/>
        {type==='k8s' && <>
          <Field label="Kubernetes context" as="select" name="context" required defaultValue={intent.context} onChange={e=>pick(e.target.value)}>
            {Object.entries(choices?.contexts||{}).map(([id,label])=>
              <option key={id} value={id}>{label}{id==='lab'?' · Local lab':''}</option>)}
          </Field>
          <p>{!choices?'Loading contexts…':!choices.kinds.length?'Could not load the Kubernetes client. ':
            'Uses the local lab or contexts in KUBECONFIG and ~/.kube/config. '}Choose trusted contexts only. Their authentication plugins may run.</p>
          <div className="netPair"><Field label="Namespace" name="namespace" required key={context} defaultValue={choices?.namespaces?.[context]||"default"} maxLength="63"/>
          <Field label="Resource kind" as="select" name="kind" required>
            {choices?.kinds.map(kind=><option key={kind}>{kind}</option>)}
          </Field></div>
        </>}
        {['a2a','mcp'].includes(type) && <>
          <Field label={type==='a2a'?'Agent card URL':'MCP endpoint URL'} type="url" name="url" required maxLength="512" autoComplete="off"/>
          {type==='mcp'&&<Field label="Access token (optional)" type="password" name="token" maxLength="4096" autoComplete="off"/>}
          <p>{deployed?'Use a public HTTPS URL. For a private network, whoever runs this dashboard adds the host to EA_PRIVATE_HOSTS first.':
            'Use a trusted public HTTPS or loopback 127.0.0.1 URL, or a host in EA_PRIVATE_HOSTS.'} No credentials in the URL and no redirects.
            {type==='mcp'&&' The dashboard sends the token to this server only and stores it on its own disk. Agents never get it.'}</p>
        </>}
        {type==='aws' && <>
          <Field label="AWS profile" name="profile" required autoComplete="off"/>
          <Field label="Region" name="region" required autoComplete="off"/>
          <p>Grant the named profile bedrock-agentcore:ListAgentRuntimes. Credentials stay on the host.</p>
        </>}
        {!deployed&&['k8s','mcp'].includes(type)&&<Verified/>}
        <p>{deployed?'Saved on the server for your workspace.':'Saved locally for this browser.'} Collection continues while the host runs, including when this tab is closed.</p>
      </>:<>
        <h2>{action==='remove'?'Disconnect ':action==='retry'?'Retry ':source.type==='app'?'Issue a new key for ':'Issue a trace key for '}{source.name}?</h2>
        <p>{action==='remove'?'Stops collection, invalidates the key and removes this source’s local history. Remote services are unchanged.':
          action==='rotate'?source.type==='app'?'The previous key stops working immediately and every open process of this app ends.':'Any previous exporter key for this connection stops working immediately.':'Restarts discovery with the saved settings.'}</p>
        {action==='remove'&&<Affected source={source} feeds={feeds}/>}
      </>}
      {error && <p role="alert">{error}</p>}
      <div className="opButtons">
        <Button type="submit" kind="primary" disabled={pending||action==='add'&&type==='k8s'&&!Object.keys(choices?.contexts||{}).length}>
          {pending?'Saving…':{add:'Connect',rotate:'Issue key',remove:'Disconnect source',retry:'Retry now'}[action]}</Button>
        <Button type="button" onClick={close} disabled={pending}>Cancel</Button>
      </div>
    </form>}
  </Dialog>
}
