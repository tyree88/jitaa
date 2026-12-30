import {useEffect,useState} from 'react'
import {Button} from '../../ui/button'

export function Route({events,active,position,seek}) {
  const snapshot = events.slice(0,position)
  const change = snapshot.find(e=>e.trace?.change)
  const stages = [
    ['Discover',['catalog']], ['Request',['requested']], ['Inspect',['opening','released']],
  ]
  if (snapshot[0].mode==='watch') stages.push(['Monitor',['watching']])
  if (change) stages.push(['Review',['repair']], ['Apply',['applying','applied']], ['Verify',['checking','verified']])
  const reached = stages.map(([,kinds])=>snapshot.find(e=>kinds.includes(e.trace?.change?'repair':e.kind)))
  const last = reached.findLastIndex(Boolean)
  const verified = snapshot.some(e=>e.kind==='verified')
  const complete = snapshot.at(-1).phase==='finished'
  const stop = complete && snapshot.some(e=>['declined','revoked','expired','failure','repairStopped'].includes(e.kind))
  const workers = Object.values(snapshot.at(-1).workers)
  const count = permission=>workers.filter(worker=>worker.permission===permission).length
  const totals = ['Active','Pending','Revoked','Denied','Expired'].filter(count)
    .map(key=>count(key)+' '+key.toLowerCase())
  const summary = verified?'Rollout verified':complete?'Task closed':totals.join(' · ') || 'No current grants'
  const released = snapshot.filter(e=>e.kind==='released').length
  return <section className="dbRoute" aria-label="Investigation progress">
    <ol>{stages.map(([name],i)=>
      <li key={name} data-phase={reached[i] ? i===last&&stop?'stop':i===last&&!verified&&!complete?'current':'done' : 'idle'}>
        <span>{reached[i] && (i<last || verified) ? '✓' : i+1}</span>{name}
      </li>)}</ol>
    <code>{summary} · {released} released</code>
    {!active && seek && <div className="dbScrub">
      <span>{position===events.length?'Replay':'Read only'}</span>
      <div className="dbTrack">
      <div className="dbMarkers" aria-hidden="true">{events.map(e=><i key={e.seq} data-agent={e.alias} data-type={e.kind} data-past={e.seq<=position} />)}</div>
      <input type="range" aria-label="Replay investigation" min="1" max={events.length} value={position}
        onChange={e=>seek(Number(e.target.value))}/>
      </div><code>{position} / {events.length}</code>
      {position!==events.length && <Button onClick={()=>seek(events.length)}>Latest</Button>}
    </div>}
  </section>
}

export function Repair({scope,events,session,select,replay}) {
  const {event,id,state,grant,end} = scope
  const {change,expires} = event.trace
  const {target,pod,container,path,before,after,desired,generation,ready,samples,duration} = change
  const timeline = events.slice(event.seq)
  const applied = timeline.some(e=>e.kind==='applied')
  const stopped = timeline.find(e=>e.kind==='repairStopped')
  const observations = timeline.filter(e=>['verified','verifying'].includes(e.kind))
  const observed = observations.at(-1)?.trace.data
  const success = observed?.healthy
  const pending = state==='Pending' && !replay && session.latest.phase==='automatic' &&
    !timeline.some(e=>e.kind==='revoking' && e.alias===id)
  const [now,tick] = useState(Date.now)
  useEffect(()=>{
    if (!pending) return
    const timer=setInterval(()=>tick(Date.now()),500)
    return ()=>clearInterval(timer)
  },[pending])
  const title = success?'Repair verified':stopped?'Repair unverified':end?'Repair '+state.toLowerCase():
    applied?'Verifying rollout':grant?'Applying change':'Review repair'
  return <section tabIndex={-1} id={'access-'+id} className="ivBox ivRequest dbRepair"
    data-result={success?'ok':stopped||end?'halt':'open'} aria-label="Deployment repair">
    <div className="opRow"><h2 role="status">{title}</h2><code>Deployment · {target.namespace} / {target.name}</code></div>
    <p>{success?'Kubernetes observed the new generation. All desired replicas are updated, ready and available.':
      stopped?.reason || (end&&!grant?'No change was authorized.':event.reason)}</p>
    <div className="dbDiff">
      <div><b>{container}</b><code>spec.template.spec.containers[0].readinessProbe.{change.method}</code></div>
      <code>−  port: {before}</code><code>+  port: {after}</code>
    </div>
    <div className="dbReadout">
      <span>{observed?"Generation":"Proposed generation"}<b>{generation} → {observed?.generation ?? generation+1}</b></span>
      <span>Ready before<b>{ready} / {desired}</b></span>
      <span>Ready now<b>{observed ? observed.readyReplicas+' / '+observed.desired:'—'}</b></span>
      <span>Available<b>{observed ? observed.availableReplicas+' / '+observed.desired:'—'}</b></span>
    </div>
    <details><summary><span>Patch scope and evidence</span></summary>
      <code>Cluster {event.trace.context} · {target.namespace}</code>
      <code>Owner reference {event.trace.ownerRef}</code>
      <code>Worker pod UID {event.trace.executionRef}</code>
      <code>Deployment UID {target.uid}</code><code>replace {path} → {after}</code>
      <p>The host checks ownership, readiness, version and the old port before sending one patch.
      The declared port is a candidate. The rollout may fail if the service listens elsewhere.</p>
      <button className="ivUse" onClick={()=>select(pod.uid)}>Trace failed probe · {pod.name} ↗</button>
    </details>
    {!end && !replay && !success && !stopped && <>
      <p>{applied?'Stopping verification leaves the applied change in place.':
        'This replaces pods through a rollout. Revoking cannot undo a dispatched change.'}</p>
      <div className="opRow wkActions">
        <div><b>1 patch · Up to {samples} status checks · {duration}s</b>
          <code>{pending?Math.max(0,Math.ceil((expires-now)/1000))+'s to decide':
            applied?observations.length+' rollout checks':'Awaiting host confirmation'}</code></div>
        {pending && <div className="opButtons"><Button onClick={()=>session.decide('deny',id)}>Deny repair</Button>
          <Button kind="primary" disabled={now>=expires} onClick={e=>{
            if(e.detail<2) session.decide('apply',id)
          }}>Approve &amp; verify</Button></div>}
      </div>
    </>}
  </section>
}
