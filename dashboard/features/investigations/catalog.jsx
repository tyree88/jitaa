import {Question} from './diagnosis'
import {Landscape} from './landscape'
import {Cube} from '../../ui/cube'
import {Button} from '../../ui/button'

const ids = ['a','b']

export const names = kind => kind === 'Pod' ? ['Readiness','Restarts'] :
  kind === 'Job' ? ['Completions','Failures'] : ['Readiness','Rollout']

const descriptions = {
  Readiness:'Check how many instances are ready to serve.',
  Rollout:'Compare updated instances with the desired count.',
  Restarts:'Count restarts across application containers.',
  Completions:'Compare successful pods with the job target.',
  Failures:'Count failed pods for this job.',
}

export function Catalog({session,back,panel,focus,draft,setDraft,sync}) {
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
        {back && <Button onClick={back}>Last task</Button>}
      </div>
    </div>
    {idle ? <section className="ivBox dbEmpty">
      <h2>{idle[0]}</h2><p>{idle[1]}</p>
      <div className="opButtons"><Button kind="primary" onClick={()=>focus('Overview')}>Open investigation</Button>
        <Button onClick={()=>focus('Resources')}>Browse resources</Button></div>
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
          <div className="opButtons"><Button disabled={loading} onClick={refresh}>↻ Refresh</Button></div></div>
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
            listed.map(item=><Button key={item.uid} aria-pressed={selected?.uid===item.uid}
              onClick={()=>update({selection:selected?.uid===item.uid ? null : item})}>
              <Cube kind={item.kind}/><span><b>{item.name}</b><code>{item.namespace}</code></span><span>{item.kind}</span>
            </Button>)}
        </div>
      </section>
      {!selected ? <section className="wkPlan">
        {selection && catalog && <p role="alert">{selection.name} was removed or replaced. Select a current UID.</p>}
        <h2>Workload inventory</h2>
        <p>Choose a kind to filter the list, then select a workload to inspect its identity or configure checks.</p>
        <div className="dbKinds">{[...new Set(items.map(item=>item.kind))].sort().map(k=>{
          const count = items.filter(item=>item.kind===k).length
          return <Button key={k} aria-pressed={kind===k} onClick={()=>update({kind:kind===k?'':k})}>
            <Cube kind={k}/><span>{k}</span><b>{count}</b>
          </Button>
        })}</div>
      </section> : <section className="wkPlan">
        <div className="opRow"><h3>Selected resource</h3><Button onClick={()=>update({selection:null})}>Clear ×</Button></div>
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
          <Button key={id} aria-pressed={mode===id} onClick={()=>configure({mode:id})}>{label}</Button>)}</div>
        {selected && names(selected.kind).map((name,i)=><label key={name} className="wkRole" data-agent={ids[i]}>
          <span className="agent">{ids[i].toUpperCase()}</span><div><b>{name}</b><p>{descriptions[name]}</p></div>
          <input type="checkbox" aria-label={name} checked={checks.includes(ids[i])} onChange={e=>
            configure({checks:e.target.checked ? [...checks,ids[i]] : checks.filter(id=>id!==ids[i])})}/></label>)}
        <div className="opButtons"><Button kind="primary" disabled={!ready || !checks.length}
          onClick={()=>session.act('workloads',{uid:selected.uid,mode,focus:checks.length===2?'both':checks[0]})}>Start task →</Button></div>
        <p>Each selected agent discovers the target and requests read access. Status stays private until you approve.</p>
      </section>}
    </div>
    <p className="rsNote">Kubernetes metadata · Refreshes every 15 seconds. Inventory filters only change the list.</p></>}
  </>
}

export const empty = {
  'Access map':['No access paths','Connections appear when a worker requests a permission on a specific resource.'],
  Requests:['No requests to review','An investigation must request access before a worker can read status or apply a change.'],
  Assignments:['No grants issued','Approved requests appear here with their exact targets, allowed fields and time limits.'],
  Workers:['No workers started','The host creates disposable worker pods when you start a task.'],
  Decisions:['No decisions recorded','Model choices, owner decisions and release outcomes appear here during a run.'],
  Replay:['No investigation to replay','A closed task can be replayed one event at a time.'],
}
