import {useState} from 'react'
import {useRefresh} from './use-refresh'
import {Button} from '../../ui/button'

const groups=[['','All'],['decision','Decisions'],['call','Calls'],['agent','Agents'],['connection','Connections']]
const ranges=[['','Any time'],['1','Last hour'],['24','Last 24 hours'],['168','Last 7 days']]
export const tones={Approved:'on',Released:'on','Delegation allowed':'on','Approved for every process':'on','Stopped for every process':'bad',Withheld:'bad',Blocked:'bad',Failed:'bad',Denied:'bad',Revoked:'bad','End unconfirmed':'bad','Approval refused':'bad',Unavailable:'bad'}
const stamp=at=>new Date(at).toISOString().replace('T',' ').slice(0,19)
const columns=[['at','Time (UTC)'],['actor','Agent or connection'],['user','User'],['operation','Event'],['tool','Tool'],['target','Target'],['principal','Owner']]

// A cell of a spreadsheet that starts with one of these signs runs as a formula there.
export const csv=rows=>[[...columns.map(([,name])=>name),'Result','Execution','Call'],
  ...rows.map(r=>[stamp(r.at),r.actor,r.user,r.operation,r.tool,r.target,r.principal,r.result,r.execution,r.call])]
  .map(cells=>cells.map(c=>'"'+String(c??'').replace(/^[=+\-@\t\r]/,"'$&").replaceAll('"','""')+'"').join(',')).join('\r\n')

function save(rows){
  const link=document.createElement('a')
  link.href=URL.createObjectURL(new Blob([csv(rows)],{type:'text/csv'}))
  link.download='activity-'+new Date().toISOString().slice(0,19).replaceAll(':','-')+'.csv'
  link.click()
  setTimeout(()=>URL.revokeObjectURL(link.href),2000)
}

// The history of the workspace. The host searches it, so a match can be older than what any page holds.
export function Activity({session,feeds}){
  const [query,setQuery]=useState('')
  const [group,setGroup]=useState('')
  const [hours,setHours]=useState('')
  const [steps,setSteps]=useState(false)
  const [page,set]=useState({rows:[]})
  const [state,say]=useState('Reading the history…')
  const [open,show]=useState()
  const ask=(before,limit=100)=>session.send('feeds',{action:'history',query:query.trim(),limit,steps,...(group&&{group}),
    ...(hours&&{from:Date.now()-hours*3600000}),...(before&&{before})})
  const problem=err=>err.status===401?'Your session expired. Sign in again.':'Could not read the history.'
  const key=[query,group,hours,steps,feeds.state].join('\n')
  useRefresh(async current=>{
    try{
      const found=await ask()
      if(!current()) return
      // A new event must not take away the older pages that the owner opened.
      const last=found.rows.at(-1)?.seq??0
      set(old=>old.key===key&&old.older?{...found,rows:[...found.rows,...old.rows.filter(r=>r.seq<last)],more:old.more,older:true,key}:{...found,key})
      say('')
    }catch(err){if(current()) say(problem(err))}
  },key,feeds.events[0]?.seq)
  async function older(){
    try{
      const found=await ask(page.rows.at(-1).seq)
      set(old=>({...old,rows:[...old.rows,...found.rows],more:found.more,older:true}))
    }catch(err){say(problem(err))}
  }
  async function exported(){
    say('Preparing the file…')
    try{
      const rows=[]
      let more=true
      while(more&&rows.length<10000){
        const found=await ask(rows.at(-1)?.seq,1000)
        rows.push(...found.rows)
        more=found.more
      }
      save(rows)
      say(more?'The file has the newest 10,000 events. Choose a shorter time or a search for the others.':'')
    }catch(err){say(problem(err))}
  }
  function trace(id){setGroup('');setHours('');setSteps(true);setQuery(id)}
  return <div className="ov">
    <div className="ovTop">
      <div><h1>Activity</h1><p>Decisions, calls and changes that this host recorded{page.since?' since '+stamp(page.since).slice(0,16)+' UTC':''}. It stays when an agent or a connection is gone.</p></div>
      <div className="opButtons"><Button disabled={!page.rows.length} onClick={exported}>Export CSV</Button></div>
    </div>
    <section className="ovPanel" aria-label="Activity log">
      <div className="ovHead">
        <div className="ovTabs" role="group" aria-label="Filter events">{groups.map(([key,name])=>
          <Button key={key} aria-pressed={group===key} onClick={()=>setGroup(key)}>{name}</Button>)}</div>
        <label className="acSteps"><input type="checkbox" checked={steps} disabled={!!group} onChange={e=>setSteps(e.target.checked)}/> Every step</label>
        <select aria-label="Time range" value={hours} onChange={e=>setHours(e.target.value)}>{ranges.map(([value,name])=><option key={value} value={value}>{name}</option>)}</select>
        <input type="search" aria-label="Search activity" maxLength={200} placeholder="Search agent, user, tool or ID" value={query} onChange={e=>setQuery(e.target.value)}/>
      </div>
      {state&&<p className="ovEmpty" role="status">{state}</p>}
      <div className="ovScroll"><table>
        <thead><tr>{columns.map(([key,name])=><th key={key}>{name}</th>)}</tr></thead>
        <tbody>{page.rows.map(r=>[
          <tr key={r.seq}>
            <td><button className="ovName" aria-expanded={open===r.seq} onClick={()=>show(open===r.seq?undefined:r.seq)}>{stamp(r.at)}</button></td>
            <td><b>{r.actor}</b></td><td>{r.user||'–'}</td><td><span className="ovStatus" data-tone={tones[r.operation]}><i/>{r.operation}</span></td>
            <td>{r.tool||'–'}</td><td>{r.target||'–'}</td><td>{r.principal||'–'}</td>
          </tr>,
          open===r.seq&&<tr key={r.seq+'/more'} className="acMore"><td colSpan={columns.length}><dl>{Object.entries({Result:r.result,Purpose:r.purpose,'Started by':r.parentName||r.parent,Program:r.client,Execution:r.execution,Call:r.call,Request:r.request,Assignment:r.assignment,
            Connection:r.provider,'Allowed fields':r.fields,Duration:r.duration!==undefined?r.duration+' ms':undefined}).filter(([,v])=>v).map(([name,value])=>
            <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
            {r.call&&<Button onClick={()=>trace(r.call)}>All steps of this call</Button>}
            {r.execution&&<Button onClick={()=>trace(r.execution)}>All events of this run</Button>}</td></tr>,
        ])}</tbody>
      </table></div>
      {!state&&!page.rows.length&&<p className="ovEmpty">{query||group||hours?'Nothing matches.':'Nothing happened yet.'}</p>}
      {page.more&&<button className="ivUse" onClick={older}>Show older events</button>}
    </section>
  </div>
}
