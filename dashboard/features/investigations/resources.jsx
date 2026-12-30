import {useState} from 'react'
import {checks} from './investigation.mjs'
import {Cube} from '../../ui/cube'

function Node({node,roles,selected,select}) {
  const {item,findings,scopes,children,parent} = node
  const focused = selected===item.uid
  return <li>
    <button className="ivNode" aria-pressed={focused} aria-label={'Show activity for '+item.namespace+'/'+item.name}
      onClick={()=>select(focused ? '' : item.uid)}>
      <Cube kind={item.kind}/>
      <span className="ivIdentity"><b>{item.name}</b><code>{item.namespace} / {item.kind}</code>
        {parent && <small>From {parent.item.name}</small>}</span>
      <span className="ivEvidence">
        {!scopes.length && <small>{node.involved?'Matched':'Metadata only'}</small>}
        {scopes.map(scope=>{
          const finding = findings.get(scope.id+'-'+scope.check)
          return <span key={scope.event.seq} data-agent={scope.id}>
            <b>{roles[scope.id]}{roles[scope.id]!==checks[scope.check] && ' · '+checks[scope.check]}</b>
            <span>{finding?.trace.answer || scope.state}</span>
          </span>
        })}
      </span>
    </button>
    {focused && <div className="ivInspect">
      <code>UID {item.uid}</code>
      {scopes.map(({event,id,state})=><div key={event.seq} data-agent={id}>
        <b>{roles[id]} · {state}</b><span>{event.trace.fields.join(' · ')}</span>
      </div>)}
    </div>}
    {!!children.length && <ul>{children.map(child=><Node key={child.item.uid} node={child} roles={roles}
      selected={selected} select={select}/>)}</ul>}
  </li>
}

export function Trail({model,roles,selected,select}) {
  const [all,showAll] = useState(false)
  const {resources,discovered,involved,roots} = model
  const visible = roots.filter(node=>all || node.involved || !involved || selected===node.item.uid)
  return <section className="ivBox ivTrail" aria-label="Resource trail">
    <div className="opRow">
      <h2>Resource trail</h2>
      {involved>0 && resources.size>involved && <button className="ivToggle" aria-pressed={all} onClick={()=>{
        if (all && !resources.get(selected)?.involved) select('')
        showAll(!all)
      }}>{all?'Show related':'Show all '+resources.size}</button>}
    </div>
    <p>{!discovered ? (model.activity.at(-1).event.phase==='finished' ? 'No discovery results.' : 'Waiting for workload identities…') :
      discovered+' discovered · '+involved+' related. Select a resource to trace its activity.'}</p>
    <ul>{visible.map(node=><Node key={node.item.uid} node={node} roles={roles}
      selected={selected} select={select}/>)}</ul>
  </section>
}
