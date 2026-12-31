import {assignments,called,cut,routedIds} from '../live-graph/network.mjs'
import {useNow} from '../../ui/countdown'

export function Assignments({feeds,selection,open}){
  useNow() // An assignment can reach its deadline without an event.
  const routes=selection.source&&routedIds(feeds.events,feeds.sources,selection.source)
  const all=assignments(feeds),chosen=all.filter(a=>!routes||a.source===selection.source||routes.has(a.assignment))
  // With what is above and below them, also when another agent holds it.
  const known=all.filter(a=>chosen.some(b=>b===a||b.upstream===a.assignment||a.upstream===b.assignment))
  const tasks=new Map(known.map(a=>[a.task,[]]))
  // Each grant below its allowance. One whose allowance has no record here stands alone and says so.
  const under=a=>known.some(b=>b.assignment===a.upstream)
  for(const a of known) if(!under(a)) tasks.get(a.task).push(a,...known.filter(b=>b.upstream===a.assignment))
  return known.length>0&&<details className="gwResult" open={open}>
    <summary>Assignments · {known.length} · Last confirmed by the engine and live state</summary>
    {[...tasks].map(([task,rows])=><section key={task} aria-label={task===null?'No tasks':'Task '+task}>
      <b>{task===null?'This engine has no tasks and no delegation':task==='unknown'?'Task not known':'Task '+task}</b>
      {rows.map(a=><div className="gwAssigned" data-below={under(a)} key={a.assignment}><code>{a.assignment}</code> {feeds.sources.find(s=>s.id===a.source)?.name}{a.tool&&' · '+a.tool}
      {a.delegation&&' · Allowance to delegate'}
      {a.upstream==='unknown'?' · What is above it is not known':a.upstream&&' · Under allowance '+a.upstream+(under(a)?'':', whose records are not known')+' · Asked for by '+called(feeds,a.requester)}
      {' · Last confirmed '}{a.confirmed==='unknown'?'unknown':a.confirmed.phase+' at '+new Date(a.confirmed.at).toISOString()}
      {' · Live state '}{cut(feeds)??a.live}</div>)}
    </section>)}
  </details>
}
