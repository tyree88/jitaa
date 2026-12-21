import { Cube } from './investigation'

// Namespace groups come from the same metadata snapshot as the inventory.
export default function Landscape({context,items,namespace,choose,loading,error}) {
  const groups = new Map()
  for (const item of items) {
    if (!groups.has(item.namespace)) groups.set(item.namespace,[])
    groups.get(item.namespace).push(item)
  }
  const pods = items.filter(item=>item.kind==='Pod').length
  const spaces = [...groups].sort((a,b)=>b[1].length-a[1].length)
  const shown = spaces.slice(0,3)
  if (namespace && !shown.some(([name])=>name===namespace) && groups.has(namespace))
    shown[shown.length-1] = [namespace,groups.get(namespace)]
  return <section className="dbMap" aria-label="Cluster map">
    <div className="opRow"><h2>Cluster map</h2><code>{error?'Unavailable':loading?'Discovering…':items.length+' resources'}</code></div>
    <div className="dbNetwork">
      <button type="button" className="dbAnchor" aria-label="Show all namespaces" onClick={()=>choose('')}>
        <svg viewBox="0 0 100 100" aria-hidden="true">
          <circle cx="50" cy="50" r="48" strokeDasharray="1 4"/>
          <path d="M50 9 82 24 90 59 68 87 32 87 10 59 18 24Z" fill="#211f18"/>
          <circle cx="50" cy="50" r="23"/>
          {Array.from({length:7},(_,i)=><path key={i} d="M50 16v25" transform={'rotate('+i*360/7+' 50 50)'}/>)}
          <circle cx="50" cy="50" r="8" fill="currentColor"/>
        </svg>
        <b>{context || (error?'Unavailable':'Connecting…')}</b>
      </button>
      <div className="dbBranches">{shown.map(([name,resources],i)=>{
        const count = resources.filter(t=>t.kind==='Pod').length
        return <button key={name} className="dbBranch" aria-pressed={namespace===name}
          onClick={()=>choose(namespace===name?'':name)}>
          <svg className="dbWire" viewBox="0 0 100 80" preserveAspectRatio="none" aria-hidden="true">
            <path d={'M0 '+(40+((shown.length-1)/2-i)*80)+' C52 '+(40+((shown.length-1)/2-i)*80)+' 45 40 100 40'}/>
          </svg>
          <Cube kind="Namespace"/>
          <span><b>{name}</b><small>{count} {count===1?'pod':'pods'} · {resources.length} total</small></span>
          <span className="dbDots" aria-hidden="true">{resources.slice(0,12).map(t=><i key={t.uid} data-kind={t.kind}/>)}</span>
        </button>
      })}{!shown.length && <small>{loading?'Reading metadata…':'No resources in view'}</small>}</div>
    </div>
    <div className="dbLegend"><span>{groups.size} namespaces</span><span>{items.length-pods} controllers</span><span>{pods} pods</span></div>
  </section>
}
