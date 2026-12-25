import {assignments,ending,evidence,reach} from './network.mjs'

// Who can do what now, read from the same snapshot and events as the page. Each fact names the records that prove it. A
// fact holds IDs and never the name of an agent or a connection, because such a name is text that somebody chose.
const kinds={Engine:'engine-',Gateway:'gateway-'}
// Every row has its own number. What an exporter or a listing says is a report, whatever it names.
const number=row=>(kinds[row.kind]??'report-')+row.seq
// What the gateway holds for one execution now: its open grants with their limits and deadlines.
const held=execution=>'state-'+execution
const issuing=row=>['approve','allow'].includes(row.operation)

// The newest record of the engine that can change who may do what. A record of a use gives nothing and ends nothing.
const version=({decisions})=>{
  const row=decisions.find(r=>!r.call) // Newest first
  return row?number(row):'none'
}

function facts(feeds){
  const {sources,events,decisions}=feeds,current=feeds.state==='Connected'
  const agents=sources.filter(s=>s.gateway?.execution)
  const issue=assignment=>decisions.findLast(r=>r.assignment===assignment&&issuing(r)&&r.decision==='allow')
  const fact=(subject,name,value,records)=>({...subject,fact:name,value,records:value==='unknown'?[]:[...new Set(records)]})
  // What an end takes with it. Without the engine's record of each item nobody can prove that the list is right.
  const ends=(subject,items)=>{
    const proof=items.filter(r=>!r.waiting).map(r=>issue(r.assignment))
    return fact(subject,'ends',current&&proof.every(Boolean)?items.map(r=>({execution:r.execution,...(r.waiting?{waiting:r.request}:{assignment:r.assignment})})):'unknown',
      [held(subject.execution),...items.map(r=>held(r.execution)),...proof.filter(Boolean).map(number)])
  }
  const known=assignments(feeds).map(a=>{
    const {assignment,execution}=a,agent=agents.find(s=>s.gateway.execution===execution)
    const {grants,allowances}=agent.gateway,grant=[...grants,...allowances].find(g=>g.assignment===assignment)
    const delegation=a.delegation||!!grant?.recipients // Without its record only the gateway knows that it is an allowance.
    const from=issue(assignment),last=decisions.find(r=>r.seq===a.confirmed.seq)
    const spent=decisions.filter(r=>r.assignment===assignment&&r.operation==='invoke'&&r.decision==='allow')
    // Old records go first, so with the approval every use after it is there too.
    const left=!grant||delegation?undefined:from?grant.reads-spent.length:'unknown'
    // The end that the engine recorded is final. Otherwise it must have a record of the grant, beside what the page shows.
    const over=last&&!issuing(last)&&last
    const now=over?'Not allowed':!from?'unknown':a.live==='Allowed'&&left===0?'No calls left':a.live
    return {...a,delegation,grant,from,over,spent,left,now,agent}
  })
  // For an execution all that it holds, and for a connection all that anyone holds on it through the gateway.
  const holds=(subject,rows,records)=>fact(subject,'holds',!current||rows.some(a=>a.now==='unknown')?'unknown':
    rows.filter(a=>a.now==='Allowed').map(a=>({execution:a.execution,assignment:a.assignment})),
    [...records,...rows.filter(a=>a.now==='Allowed').map(a=>number(a.from))])
  return [
    ...known.flatMap(({assignment,execution,delegation,grant,from,over,spent,left,now,agent})=>{
      const subject={execution,assignment},add=(...rest)=>fact(subject,...rest)
      const rows=events.filter(r=>r.kind==='Gateway'&&r.execution===execution&&r.assignment===assignment),event=rows.find(r=>r.tool)
      const {tool,target,uid,source=event?.connection}=grant??event??{}
      // The engine admits a call. Only the gateway can say that it sent the call and that it offered the result.
      // Without its row from the start, older ones can be gone too.
      const sent=operation=>{
        const all=rows.filter(r=>r.operation===operation)
        return [rows.some(r=>['Approved','Delegated grant'].includes(r.operation))?all.length:'unknown',all.map(number)]
      }
      return [
        add('issued',from?{as:from.operation==='allow'?'allowance of the owner':from.upstream?'delegation':'approval of the owner',
          requester:from.requester,allowance:from.upstream,task:from.task}:'unknown',from&&[number(from)]),
        add('action',tool&&(grant||from)?{use:delegation?'ask for grants':'read',tool,source,target,uid,recipients:grant?.recipients}:'unknown',
          [grant?held(execution):event&&number(event)]),
        add('now',now,over?[number(over)]:from&&[number(from),held(execution),...(now==='No calls left'?spent.map(number):[])]),
        ...(grant?[add('until',current?new Date(grant.deadline).toISOString():'unknown',[held(execution)]),
          ends(subject,delegation?ending(feeds,agent).filter(r=>r.assignment===assignment||r.upstream===assignment):[{...grant,execution}])]:[]),
        ...(left===undefined?[]:[add('left',left,[held(execution),...spent.map(number)])]),
        ...(delegation?[]:[add('invoked',...sent('Invoked')),add('effect','unknown'),add('released',...sent('Released'))]),
      ]
    }),
    ...agents.flatMap(s=>{
      const subject={execution:s.gateway.execution}
      return [holds(subject,known.filter(a=>a.agent===s),[held(subject.execution)]),ends(subject,ending(feeds,s))]
    }),
    // Without the gateway in between, nobody here knows who has access.
    ...sources.filter(s=>s.type!=='gateway').map(s=>reach[s.type].label==='Mediated reads'?
      holds({resource:s.id},known.filter(a=>a.grant?.source===s.id),agents.map(a=>held(a.gateway.execution))):
      fact({resource:s.id},'holds','unknown')),
  ]
}

