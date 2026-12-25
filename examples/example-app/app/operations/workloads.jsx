import { useEffect, useState } from 'react'
import { Question } from './diagnosis'
import { Run, Cube } from './investigation.jsx'
import {Connections,useCatalog} from './connections'
import {Network} from './network'
import Landscape from './landscape'
import './workloads.css'
import './dashboard.css'

const ids = ['a','b']
const names = kind => kind === 'Pod' ? ['Readiness','Restarts'] :
  kind === 'Job' ? ['Completions','Failures'] : ['Readiness','Rollout']
const descriptions = {
  Readiness:'Check how many instances are ready to serve.',
  Rollout:'Compare updated instances with the desired count.',
  Restarts:'Count restarts across application containers.',
  Completions:'Compare successful pods with the job target.',
  Failures:'Count failed pods for this job.',
}
const empty = {
  'Access map':['No access paths','Connections appear when a worker requests a permission on a specific resource.'],
  Requests:['No requests to review','An investigation must request access before a worker can read status or apply a change.'],
  Assignments:['No grants issued','Approved requests appear here with their exact targets, allowed fields and time limits.'],
  Workers:['No workers started','The host creates disposable worker pods when you start a task.'],
  Decisions:['No decisions recorded','Model choices, owner decisions and release outcomes appear here during a run.'],
  Replay:['No investigation to replay','A closed task can be replayed one event at a time.'],
}

function Catalog({session,back,panel,focus,draft,setDraft,sync}) {
  const {catalog,loading,error,refresh}=sync
  const {items=[],context,observedAt} = catalog || {}
  const {selection,query='',namespace='',kind='',options={},pin,question=''} = draft
  const update = fields=>setDraft(prev=>({...prev,...fields}))
  const ready = !session.busy && !!catalog && !error
  const listed = items.filter(item => (!namespace || namespace === item.namespace) && (!kind || kind===item.kind) &&
    [item.name,item.namespace,item.kind,item.uid].join(' ').toLowerCase().includes(query.trim().toLowerCase()))
  const selected = items.find(item=>item.uid===selection?.uid)
  const missing = pin && catalog && !items.some(item=>item.uid===pin.uid)
  const {checks=ids,mode='watch'} = options[selected?.uid] || {}
  function configure(fields) {
    update({options:{...options,[selected.uid]:{checks,mode,...fields}}})
  }
  const inventory = panel.name==='Resources'
  const idle = empty[panel.name]
  return <>
    <div className="opRow opTitle">
      <h1>{panel.name==='Overview'?'Investigations':panel.name}</h1>
      <div className="opButtons">
        <button className="ivTag" aria-label="Inspect inventory sync" onClick={()=>focus('Connections')}><i data-live={ready}/>{error?'Discovery failed':!catalog?'Connecting…':
          context+' · '+new Date(observedAt).toISOString().slice(11,19)+' UTC ↗'}</button>
        {back && <button onClick={back}>Last task</button>}
      </div>
    </div>
    {idle ? <section className="ivBox dbEmpty">
      <h2>{idle[0]}</h2><p>{idle[1]}</p>
      <div className="opButtons"><button className="opPrimary" onClick={()=>focus('Overview')}>Open investigation</button>
        <button onClick={()=>focus('Resources')}>Browse resources</button></div>
    </section> : <>
    {!inventory && <div className="dbIntro">
      <Question session={session} ready={ready && !missing} question={question} setQuestion={question=>update({question})}
        pin={pin} unpin={()=>update({pin:null})}/>
      <Landscape items={items} context={context} loading={!catalog && loading} error={error} namespace={namespace}
        choose={namespace=>update({namespace})}/>
    </div>}
    {missing && <p role="alert">The pinned UID is gone. Remove the target or pin a current workload.</p>}
    {error && <p role="alert">Cluster discovery failed. {catalog && 'Showing the last snapshot.'} Check kind and refresh.</p>}
    <div className="wkGrid">
      <section className="wkInventory">
        <div className="opRow"><h2>Cluster resources <code>{listed.length} / {items.length}</code></h2>
          <div className="opButtons"><button disabled={loading} onClick={refresh}>↻ Refresh</button></div></div>
        <div className="opFilters">
          <input type="search" placeholder="Name or UID" aria-label="Search workloads" value={query}
            onChange={e=>update({query:e.target.value})}/>
          <select aria-label="Namespace" value={namespace} onChange={e=>update({namespace:e.target.value})}>
            <option value="">All namespaces</option>
            {[...new Set([...items.map(i=>i.namespace),namespace].filter(Boolean))].sort().map(ns=><option key={ns}>{ns}</option>)}
          </select>
          <select aria-label="Kind" value={kind} onChange={e=>update({kind:e.target.value})}>
            <option value="">All kinds</option>
            {[...new Set([...items.map(i=>i.kind),kind].filter(Boolean))].sort().map(k=><option key={k}>{k}</option>)}
          </select>
        </div>
        <div className="wkList" aria-label="Workload inventory">
          {!catalog ? <p role="status">{error?'No inventory available.':'Reading cluster metadata…'}</p> :
            !listed.length ? <p>No matching workloads. Change the filters or refresh discovery.</p> :
            listed.map(item=><button key={item.uid} aria-pressed={selected?.uid===item.uid}
              onClick={()=>update({selection:selected?.uid===item.uid ? null : item})}>
              <Cube kind={item.kind}/><span><b>{item.name}</b><code>{item.namespace}</code></span><span>{item.kind}</span>
            </button>)}
        </div>
      </section>
      {!selected ? <section className="wkPlan">
        {selection && catalog && <p role="alert">{selection.name} was removed or replaced. Select a current UID.</p>}
        <h2>Workload inventory</h2>
        <p>Choose a kind to filter the list, then select a workload to inspect its identity or configure checks.</p>
        <div className="dbKinds">{[...new Set(items.map(item=>item.kind))].sort().map(k=>{
          const count = items.filter(item=>item.kind===k).length
          return <button key={k} aria-pressed={kind===k} onClick={()=>update({kind:kind===k?'':k})}>
            <Cube kind={k}/><span>{k}</span><b>{count}</b>
          </button>
        })}</div>
      </section> : <section className="wkPlan">
        <div className="opRow"><h3>Selected resource</h3><button onClick={()=>update({selection:null})}>Clear ×</button></div>
        <h2>{selected.name}</h2>
        <code>{selected.namespace} / {selected.kind}</code>
        <code>UID {selected.uid}</code>
        {!listed.includes(selected) && <p>Outside current filters</p>}
        {selected.kind!=='Job' && <button className="ivUse" onClick={()=>{
          update({pin:selected})
          focus('Overview')
          requestAnimationFrame(()=>document.getElementById('issue')?.focus())
        }}>Use in question ↑</button>}
        <div className="wkModes">{[['watch','Monitor changes'],['snapshot','Check once']].map(([id,label])=>
          <button key={id} aria-pressed={mode===id} onClick={()=>configure({mode:id})}>{label}</button>)}</div>
        {selected && names(selected.kind).map((name,i)=><label key={name} className="wkRole" data-agent={ids[i]}>
          <span className="agent">{ids[i].toUpperCase()}</span><div><b>{name}</b><p>{descriptions[name]}</p></div>
          <input type="checkbox" aria-label={name} checked={checks.includes(ids[i])} onChange={e=>
            configure({checks:e.target.checked ? [...checks,ids[i]] : checks.filter(id=>id!==ids[i])})}/></label>)}
        <div className="opButtons"><button className="opPrimary" disabled={!ready || !checks.length}
          onClick={()=>session.act('workloads',{uid:selected.uid,mode,focus:checks.length===2?'both':checks[0]})}>Start task →</button></div>
        <p>Each selected agent discovers the target and requests read access. Status stays private until you approve.</p>
      </section>}
    </div>
    <p className="rsNote">Kubernetes metadata · Refreshes every 15 seconds. Inventory filters only change the list.</p></>}
  </>
}

