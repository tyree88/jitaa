import {checks} from './investigation.mjs'
import {Button} from '../../ui/button'

function outcome(scope,events) {
  if (!scope) return ''
  if (scope.check==='repair') {
    if (events.some(e=>e.kind==='verified')) return 'Verified'
    if (events.some(e=>e.kind==='repairStopped')) return 'Stopped'
    if (events.some(e=>e.kind==='applied')) return 'Applied'
  }
  if (scope.state==='Closed' && scope.releases) return scope.releases+' released'
  return scope.state
}

function Wire({delta=0,live}) {
  const y = 32 + delta*64
  return <svg className="dbEdge" viewBox="0 0 100 64" aria-hidden="true" preserveAspectRatio="none">
    <path d={`M0 ${y} C50 ${y} 50 32 100 32`} data-live={live}/>
    <path d="M90 28 98 32 90 36"/>
  </svg>
}

export function AccessMap({model,roles,events,filter,setFilter,select,selected}) {
  const {agents,scopes} = model
  const focused = scopes.find(s=>s.event.seq===filter.scope)
  const granted = scopes.filter(s=>s.grant && !s.end).length
  const results = focused ? model.activity.filter(row=>row.scope===focused &&
    ['released','verified','verifying'].includes(row.event.kind)) : []
  return <section className="dbAccess ivBox" aria-label="Agent access map">
    <div className="opRow">
      <h2>Access map</h2><code>{granted+' active · '+scopes.length+' requests'}</code>
    </div>
    <div className="dbGraph">
      <div className="dbHead"><span>Agent</span><span>Permission</span><span>Resource</span></div>
      {agents.map(({id,state})=>{
        const edges = scopes.filter(s=>s.id===id)
        const catalog = events.find(e=>e.alias===id && e.kind==='catalog')
        const agentSelected = filter.agent===id
        return <div key={id} data-agent={id} className="dbLane" data-muted={!!filter.agent && filter.agent!==id}>
          <button className="dbActor" aria-pressed={agentSelected}
            onClick={()=>setFilter({agent:agentSelected?'':id})}>
            <span>{id.toUpperCase()}</span><b>{roles[id]}</b><small>{state}</small>
          </button>
          <div className="dbPaths">
            {!edges.length && <p className="dbUnassigned">{catalog ?
              catalog.trace.items.length+' identities discovered · No access requested' : 'No access requested'}</p>}
            {edges.map((s,i)=>{
              const item = s.items[0]
              const multi = s.items.length>1
              const pressed = focused===s
              const status = outcome(s,events)
              const action = s.check==='repair'?'PATCH':'GET'
              const trace = s.items.map(t=>t.namespace+'/'+t.name).join(', ')
              const pick = ()=>setFilter({scope:pressed?null:s.event.seq})
              return <div key={s.event.seq} className="dbPath" data-state={s.state}
                data-muted={!!focused&&!pressed || !!selected&&!s.items.some(t=>t.uid===selected)}>
                <Wire delta={(edges.length-1)/2-i} live={s.state==='Active'}/>
                <Button aria-pressed={pressed} onClick={pick} title={s.event.trace.fields.join(' · ')}
                  aria-label={roles[id]+' · '+checks[s.check]+' · '+status}>
                  <b>{checks[s.check]}</b><small>{status}</small>
                </Button>
                <Wire live={s.state==='Active'}/>
                <Button title={trace} aria-pressed={!!selected && s.items.some(t=>t.uid===selected)}
                  onClick={()=>multi?pick():select(selected===item.uid?'':item.uid)}>
                  <b>{multi?s.items.length+' '+item.kind+'s':item.name}</b>
                  <small>{action} · {multi?'Review UIDs':item.namespace}</small>
                </Button>
              </div>
            })}
          </div>
        </div>
      })}
    </div>
    {focused ? <div className="dbInspect" data-agent={focused.id}>
      <div className="opRow"><b>{roles[focused.id]} · {checks[focused.check]}</b>
        <Button onClick={()=>setFilter({scope:null})}>Clear permission ×</Button></div>
      <p>{focused.event.trace.fields.join(' · ')}</p>
      {focused.items.map(t=>{
        const result = results.findLast(row=>row.target?.uid===t.uid)?.event
        return <div key={t.uid}>
          <button className="ivUse" onClick={()=>select(t.uid)}>{t.namespace} / {t.name} ↗</button>
          <code>UID {t.uid}</code>
          <code>{result ? JSON.stringify(result.trace.data) : 'No data released'}</code>
        </div>
      })}
    </div> : <p>Select a worker, permission or resource to filter activity.</p>}
  </section>
}
