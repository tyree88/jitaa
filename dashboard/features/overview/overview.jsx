import {useState} from 'react'
import {AgentAccess} from '../agents/gateway-access'
import {ConnectAgent} from '../agents/connect-agent'
import {called,evidence,stamp} from '../live-graph/network.mjs'
import {Standing} from '../approvals/standing'
import {AlertButton} from '../approvals/use-alerts'
import {Badge} from '../../ui/badge'
import {Button} from '../../ui/button'
import {useNow} from '../../ui/countdown'
import {Dialog} from '../../ui/dialog'
import {useRefresh} from '../history/use-refresh'
import {refusal,send} from '../agents/decide.mjs'
import {Switchboard} from './switchboard'
import {Timeline} from './timeline'
import {accessRows,says,started} from './overview.mjs'

const clock=ms=>{
  const s=Math.max(0,Math.ceil(ms/1000))
  return Math.floor(s/60)+':'+String(s%60).padStart(2,'0')
}
const time=at=>stamp(at).slice(0,8)
const tones={'Needs approval':'wait',Approving:'wait',Allowed:'on','End not confirmed':'bad'}
const Status=({children})=><span className="ovStatus" data-tone={tones[children]}><i/>{children}</span>

function Tile({name,value,note,tone,...props}){
  return <button className="ovTile" data-tone={tone} {...props}><span>{name}</span><strong>{value}</strong><small>{note}</small></button>
}

const ranges=[[15,'15 min'],[60,'1 h'],[1440,'24 h'],[10080,'7 d']]
const tick=(at,minutes)=>minutes>1440?new Date(at).toISOString().slice(5,16).replace('T',' '):time(at).slice(0,minutes<60?8:5)

// The host counts its history.
function useCounts(session,feeds,minutes){
  const [data,set]=useState()
  const ready=feeds.state==='Connected'
  useRefresh(async current=>{
    if(!ready) return
    const size=minutes*2000,until=Math.ceil(Date.now()/size)*size
    try{
      const counts=await session.send('feeds',{action:'activity',from:until-size*30,until,parts:30})
      if(current()) set({...counts,minutes})
    }catch{if(current()) set({failed:true})}
  },ready+'/'+minutes,feeds.events[0]?.seq)
  return data
}

// Calls to tools by outcome. A time that the host has no records for is marked and is not a zero.
function CallChart({buckets,since,minutes,setMinutes}){
  const [on,hover]=useState()
  const [table,show]=useState(false)
  const most=Math.max(4,...buckets.map(b=>b.released+b.stopped)),top=Math.ceil(most/2)*2
  const b=buckets[on],kinds=[['released','Released'],['stopped','Stopped']]
  const span=b=>tick(b.at,minutes)+' – '+tick(b.until,minutes)
  const missing=since==null?buckets.length:buckets.filter(b=>b.until<=since).length
  return <section className="ovPanel ovCalls" aria-label="Calls to tools">
    <div className="ovHead"><h2>Calls to tools</h2><div className="ovTabs" role="group" aria-label="Time range">{ranges.map(([m,name])=>
        <Button key={m} aria-pressed={minutes===m} onClick={()=>setMinutes(m)}>{name}</Button>)}</div><small>UTC</small>
      <Button aria-pressed={table} onClick={()=>show(!table)}>{table?'Chart':'Table'}</Button></div>
    <div className="ovLegend">{kinds.map(([k,name])=><span key={k}><i data-kind={k}/>{name} <b>{buckets.reduce((n,b)=>n+b[k],0)}</b></span>)}</div>
    {table?<div className="ovScroll"><table><thead><tr><th>Time</th>{kinds.map(([k,name])=><th key={k}>{name}</th>)}</tr></thead>
      <tbody>{buckets.slice(missing).toReversed().map(b=><tr key={b.at}><td>{span(b)}</td>{kinds.map(([k])=><td key={k}>{b[k]}</td>)}</tr>)}</tbody></table></div>:
    <div className="ovChart" onMouseLeave={()=>hover()}>
      <div className="ovAxis" aria-hidden="true"><span>{top}</span><span>{top/2}</span><span>0</span></div>
      <div className="ovPlot">
        {missing>0&&<div className="ovMissing" style={{width:missing/buckets.length*100+'%'}}>{missing>8&&<span>No records from this time</span>}</div>}
        {buckets.map((b,i)=>{
          const total=b.released+b.stopped
          return <button key={b.at} className="ovBar" tabIndex={total?0:-1} aria-label={span(b)+' UTC · '+kinds.map(([k,name])=>b[k]+' '+name.toLowerCase()).join(', ')}
            onMouseEnter={()=>hover(i)} onFocus={()=>hover(i)} onBlur={()=>hover()}>
            {kinds.toReversed().map(([k])=>b[k]>0&&<i key={k} data-kind={k} style={{height:b[k]/top*100+'%'}}/>)}</button>
        })}
        {b&&<div className="ovTip" role="status" style={{left:Math.min(82,Math.max(18,(on+.5)/buckets.length*100))+'%'}}><b>{span(b)}</b>
          {on<missing?<span>No records from this time</span>:kinds.map(([k,name])=><span key={k}><i data-kind={k}/>{name}<em>{b[k]}</em></span>)}</div>}
      </div>
      <div className="ovTicks" aria-hidden="true">{[0,.25,.5,.75,1].map(f=><span key={f}>{tick(buckets[0].at+f*minutes*60000,minutes)}</span>)}</div>
    </div>}
  </section>
}

