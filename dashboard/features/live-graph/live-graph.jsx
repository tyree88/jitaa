import {useState} from 'react'
import {ConnectAgent} from '../agents/connect-agent'
import {GatewayAccess} from '../agents/gateway-access'
import {Reach} from '../connections/reach'
import {Calls} from './calls'
import {Inspect} from './event-details'
import {evidence,label,localRows,paths,record,selected,stamp} from './network.mjs'
import {Badge} from '../../ui/badge'
import {Button} from '../../ui/button'

const hues=['#9bc1ff','#e8a0ec','#7ce1bf','#ffc483','#c3a8ff','#78dce8']

function color(value){
  let n=0
  for(const c of value) n=(n*31+c.charCodeAt(0))>>>0
  return hues[n%hues.length]
}

function save(value){
  const link=document.createElement('a')
  link.href=URL.createObjectURL(new Blob([JSON.stringify(value,null,2)],{type:'application/json'}))
  link.download='live-graph-'+value.exportedAt.replaceAll(':','-')+'.json'
  link.click()
  setTimeout(()=>URL.revokeObjectURL(link.href),2000)
}

// What the owner selected, in words. A selection that is gone selects nothing else, also when a name is used again.
function Selection({selection:{source,agent,call},select,feeds,names,roles}){
  if(!source&&!call) return null
  const own=feeds.sources.find(s=>s.id===source)
  const gone=source&&!names.has(source)
  return <div className="netSelection" role="group" aria-label="Selection">
    <p role="status"><b>{gone?feeds.state==='Connected'?'The selected agent or connection is gone':'Selected agent or connection':
      !source?'All connections':(own?.gateway?'Agent':'Connection')+' · '+names.get(source)+(agent?' · '+(roles[agent]||agent):'')}</b>
      {source&&!['run','lab'].includes(source)&&<code>{own?.gateway?.execution?'Execution '+own.gateway.execution:'Connection '+source}</code>}
      {call&&<code>Call {call}</code>}</p>
    <div className="opButtons">
      {call&&source&&<Button onClick={()=>select({source,...(agent&&{agent})})}>All calls</Button>}
      <Button onClick={()=>select({})}>Clear selection</Button>
    </div>
  </div>
}

