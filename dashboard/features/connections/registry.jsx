import {useState} from 'react'
import {ConnectAgent} from '../agents/connect-agent'
import {GatewayAccess} from '../agents/gateway-access'
import {Machine,ReviewServer} from './machine'
import {Reach} from './reach'
import {SourceDialog,types} from './source-dialog'
import {evidence,label} from '../live-graph/network.mjs'
import {Button} from '../../ui/button'

const agent=s=>s.type==='gateway',app=s=>s.type==='app'
const tabs=[['All',()=>true],['Tools and sources',s=>!agent(s)&&!app(s)],['Apps',app],['Agents',agent]]
const order=s=>agent(s)?s.gateway.closed?3:2:app(s)?1:0
const kinds={mcp:'tools',a2a:'skills',aws:'runtimes',k8s:'objects'}
const address=s=>s.gateway?s.gateway.target+(s.gateway.model?' · '+s.gateway.model:''):(s.context?s.context+' / ':'')+s.address

function Row({source:s,open}){
  const [more,show]=useState(false)
  // A row that the owner must act on says so without a click.
  const note=s.problem||(s.state==='Paused'&&'Review this server under On this machine to reconnect after a restart.')
  return <tbody className="netSource" data-type={s.type}>
    <tr>
      <td><button className="ovName" aria-expanded={more} aria-label={'Details of '+s.name} onClick={()=>show(!more)}>{s.name}</button>
        <small>{s.gateway?'MCP gateway':types[s.type]?.[0]??'App'} · {label(s)}</small></td>
      <td>{address(s)}{s.records&&<small>{s.records.length} {s.records.length===1?kinds[s.type].slice(0,-1):kinds[s.type]}</small>}</td>
      <td><span className="ovStatus" data-tone={s.problem?'bad':s.state==='Needs approval'?'wait':s.gateway?.closed||s.state==='Paused'?undefined:'on'}><i/>{s.state}</span>
        <small>{s.gateway?s.gateway.execution?.slice(0,8):evidence(s).join(' · ')}</small>
        {note&&<small role={s.problem?'alert':undefined}>{note}</small>}</td>
      <td className="ovNum"><div className="opButtons">
        {s.problem&&!s.machine&&<Button onClick={()=>open({source:s,action:'retry'})}>Retry</Button>}
        {!s.gateway&&s.type!=='k8s'&&<Button onClick={()=>open({source:s,action:'rotate'})}>{app(s)?'New key':'Trace key'}</Button>}
        <Button onClick={()=>open({source:s,action:'remove'})}>Disconnect</Button>
      </div></td>
    </tr>
    <tr className="acMore" hidden={!more}><td colSpan={4}>
      <Reach source={s}/>
      {s.verified&&<p>Only a supervised execution can read here.</p>}
      {s.records?.map((r,i)=><div className="cxRecord" key={r.uid||i}><b>{r.name}</b><code>{r.detail||r.uid+' · rv '+r.version}</code></div>)}
    </td></tr>
  </tbody>
}

export function Registry({session,feeds,focus,inventory}){
  const [intent,open]=useState()
  const [tab,setTab]=useState('All')
  const [query,setQuery]=useState('')
  const [limit,expand]=useState(50)
  const words=query.trim().toLowerCase()
  const found=feeds.sources.filter(tabs.find(t=>t[0]===tab)[1])
    .filter(s=>[s.name,address(s),s.state,label(s)].join(' ').toLowerCase().includes(words)).sort((a,b)=>order(a)-order(b))
  const agents=feeds.sources.filter(s=>s.gateway?.execution).length
  return <><section className="ovPanel netRegistry" aria-label="My connections">
    <div className="ovHead"><div className="ovTabs" role="group" aria-label="Filter connections">{tabs.map(([name,has])=>
        <Button key={name} aria-pressed={tab===name} onClick={()=>setTab(name)}>{name} <code>{feeds.sources.filter(has).length}</code></Button>)}</div>
      <div className="opButtons">
        <Button disabled={feeds.state!=='Connected'} onClick={()=>open({action:'add'})}>Connect source</Button>
        <ConnectAgent {...{session,feeds,inventory,focus}}/>
      </div>
      <input type="text" aria-label="Filter by text" placeholder="Search name, address or state" value={query} onChange={e=>setQuery(e.target.value)}/>
    </div>
    {feeds.state!=='Connected'?<p className="ovEmpty" role="status">{feeds.state} · Waiting for the event stream</p>:
      !feeds.sources.length&&<p className="ovEmpty">{session.auth?.deployed?'Connect the MCP server that your app reads from, then connect the app.':'Connect Kubernetes, an agent, an MCP server or a managed platform. The inventory section shows the latest local sync status.'}</p>}
    {found.length>0&&<div className="ovScroll"><table>
      <thead><tr><th>Name</th><th>Address</th><th>State</th><th className="ovNum">Actions</th></tr></thead>
      {found.slice(0,limit).map(s=><Row key={s.id} source={s} open={open}/>)}
    </table></div>}
    {feeds.sources.length>0&&!found.length&&<p className="ovEmpty">Nothing matches.</p>}
    {found.length>limit&&<button className="ivUse" onClick={()=>expand(limit+50)}>Show more · {found.length-limit} remaining</button>}
  </section>
    {agents>0&&<details className="cxAgents"><summary>Access of each agent · {agents}</summary><GatewayAccess {...{session,feeds}}/></details>}
    {!session.auth?.deployed&&<Machine {...{session,feeds,open}}/>}
    {intent?.action==='connect'?<ReviewServer {...{intent,session}} close={()=>open(null)}/>:
      intent && <SourceDialog intent={intent} session={session} feeds={feeds} close={()=>open(null)}/>}
  </>
}
