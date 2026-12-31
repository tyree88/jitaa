import {useState} from 'react'
import {tones} from '../history/activity'
import {useRefresh} from '../history/use-refresh'
import {stamp} from '../live-graph/network.mjs'
import {Button} from '../../ui/button'
import {fold} from './overview.mjs'

const time=at=>stamp(at).slice(0,8)

// What the host recorded for one process, and the processes that name it as their parent. A parent is a claim of the app.
export function Timeline({session,feeds,source,open}){
  const {execution}=source.gateway,{parent,parentName}=source.about||{}
  const [limit,more]=useState(100)
  const [found,set]=useState()
  const [failed,fail]=useState(false)
  useRefresh(async current=>{
    try{
      const ask=(query,limit)=>session.send('feeds',{action:'history',query,limit})
      const [own,below]=await Promise.all([ask(execution,limit),ask(execution+' registered',1000)])
      if(!current()) return
      set({rows:fold(own.rows.filter(r=>r.execution===execution)),more:own.more,started:below.rows.filter(r=>r.parent===execution)})
      fail(false)
    }catch{if(current()) fail(true)}
  },execution+limit+feeds.state,feeds.events[0]?.seq)
  const link=(id,name)=>{
    const known=feeds.sources.find(s=>s.gateway?.execution===id)
    return known?<><button className="ovName" onClick={()=>open(known.id)}>{name||known.name}</button><span>{known.state}</span></>:
      <><b>{name||'A process that is gone'}</b><span>Over</span></>
  }
  return <section className="ovTimeline" aria-label="History of this process">
    {parent&&<><h3>Started by</h3><ol className="ovList"><li>{link(parent,parentName)}</li></ol></>}
    {found?.started.length>0&&<><h3>Started {found.started.length===1?'1 process':found.started.length+' processes'}</h3>
      <ol className="ovList">{found.started.map(r=><li key={r.execution}>{link(r.execution,r.actor)}{r.purpose&&<span>{r.purpose}</span>}</li>)}</ol></>}
    <h3>History (UTC)</h3>
    {failed&&<p role="alert">Could not read the history.</p>}
    {!found&&!failed&&<p role="status">Reading the history…</p>}
    <ol className="ovList">{found?.rows.map(r=><li key={r.first}>
      <time title={new Date(r.at).toISOString()}>{time(r.since)}{r.n>1&&' – '+time(r.at)}</time>
      <span className="ovStatus" data-tone={tones[r.operation]}><i/>{r.operation}{r.n>1&&' ×'+r.n}</span>
      <span>{[r.tool,r.principal&&'by '+r.principal].filter(Boolean).join(' · ')}</span></li>)}</ol>
    {found?.more&&limit<1000&&<Button onClick={()=>more(1000)}>Show older events</Button>}
  </section>
}