// The facts about one execution or one connection, or about all of them. What is not known is a fact that says so.
export function ask(feeds,{execution,resource}={}){
  const all=facts(feeds),on=new Set(all.filter(f=>f.fact==='action'&&f.value.source===resource).map(f=>f.assignment))
  const source=feeds.sources.find(s=>resource?s.id===resource:execution&&s.gateway?.execution===execution)
  return {state:version(feeds),execution,resource,
    facts:all.filter(f=>execution?f.execution===execution:!resource||f.resource===resource||on.has(f.assignment)),
    reports:resource?feeds.events.filter(r=>r.source===resource&&!kinds[r.kind]).map(number):[],
    names:Object.fromEntries(feeds.sources.map(s=>[s.gateway?.execution??s.id,s.name])),
    limits:[...(feeds.state==='Connected'?[]:['The present state is not known.']),...((execution||resource)&&!source?['Nothing here has this ID.']:[]),
      ...(source?[reach[source.type].observe,reach[source.type].control,...evidence(source)]:[]),
      ...(source?.dropped||source?.decisions?.dropped?['Older records are gone.']:[])]}
}

// Every claim of an answer that the records do not carry, with the reason. An answer stands only when this is empty.
export function check(feeds,{state,claims}){
  if(!claims?.length) return [{reason:'The answer claims nothing'}]
  // Also when each claim is still true: a later grant can make the answer incomplete.
  if(state!==version(feeds)) return claims.map(claim=>({claim,reason:'The engine has a newer state'}))
  const all=facts(feeds),same=(a,b)=>JSON.stringify(a)===JSON.stringify(b)
  const there=new Set([...[...feeds.events,...feeds.decisions].map(number),...feeds.sources.map(s=>held(s.gateway?.execution))])
  return claims.flatMap(claim=>{
    const fact=all.find(f=>['execution','assignment','resource','fact'].every(k=>f[k]===claim?.[k])&&same(f.value,claim.value))
    if(!fact) return [{claim,reason:'No record supports this'}]
    const cited=[].concat(claim.records??[])
    if(same(cited.toSorted(),fact.records.toSorted())) return []
    const wrong=cited.find(record=>!fact.records.includes(record))
    return [{claim,reason:!wrong?'A record is missing':wrong+(there.has(wrong)?' does not prove this':' does not exist')}]
  })
}
