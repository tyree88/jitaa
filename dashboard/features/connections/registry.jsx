import {useState} from 'react'
import {ConnectAgent} from '../agents/connect-agent'
import {GatewayAccess} from '../agents/gateway-access'
import {Machine,ReviewServer} from './machine'
import {Reach} from './reach'
import {SourceDialog,types} from './source-dialog'
import {evidence,label} from '../live-graph/network.mjs'
import {Button} from '../../ui/button'

export function Registry({session,feeds,focus,inventory}){
  const [intent,open]=useState()
  return <><section className="ivBox netRegistry" aria-label="My connections">
    <div className="opRow"><h2>My connections <code>{feeds.sources.length}</code></h2>
      <div className="opButtons">
        <Button onClick={()=>focus('Live graph')}>View live graph ↗</Button>
        <ConnectAgent {...{session,feeds,inventory,focus}}/>
        <Button disabled={feeds.state!=='Connected'} onClick={()=>open({action:'add'})}>Connect source</Button>
      </div>
    </div>
    {feeds.state!=='Connected'?<p role="status">{feeds.state} · Waiting for the event stream</p>:
      !feeds.sources.length && <p>{session.auth?.deployed?'Connect the MCP server that your app reads from, then connect the app.':'Connect Kubernetes, an agent, an MCP server or a managed platform. The inventory section shows the latest local sync status.'}</p>}
    <GatewayAccess {...{session,feeds}}/>
    {feeds.sources.map(s=><article className="netSource" key={s.id} data-type={s.type}>
      <div className="opRow">
        <div><strong>{s.name}</strong> <code>{label(s)}</code><small>{s.gateway?'MCP gateway · '+s.gateway.target+(s.gateway.model?' · '+s.gateway.model:''):(types[s.type]?.[0]??'App')+' · '+(s.context?s.context+' / ':'')+s.address}</small></div>
        <div><b data-failed={!!s.problem}>{s.state}</b>
          <small>{s.gateway?s.gateway.execution?.slice(0,8):evidence(s).join(' · ')}</small></div>
        <div className="opButtons">
          {s.problem && !s.machine && <Button onClick={()=>open({source:s,action:'retry'})}>Retry</Button>}
          {!s.gateway && s.type!=='k8s' && <Button onClick={()=>open({source:s,action:'rotate'})}>{s.type==='app'?'New key':'Trace key'}</Button>}
          <Button onClick={()=>open({source:s,action:'remove'})}>Disconnect</Button>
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
    {!session.auth?.deployed&&<Machine {...{session,feeds,open}}/>}
    {intent?.action==='connect'?<ReviewServer {...{intent,session}} close={()=>open(null)}/>:
      intent && <SourceDialog intent={intent} session={session} feeds={feeds} close={()=>open(null)}/>}
  </>
}