const filters={all:['All',()=>true],waiting:['Needs approval',r=>tones[r.status]==='wait'],on:['Has access',r=>r.status==='Allowed'],none:['No access',r=>['No access','Not allowed','No calls left'].includes(r.status)]}

function AccessTable({rows,now,known,open,end,busy}){
  const [limit,expand]=useState(25)
  return <div className="ovAccess">
    <div className="ovScroll"><table>
      <thead><tr><th>Agent</th><th>User</th><th>Status</th><th>Tool</th><th>Connection</th><th className="ovNum">Calls used</th><th className="ovNum">Time left</th><th><span className="ovHide">Action</span></th></tr></thead>
      <tbody>{rows.slice(0,limit).map(r=>{
        const left=r.deadline-now,wait=tones[r.status]==='wait'
        return <tr key={r.id} data-tone={tones[r.status]}>
          <td><button className="ovName" onClick={()=>open(r.source)}>{r.name}</button></td><td>{r.about?.user||'–'}</td>
          <td><Status>{r.status}</Status></td>
          <td>{r.tool||'–'}</td><td>{r.connection||'–'}</td>
          <td className="ovNum">{r.limit?<><span className="ovMeter" aria-hidden="true"><i style={{width:Math.min(100,r.used/r.limit*100)+'%'}}/></span>{r.used} / {r.limit}</>:'–'}</td>
          <td className="ovNum" data-soon={known&&left<60000&&r.status!=='No access'}>{known&&r.deadline?clock(left):'–'}</td>
          <td className="ovNum">{wait?<Button kind="primary" onClick={()=>open(r.source)} aria-label={'Review the request of '+r.name}>Review</Button>:
            r.assignment?<Button kind="stop" disabled={!known||!!busy} aria-label={'Cut '+r.tool+' of '+r.name} onClick={()=>end(r)}>{busy===r.id?'Cutting…':'Cut'}</Button>:
              <Button onClick={()=>open(r.source)} aria-label={'Open '+r.name}>Open</Button>}</td>
        </tr>
      })}</tbody>
    </table></div>
    {rows.length>limit&&<button className="ivUse" onClick={()=>expand(limit+25)}>Show more · {rows.length-limit} remaining</button>}
  </div>
}

const verbs={approve:'Approved',allow:'Delegated',deny:'Denied',revoke:'Ended',cancelled:'Ended',completed:'Completed',expired:'Expired',surrendered:'Given back',revoked:'Ended'}