export default function Workloads({session,feeds,mast,panel,focus,download,draft,setDraft,selection,select,graph,setGraph}) {
  const {latest,events,error} = session
  const [editing,edit] = useState(false)
  const active = latest?.phase==='automatic'
  const compose = !latest || (!active && editing)
  useEffect(()=>{
    if (active) edit(false)
  },[active])
  const history = latest && editing && empty[panel.name]
  // With an agent or a connection of the gateway selected, each tool panel shows that selection.
  const followed = selection.source && !['run','lab'].includes(selection.source) && empty[panel.name]
  const sources = ['Connections','Live graph'].includes(panel.name) || followed
  const research=latest?.example==='research'
  const labels=research?['Code','Docs']:events[0]?.trace?.mode==='diagnose'?['Triage','Pod diagnosis']:
    latest?names(events[0].trace.target.kind):[]
  const roles={a:labels[0],b:labels[1]}
  const sync = useCatalog(session,session.run!==undefined && !session.pending && !error &&
    (sources || (compose && !history && !session.busy)))
  const connections = sources && (panel.name==='Connections'?
    <Connections session={session} inventory={sync} focus={focus} feeds={feeds}/>:
    <Network {...{session,inventory:sync,focus,roles,feeds,panel:panel.name,selection,select,graph,setGraph}}/>)
  useEffect(()=>{ window.scrollTo(0,0) },[latest?.run,compose])
  return <div className="ops research workloads ivWorkspace">
    {mast}
    <main className="ivWidth">
      {error && <p role="alert">{error}<button onClick={()=>location.reload()}>Reconnect</button></p>}
      {research && sources ? <>
        {active && <div className="opButtons">
          <button onClick={()=>focus('Overview')}>Return to project research</button>
          {Object.entries(latest.workers).filter(([,w])=>w.execution!=='Exited').map(([id])=>
            <button key={id} onClick={()=>session.interrupt(id)}>Revoke {roles[id]}</button>)}
        </div>}
        {connections}
      </> : compose && !history ? connections || <Catalog panel={panel} sync={sync} draft={draft} setDraft={setDraft} focus={focus}
        session={{...session,act:(...args)=>{focus('Overview',true);session.act(...args)}}}
        back={latest ? ()=>{edit(false);focus('Overview')} : undefined}/> :
        <Run {...{connections,panel,session,selection,select}} key={latest.run} start={()=>{focus('Overview');setDraft({});if(selection.agent) select({});edit(true)}} download={()=>download(events)}
          roles={labels}/>}
    </main>
  </div>
}
