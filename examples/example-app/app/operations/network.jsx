import {ConnectAgent,GatewayAccess} from './gateway'
import {useState} from 'react'
import {Reach} from './registry'
import {evidence,localRows,paths,reach,record,stamp} from './network.mjs'

const hues=['#9bc1ff','#e8a0ec','#7ce1bf','#ffc483','#c3a8ff','#78dce8']
function color(value){
  let n=0
  for(const c of value) n=(n*31+c.charCodeAt(0))>>>0
  return hues[n%hues.length]
}

function Inspect({row,source,filterTrace,rows,pick}){
  if(!row) return <p>Select a path to inspect its latest event.</p>
  const {at,received,source:_,id,seq,kind,trace,parent,spanId,...fields}=row
  const parentRow=parent && rows.find(r=>r.trace===trace&&r.spanId===parent)
  return <>
    <div className="opRow"><h2>Event details</h2><code>{kind}</code></div>
    <p>{source}</p>
    <dl>
      <div><dt>Observed</dt><dd>{new Date(at).toISOString()}</dd></div>
      {kind==='Trace' && <div><dt>Received</dt><dd>{new Date(received).toISOString()}</dd></div>}
      {Object.entries({...fields,trace,spanId,parent}).filter(([,value])=>value!=null).map(([key,value])=>
        <div key={key}><dt>{key}</dt><dd>{key==='duration'?Number(value.toFixed(3))+' ms':String(value)}</dd></div>)}
    </dl>
    {kind==='Engine' && <p>Written by the authorization engine. The time is when the gateway received it.</p>}
    {kind==='Gateway' && row.operation==='Released' && <p>The gateway released this result. It does not see whether the agent received it.</p>}
    {row.call && <div className="opButtons"><button onClick={()=>filterTrace(row.call)}>Follow call</button></div>}
    {trace && <>
      <div className="opButtons">
        <button onClick={()=>filterTrace(trace)}>Follow trace</button>
        {parentRow && <button onClick={()=>pick(parentRow.id)}>Parent span ↗</button>}
      </div>
      <p>Reported by the exporter. Trace IDs link spans across sources and do not establish identity. The report proves no permission, gateway decision or delivery.</p>
    </>}
    {kind==='Kubernetes' && <p>Object metadata. The watch does not identify the caller.</p>}
    {kind==='Inventory' && <p>Directory metadata. No permission or invocation is implied.</p>}
    {kind==='Discovery' && <p>Directory read. Listed capabilities do not establish use or permission.</p>}
  </>
}

function save(value){
  const link=document.createElement('a')
  link.href=URL.createObjectURL(new Blob([JSON.stringify(value,null,2)],{type:'application/json'}))
  link.download='live-graph-'+value.exportedAt.replaceAll(':','-')+'.json'
  link.click()
  setTimeout(()=>URL.revokeObjectURL(link.href),2000)
}