export function LiveGraph({session,roles,feeds,inventory,focus,panel,selection,select,graph,setGraph}){
  const {query,kind,picked,frozen}=graph
  const {source='',agent,call}=selection
  const set=fields=>setGraph(prev=>({...prev,...fields}))
  const pick=picked=>set({picked})
  const freeze=frozen=>set({frozen})
  const [cursor,seek]=useState()
  const [limit,expand]=useState(24)
  const replay=panel==='Replay',shows=(...panels)=>['Live graph',...panels].includes(panel)
  const names=new Map([['lab','Local inventory'],['run','Current task'],...feeds.sources.map(s=>[s.id,s.name])])
  const fresh=[...[...feeds.events,...feeds.decisions].map(row=>({...row,id:'feed/'+row.seq})),...localRows(session.events,roles,inventory)]
    .sort((a,b)=>b.received-a.received||(b.seq||b.sequence||0)-(a.seq||a.sequence||0))
  const rows=frozen?frozen.rows.filter(row=>names.has(row.source)):fresh
  const chain=selected(rows,selection,(frozen?.feeds||feeds).sources).filter(r=>!agent||r.actor===roles[agent])
  // A replay ends at a row and not at a number of rows, so that new rows do not move it.
  const end=cursor&&replay?Math.max(0,chain.findIndex(r=>r.id===cursor)):0
  const mine=chain.slice(end)
  const matches=r=>(!kind||kind===r.kind)&&
    [names.get(r.source),...Object.values(r)].join(' ').toLowerCase().includes(query.trim().toLowerCase())
  const visible=mine.filter(matches)
  const groups=paths(visible)
  // The row itself, so that it stays when the stream has dropped it.
  const current=picked&&(mine.some(r=>r.id===picked.id)||!rows.some(r=>r.id===picked.id)&&names.has(picked.source))&&matches(picked)?picked:visible[0]
  const total=groups.reduce((n,g)=>n+g.edges.size,0)
  let shown=0
  function reset(q=''){
    set({query:q,kind:'',picked:null})
    select({})
  }
  function choose(next){
    set({query:'',kind:'',picked:null})
    select(next)
  }
  const follow=row=>choose({source:source||row.source,...(agent&&{agent}),call:row.call})
  const chosen=feeds.sources.find(s=>s.id===source)
  const waiting=feeds.sources.filter(s=>s.state==='Needs approval').length
  const failed=feeds.sources.filter(s=>s.problem)
  const gaps=feeds.sources.filter(s=>s.dropped||s.decisions?.dropped||s.type==='gateway'&&!s.decisions)
  return <div className="net ov">
    <div className="ovTop">
      <div><h1>{panel}</h1><p>How calls move from each agent to its tools, as the host sees them.</p></div>
      <div className="opButtons">
        <Badge live={feeds.state==='Connected'&&!frozen}>{frozen?'View paused':feeds.state}</Badge>
        <Button onClick={()=>freeze(frozen?null:{rows,feeds,at:new Date().toISOString()})}>{frozen?'Resume':'Pause view'}</Button>
        <Button onClick={()=>save(record({feeds:frozen?.feeds||feeds,rows,visible,paused:frozen?.at}))}>Export JSON</Button>
        <Button onClick={()=>focus('Connections')}>Manage connections ↗</Button>
        <ConnectAgent {...{session,feeds,inventory}} focus={view=>{
          if(view==='Connections') return focus(view)
          if(panel!=='Live graph') focus('Live graph')
          reset()
          freeze(null)
        }}/>
      </div>
    </div>
    {feeds.state==='Disconnected' && <p role="alert">Source stream {feeds.closed?'closed. Showing previous data. Reload the page to connect to the host again.':'disconnected. Showing previous data. Reconnecting…'}</p>}
    {(failed.length>0||inventory.error) && <p role="alert">Check connections · {[...failed.map(s=>s.name),...(inventory.error?['Local inventory']:[])].join(', ')} unavailable</p>}
    {gaps.length>0 && <p role="status" className="netGap">Gap · Older rows are gone · {gaps.map(s=>s.name+' · '+[
      s.dropped&&s.dropped+' events',s.type==='gateway'&&(s.decisions?s.decisions.dropped&&s.decisions.dropped+' engine records':'engine records from before the host restarted'),
    ].filter(Boolean).join(', ')).join(' · ')}</p>}
    <Selection {...{selection,select,feeds,names,roles}}/>
    {(frozen||replay)&&<p role="status" className="netGap">{frozen?'View paused at '+frozen.at.slice(11,19)+' UTC. ':'Replay of recorded events. '}The agents below show the live state, and their stop controls act on it.</p>}
    {panel==='Live graph'&&waiting>0&&<div className="netSelection"><p role="status"><b>{waiting===1?'1 request waits':waiting+' requests wait'} for your approval</b></p>
      <Button kind="primary" onClick={()=>focus('Access')}>Review</Button></div>}
    <div className="netSources"  aria-label="Connection activity">
      {feeds.sources.map(s=><Button key={s.id} aria-pressed={s.id===source} onClick={()=>choose(source===s.id?{}:{source:s.id})}>
        <i data-active={!s.problem && (s.records||s.lastTrace||s.state==='Active')?'yes':'no'}/><b>{s.name}</b>
        <small>{label(s)} · {feeds.state!=='Connected'&&'Last known '}{s.state}{s.records?' · '+s.records.length:''}</small></Button>)}
    </div>
    {chosen&&<><Reach source={chosen}/>{!chosen.gateway&&<p>{evidence(chosen).join(' · ')}</p>}</>}
    {replay&&chain.length>0&&<div className="dbScrub">
      <input type="range" aria-label="Replay position" min="1" max={chain.length} value={chain.length-end}
        aria-valuetext={mine[0].operation+' at '+stamp(mine[0].at)} onChange={e=>seek(chain[chain.length-e.target.value].id)}/>
      <code>{chain.length-end} / {chain.length} events</code>
    </div>}
    {shows('Access map','Decisions','Replay')&&<div className="netControls">
      <input type="search" aria-label="Search events" placeholder="Find agent, tool, resource, trace ID…" value={query} onChange={e=>set({query:e.target.value})}/>
      <select aria-label="Filter source" value={source} onChange={e=>select(e.target.value?{source:e.target.value}:{})}>
        <option value="">All sources</option>
        {source&&!names.has(source)&&<option value={source}>{feeds.state==='Connected'?'Selection is gone':feeds.state}</option>}
        {[...names].map(([id,label])=><option key={id} value={id}>{label}</option>)}
      </select>
      <select aria-label="Evidence type" value={kind} onChange={e=>set({kind:e.target.value})}>
        <option value="">All evidence</option>
        {['Engine','Gateway','Trace','Supervisor','Kubernetes','Discovery','Inventory'].map(k=><option key={k}>{k}</option>)}
      </select>
      <Button onClick={()=>reset()}>Reset</Button>
    </div>}
    {shows('Decisions','Replay')&&<Calls {...{rows:mine,names,call,follow,feeds}}/>}
    {shows('Access map','Decisions','Replay')&&<div className="netGrid">
      <section className="ivBox netCanvas" aria-label="Live event paths">
        <div className="opRow"><h2>Activity paths</h2><code>{total} paths · {visible.length} events</code></div>
        <p>Grouped by source and actor. Select a path for its latest evidence.</p>
        <div className="netScroll">
          <div className="netHead"><span>Actor or source</span><span>Operation</span><span>Target</span></div>
          {!visible.length && <p role="status">{query||kind?'No matching events.':source?'Waiting for events from this source.':'Waiting for the first observation.'}</p>}
          {groups.map(group=>{
            if(shown>=limit) return null
            const edges=Array.from(group.edges.values()).slice(0,limit-shown)
            shown+=edges.length
            const a=group.row
            return <div className="netGroup" key={group.key} style={{'--tone':color(a.actor)}}>
              <button className="netActor" title={'Filter '+a.actor} onClick={()=>{
                if(['Gateway','Engine'].includes(a.kind)) return choose({source:a.source})
                const alias=a.source==='run'&&Object.keys(roles).find(id=>roles[id]===a.actor)
                choose({source:a.source,...(alias&&{agent:alias})})
                if(!alias) set({query:a.podUid||a.actor})
              }}>
                <small>{names.get(a.source)}</small><b>{a.actor}</b>
                {a.model&&<small title={a.model}>{a.model}</small>}
                {a.pod&&<small>{a.pod}</small>}
                {a.podUid&&<small title={a.podUid}>Pod {a.podUid.slice(0,8)}</small>}
              </button>
              <div>{edges.map(({row:r,path,count},i)=>{
                const start=36+(edges.length-1-2*i)*36
                return <button key={path} className="netPath" data-event={r.operation} aria-pressed={current?.id===r.id} onClick={()=>pick(r)}>
                  <svg preserveAspectRatio="none" viewBox="0 0 80 72" aria-hidden="true">
                    <path d={`M0 ${start} C40 ${start} 40 36 80 36`}/><circle cx="78" cy="36" r="3"/>
                  </svg>
                  <span><small>{r.kind==='Gateway'&&r.tool?r.tool:r.kind}{count>1?' × '+count:''}</small><b>{r.operation}</b></span>
                  <svg preserveAspectRatio="none" viewBox="0 0 80 72" aria-hidden="true"><path d="M0 36H80M68 31L79 36 68 41"/></svg>
                  <span><small>{r.measurement||r.resource||r.result||(r.kind==='Gateway'?stamp(r.at):r.tool)||stamp(r.at)}</small><b>{r.connectionName&&r.connectionName+' · '}{r.target}</b></span>
                </button>
              })}</div>
            </div>
          })}
          {total>shown && <button className="ivUse" onClick={()=>expand(limit+24)}>Show more paths · {total-shown} remaining</button>}
        </div>
      </section>
      {/* A focus in here pins the event, so that a newer one does not take the place of what a button acts on. */}
      <section className="ivBox netInspector" aria-label="Selected evidence" onFocus={()=>current&&current!==picked&&pick(current)}>
        <Inspect row={current} source={names.get(current?.source)} rows={rows} follow={follow}
          filterTrace={reset} pick={id=>{reset();pick(rows.find(r=>r.id===id))}}/>
      </section>
    </div>}
    {shows('Decisions','Replay')&&<section className="ivBox netLog">
      <div className="opRow"><h2>Event stream</h2><code>Newest received first · UTC</code></div>
      <div>{visible.map(r=><Button key={r.id} aria-pressed={current?.id===r.id} onClick={()=>pick(r)}>
        <time>{stamp(r.received).slice(0,12)}</time><span style={{color:color(r.actor)}}>{r.actor}</span>
        <span className="gwEvent">{r.operation}{r.tool&&<small>{r.tool}</small>}</span><span>{r.target}</span><code>{names.get(r.source)}</code>
      </Button>)}</div>
      {!visible.length && <p>No matching events.</p>}
    </section>}
    <GatewayAccess {...{session,feeds,selection,panel}} select={choose}
      hold={replay?'A replay sends no approval. Open the live graph to approve.':frozen&&'Resume the view to approve. This request waits now.'}/>
  </div>
}