// What needs the owner, who can read what, and what happened, for all agents of the workspace.
export function AccessOverview({session,feeds,inventory,focus}){
  const now=useNow()
  const [filter,setFilter]=useState('all')
  const [query,search]=useState('')
  const [list,setList]=useState(false)
  const [minutes,setMinutes]=useState(15)
  const [chosen,open]=useState()
  const [busy,wait]=useState()
  const [error,fail]=useState('')
  const known=feeds.state==='Connected'
  const rows=accessRows(feeds,now),counts=useCounts(session,feeds,minutes)
  const chart=counts?.buckets&&counts
  const waiting=rows.filter(filters.waiting[1]),allowed=rows.filter(filters.on[1])
  const agents=new Set(rows.map(r=>r.agent)),runs=new Set(rows.map(r=>r.source)),reading=new Set(allowed.map(r=>r.agent))
  const links=feeds.sources.filter(s=>!['gateway','app'].includes(s.type)),failed=links.filter(s=>s.problem)
  const sum=kind=>chart?chart.buckets.reduce((n,b)=>n+b[kind],0):'–'
  const source=feeds.sources.find(s=>s.id===chosen)
  const words=query.trim().toLowerCase()
  const found=rows.filter(r=>filters[filter][1](r)&&[r.name,r.app,says(r.about),r.about?.client,r.tool,r.connection,r.target,r.status].join(' ').toLowerCase().includes(words))
  const decided=feeds.decisions.filter(d=>!d.call&&verbs[d.operation]).slice(0,8)
  const apps=feeds.sources.filter(s=>s.type==='app'),kids=source?.gateway?.execution?started(feeds.sources,source.gateway.execution):[]
  const ruled=(run,tool,to)=>apps.find(a=>a.id===feeds.sources.find(s=>s.id===run)?.app)?.allow?.filter(a=>!tool||a.tool===tool&&a.source===to)||[]
  // An end of one process does not end the approval for all of them, and a new process would get the read at once.
  const remind=(run,tool,to)=>ruled(run,tool,to).length&&fail('Done. A new process of this app still gets '+ruled(run,tool,to).map(a=>a.tool).join(', ')+'. To end that too, choose Stop under Approved for every process.')
  const unsure='The end of an approval for every process is not confirmed. Check the list under the board.'
  async function withdraw(app,rule){
    await session.send('feeds',{action:'withdraw',id:app,rule})
  }
  async function stopRule(r){
    fail('')
    wait(r.id)
    try{await withdraw(r.app.id,r.id)}catch(err){fail(err.status===503?'The end of some reads is not confirmed. Check the board.':refusal(err))}
    finally{wait()}
  }
  async function act(id,decision,run,assignment,texts,request){
    fail('')
    wait(id)
    try{await send(session,feeds.sources.find(s=>s.id===run),decision,{assignment,request});return true}
    catch(err){fail(err.status===409?texts[0]:[400,401,403,503].includes(err.status)?refusal(err):texts[1])}
    finally{wait()}
  }
  const end=async r=>await act(r.id,'end',r.source,r.assignment,[r.tool+' of '+r.name+' was over already or changed. Check the board.','The end of '+r.tool+' of '+r.name+' is not confirmed. Check the board.'])&&remind(r.source,r.tool,r.to)
  const stop=async r=>await act(r.id,'revoke',r.id,undefined,[r.name+' was over already or changed. Check the board.','The end of '+r.name+' is not confirmed. Check the board.'])&&remind(r.id)
  const reopen=r=>act(r.id,'reopen',r.source,undefined,['This read is not over yet, or the process is gone. Check the board.','Not confirmed. Check the board.'],r.request)
  // All reads that one row stands for. Each is an end of its own, so one that fails does not keep the others.
  // For all processes of an app, its approval for every process goes first, so that no new one gets the read meanwhile.
  async function cut(group,app){
    fail('')
    wait(group.id)
    const first=group.reads[0],rules=ruled(first.source,first.tool,first.to)
    const kept=app?(await Promise.allSettled(rules.map(a=>withdraw(first.agent,a.id)))).some(d=>d.status==='rejected'):false
    const done=await Promise.allSettled(group.reads.map(r=>send(session,feeds.sources.find(s=>s.id===r.source),'end',{assignment:r.assignment})))
    const missed=done.filter(d=>d.status==='rejected'&&d.reason.status!==409).length
    if(kept) fail(unsure)
    else if(missed) fail('The end of '+missed+' of '+done.length+' reads is not confirmed. Check the board.')
    else if(!app) remind(first.source,first.tool,first.to)
    wait()
  }
  // Each process ends on its own, for the same reason. The key of the app still works, so a new process can connect.
  async function clear(group){
    fail('')
    wait(group.id)
    const run=group.runs[0].id,all=!group.within
    const kept=all&&ruled(run).length>0&&await withdraw(group.runs[0].agent).then(()=>false,()=>true)
    const done=await Promise.allSettled(group.runs.map(r=>send(session,feeds.sources.find(s=>s.id===r.id),'revoke')))
    const missed=done.filter(d=>d.status==='rejected'&&d.reason.status!==409).length
    if(kept) fail(unsure)
    else if(missed) fail('The end of '+missed+' of '+done.length+' processes is not confirmed. Check the board.')
    else if(!all) remind(run)
    wait()
  }
  const n=value=>known?value:'–'
  return <div className="ov">
    <div className="ovTop">
      <div><h1>Access overview</h1><p>{session.auth?.workspace?'Workspace '+session.auth.workspace+' · ':''}<Badge live={known}>{known?'Live':feeds.state}</Badge>
        {!known&&feeds.at&&<> Last update {time(feeds.at)} UTC</>}</p></div>
      <div className="opButtons"><AlertButton/><ConnectAgent {...{session,feeds,inventory}} focus={view=>view!=='Access'&&focus(view)}/></div>
    </div>
    {feeds.state==='Disconnected'&&<p role="alert">The dashboard lost the connection to its host. The board shows the last known state.</p>}
    {error&&<p role="alert">{error}</p>}
    <div className="ovTiles">
      <Tile name="Needs approval" value={n(waiting.length)} tone={waiting.length?'wait':undefined} onClick={()=>setFilter('waiting')}
        note={waiting.length?'Next one ends in '+clock(Math.min(...waiting.map(r=>r.deadline))-now):'Nothing waits for you'}/>
      <Tile name="Agents with access" value={n(reading.size)} note={'of '+agents.size+' connected'+(runs.size>agents.size?' · '+runs.size+' processes':'')} onClick={()=>setFilter('on')}/>
      <Tile name="Open reads" value={n(allowed.length)} note={allowed.length?'Next one ends in '+clock(Math.min(...allowed.map(r=>r.deadline))-now):'No read is allowed'} onClick={()=>setFilter('on')}/>
      <Tile name="Calls stopped" value={sum('stopped')} note={'Last '+ranges.find(r=>r[0]===minutes)[1]+' · '+sum('released')+' released'} onClick={()=>focus('Activity')}/>
      <Tile name="Connections" value={n(links.length-failed.length)} tone={failed.length?'bad':undefined} note={failed.length?failed.length+' of '+links.length+' failed':'of '+links.length+' working'} onClick={()=>focus('Connections')}/>
    </div>
    <section className="ovPanel" aria-label="Who can read what now">
      <div className="ovHead"><h2>Who can read what now</h2>
        <div className="ovTabs" role="group" aria-label="Filter access">{Object.entries(filters).map(([key,[name,test]])=>
          <Button key={key} aria-pressed={filter===key} onClick={()=>setFilter(key)}>{name} <code>{new Set(rows.filter(test).map(r=>r.source)).size}</code></Button>)}</div>
        <input type="search" aria-label="Search access" placeholder="Search agent, user, tool or connection" value={query} onChange={e=>search(e.target.value)}/>
        <Button aria-pressed={list} onClick={()=>setList(!list)}>{list?'Show board':'Show list'}</Button>
      </div>
      {list?found.length>0&&<AccessTable {...{rows:found,now,known,open,end,busy}}/>:
        found.length>0&&<Switchboard {...{session,feeds,rows:found,now,known,busy,end,cut,stop,clear,reopen,open,fail,focus}}/>}
      {!found.length&&<p className="ovEmpty">{rows.length?'Nothing matches.':'No agent is connected. Connect one, or add the sample agent to see how it works.'}</p>}
    </section>
    <Standing apps={apps} stop={stopRule} {...{known,busy}}/>
    <div className="ovGrid">
      {chart?<CallChart {...{...chart,setMinutes}}/>:
        <section className="ovPanel ovCalls"><div className="ovHead"><h2>Calls to tools</h2></div><p className="ovEmpty" role="status">{counts?.failed?'Could not read the history.':'Reading the history…'}</p></section>}
      <section className="ovPanel" aria-label="Latest decisions">
        <div className="ovHead"><h2>Latest decisions</h2><Button onClick={()=>focus('Activity')}>View all ↗</Button></div>
        <ol className="ovList">{decided.map(d=><li key={d.seq}><b>{verbs[d.operation]}</b><span>{called(feeds,d.execution)}</span><time>{time(d.received)}</time></li>)}</ol>
        {!decided.length&&<p className="ovEmpty">No decision since the host started.</p>}
      </section>
      <section className="ovPanel" aria-label="Connection health">
        <div className="ovHead"><h2>Connections</h2><Button onClick={()=>focus('Connections')}>Manage ↗</Button></div>
        <ol className="ovList">{links.toSorted((a,b)=>!!b.problem-!!a.problem).slice(0,8).map(s=><li key={s.id}><b>{s.name}</b>
          <span title={s.problem||evidence(s).join(' · ')}>{s.address}</span><span className="ovStatus" data-tone={s.problem?'bad':'on'}><i/>{s.state}</span></li>)}</ol>
        {!links.length&&<p className="ovEmpty">No tool is connected yet.</p>}
      </section>
    </div>
    {chosen&&<Dialog key={chosen} className="ovDrawer" label="Agent access" close={()=>open()}>
      <div className="ovHead"><h2>{!source?'This agent is gone':source.state==='Needs approval'?'Review request':'Agent access'}</h2><Button onClick={()=>open()}>Close</Button></div>
      {source?.gateway?.closed?<p role="status">This process is over. It has no access.</p>:
        source&&<AgentAccess {...{session,feeds,source}}/>}
      {kids.length>0&&<div className="ovChain"><Button kind="stop" disabled={!known||!!busy} onClick={()=>clear({id:source.id,within:true,runs:[source,...kids]})}>
        {busy===source.id?'Ending…':source.gateway.closed?'End the '+kids.length+' that it started':'End this and the '+kids.length+' that it started'}</Button>
        <small>{kids.map(k=>k.name).join(', ')}</small></div>}
      {source?.gateway?.execution&&<Timeline key={source.id} {...{session,feeds,source,open}}/>}
    </Dialog>}
  </div>
}