export function Network({session,roles,feeds,inventory,focus}){
  const [source,scope]=useState('')
  const [query,search]=useState('')
  const [kind,select]=useState('')
  const [selected,pick]=useState()
  const [frozen,freeze]=useState()
  const [limit,expand]=useState(24)
  const names=new Map([['lab','Local inventory'],['run','Current task'],...feeds.sources.map(s=>[s.id,s.name])])
  const fresh=[...[...feeds.events,...feeds.decisions].map(row=>({...row,id:'feed/'+row.seq})),...localRows(session.events,roles,inventory)]
    .sort((a,b)=>b.received-a.received||(b.seq||b.sequence||0)-(a.seq||a.sequence||0))
  const rows=frozen?frozen.rows.filter(row=>names.has(row.source)):fresh
  const visible=rows.filter(r=>(!source||source===r.source||source===r.connection)&&(!kind||kind===r.kind)&&
    [names.get(r.source),...Object.values(r)].join(' ').toLowerCase().includes(query.trim().toLowerCase()))
  const groups=paths(visible)
  const current=visible.find(r=>r.id===selected)||visible[0]
  const total=groups.reduce((n,g)=>n+g.edges.size,0)
  let shown=0
  function reset(q=''){
    search(q);scope('');select('');pick(null)
  }
  const chosen=feeds.sources.find(s=>s.id===source)
  const failed=feeds.sources.filter(s=>s.problem)
  const gaps=feeds.sources.filter(s=>s.dropped||s.decisions?.dropped||s.type==='gateway'&&!s.decisions)
  return <div className="net">
    <div className="opRow opTitle">
      <h1>Live graph</h1>
      <div className="opButtons">
        <code className="ivTag"><i data-live={feeds.state==='Connected'&&!frozen}/>{frozen?'View paused':feeds.state}</code>
        <button onClick={()=>freeze(frozen?null:{rows,feeds,at:new Date().toISOString()})}>{frozen?'Resume':'Pause view'}</button>
        <button onClick={()=>save(record({feeds:frozen?.feeds||feeds,rows,visible,paused:frozen?.at}))}>Export JSON</button>
        <button onClick={()=>focus('Connections')}>Manage connections ↗</button>
        <ConnectAgent {...{session,feeds,inventory}} focus={view=>{if(view==='Connections') focus(view);else {reset();freeze(null)}}}/>
      </div>
    </div>
    {feeds.state==='Disconnected' && <p role="alert">Source stream disconnected. Showing previous data. Reconnecting…</p>}
    {(failed.length>0||inventory.error) && <p role="alert">Check connections · {[...failed.map(s=>s.name),...(inventory.error?['Local inventory']:[])].join(', ')} unavailable</p>}
    {gaps.length>0 && <p role="status" className="netGap">Gap · Older rows are gone · {gaps.map(s=>s.name+' · '+[
      s.dropped&&s.dropped+' events',s.type==='gateway'&&(s.decisions?s.decisions.dropped&&s.decisions.dropped+' engine records':'engine records from before the host restarted'),
    ].filter(Boolean).join(', ')).join(' · ')}</p>}
    <GatewayAccess {...{session,feeds}}/>
    <div className="netSources"  aria-label="Connection activity">
      {feeds.sources.map(s=><button key={s.id} aria-pressed={s.id===source} onClick={()=>{reset();scope(source===s.id?'':s.id)}}>
        <i data-active={!s.problem && (s.records||s.lastTrace||s.state==='Active')?'yes':'no'}/><b>{s.name}</b>
        <small>{reach[s.type].label} · {s.state}{s.records?' · '+s.records.length:''}</small></button>)}
    </div>
    {chosen&&<><Reach source={chosen}/>{!chosen.gateway&&<p>{evidence(chosen).join(' · ')}</p>}</>}
    <div className="netControls">
      <input type="search" aria-label="Search events" placeholder="Find agent, tool, resource, trace ID…" value={query} onChange={e=>search(e.target.value)}/>
      <select aria-label="Filter source" value={source} onChange={e=>scope(e.target.value)}>
        <option value="">All sources</option>
        {[...names].map(([id,label])=><option key={id} value={id}>{label}</option>)}
      </select>
      <select aria-label="Evidence type" value={kind} onChange={e=>select(e.target.value)}>
        <option value="">All evidence</option>
        {['Engine','Gateway','Trace','Supervisor','Kubernetes','Discovery','Inventory'].map(k=><option key={k}>{k}</option>)}
      </select>
      <button onClick={()=>reset()}>Reset</button>
    </div>
    <div className="netGrid">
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
              <button className="netActor" title={'Filter '+a.actor} onClick={()=>{reset(a.podUid||a.actor);scope(a.source)}}>
                <small>{names.get(a.source)}</small><b>{a.actor}</b>
                {a.model&&<small title={a.model}>{a.model}</small>}
                {a.pod&&<small>{a.pod}</small>}
                {a.podUid&&<small title={a.podUid}>Pod {a.podUid.slice(0,8)}</small>}
              </button>
              <div>{edges.map(({row:r,path,count},i)=>{
                const start=36+(edges.length-1-2*i)*36
                return <button key={path} className="netPath" data-event={r.operation} aria-pressed={current?.id===r.id} onClick={()=>pick(r.id)}>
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
      <section className="ivBox netInspector" aria-label="Selected evidence">
        <Inspect row={current} source={names.get(current?.source)} rows={rows}
          filterTrace={reset} pick={id=>{reset();pick(id)}}/>
      </section>
    </div>
    <section className="ivBox netLog">
      <div className="opRow"><h2>Event stream</h2><code>Newest received first · UTC</code></div>
      <div>{visible.map(r=><button key={r.id} aria-pressed={current?.id===r.id} onClick={()=>pick(r.id)}>
        <time>{stamp(r.received).slice(0,12)}</time><span style={{color:color(r.actor)}}>{r.actor}</span>
        <span className="gwEvent">{r.operation}{r.tool&&<small>{r.tool}</small>}</span><span>{r.target}</span><code>{names.get(r.source)}</code>
      </button>)}</div>
      {!visible.length && <p>No matching events.</p>}
    </section>
  </div>
}
