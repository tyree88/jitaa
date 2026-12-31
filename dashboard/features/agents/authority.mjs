import {assignments,called,ending,evidence,issuing,reach} from '../live-graph/network.mjs'

// Who can do what now, read from the same snapshot and events as the page. Each fact names the records that prove it. A
// fact holds IDs and never the name of an agent or a connection, because such a name is text that somebody chose.
const kinds={Engine:'engine-',Gateway:'gateway-'}
// Every row has its own number. What an exporter or a listing says is a report, whatever it names.
const number=row=>(kinds[row.kind]??'report-')+row.seq
// What the gateway holds for one execution now: its open grants with their limits and deadlines.
const held=execution=>'state-'+execution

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
    const over=last&&!issuing(last)&&last
    return {...a,delegation,grant,from,over,spent,left,now:a.live,agent}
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
          ends(subject,ending(feeds,agent).filter(r=>r.assignment===assignment||r.upstream===assignment))]:[]),
        ...(left===undefined?[]:[add('left',left,[held(execution),...spent.map(number)])]),
        ...(delegation?[]:[add('invoked',...sent('Invoked')),add('effect','unknown'),add('released',...sent('Released'))]),
      ]
    }),
    ...agents.flatMap(s=>{
      const subject={execution:s.gateway.execution}
      return [holds(subject,known.filter(a=>a.agent===s),[held(subject.execution)]),ends(subject,ending(feeds,s))]
    }),
    // Without the gateway in between, nobody here knows who has access.
    ...sources.filter(s=>!['gateway','app'].includes(s.type)).map(s=>reach[s.type].label==='Mediated reads'?
      holds({resource:s.id},known.filter(a=>a.grant?.source===s.id),agents.map(a=>held(a.gateway.execution))):
      fact({resource:s.id},'holds','unknown')),
  ]
}

// The facts about one execution or one connection, or about all of them, and only those of one kind if a question needs no
// more. What is not known is a fact that says so.
export function ask(feeds,{execution,resource,only}={}){
  const all=facts(feeds),on=new Set(all.filter(f=>f.fact==='action'&&f.value.source===resource).map(f=>f.assignment))
  const source=feeds.sources.find(s=>resource?s.id===resource:execution&&s.gateway?.execution===execution)
  return {state:version(feeds),execution,resource,only,
    facts:all.filter(f=>(!only||only.includes(f.fact))&&(execution?f.execution===execution:!resource||f.resource===resource||on.has(f.assignment))),
    reports:resource?feeds.events.filter(r=>r.source===resource&&!kinds[r.kind]).map(number):[],
    names:Object.fromEntries(feeds.sources.map(s=>[s.gateway?.execution??s.id,s.name])),
    limits:[...(feeds.state==='Connected'?[]:['The present state is not known.']),...((execution||resource)&&!source?['Nothing here has this ID.']:[]),
      ...(source?[reach[source.type].observe,reach[source.type].control,...evidence(source)]:[]),
      ...(source?.dropped||source?.decisions?.dropped?['Older records are gone.']:[])]}
}

// What the records do not carry of an answer, with the reason. The answer is what ask() gave and the facts that it claims.
// It stands only when this list is empty.
export function check(feeds,{state,facts:given,claims,unanswered,...asked}){
  if(!claims?.length&&!unanswered) return [{reason:'The answer claims nothing'}]
  // The engine has written more since. The same question must still get the same facts, also those that the answer leaves
  // out: a later grant can make an answer incomplete of which each claim is true.
  const values=list=>JSON.stringify(list.map(({records,...fact})=>fact))
  if(state!==version(feeds)&&values(given)!==values(ask(feeds,asked).facts)) return [{reason:'The engine state changed'}]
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

// The narrowest end that covers these assignments, and what else it takes along. This ends nothing: the person does that
// with the controls of the page.
export function advise(feeds,wanted){
  const all=facts(feeds).filter(f=>f.fact==='ends')
  if(all.some(f=>f.value==='unknown')) return {problem:'What an end takes along is not known.'}
  // An end of an execution also ends the execution itself.
  const size=f=>f.value.length+(f.assignment?0:1)
  const [best,next]=all.filter(f=>wanted.every(id=>f.value.some(r=>r.assignment===id))).sort((a,b)=>size(a)-size(b))
  if(!best) return {problem:'No single end stops all of this, or it is over already.'}
  if(next&&size(next)===size(best)) return {problem:'More than one end is as narrow as the others.'}
  const {execution,assignment}=best
  return {ends:{execution,...(assignment&&{assignment})},also:best.value.filter(r=>!wanted.includes(r.assignment)),fact:best}
}

// The words for a fact. label(kind,id) names what an ID stands for, so a caller can use other names than the page.
const words={
  issued:({value},who,it,label)=>value==='unknown'?`Who gave ${who} ${it} is not known`:
    value.as==='delegation'?`${label('agent',value.requester)} passed ${it} on to ${who}, under ${label('grant',value.allowance)}`:
    value.as==='allowance of the owner'?`The owner gave ${who} ${it}`:`The owner approved ${it} for ${who}`,
  action:({value:v},who,it,label)=>v==='unknown'?`What ${it} of ${who} is for is not known`:
    `${it} of ${who} is for ${v.use==='read'?'reading':'passing on'} ${v.tool} on ${label('connection',v.source)}`+
      (v.uid?' · '+v.target:'')+(v.recipients?' to '+v.recipients.map(id=>label('agent',id)).join(', '):''),
  now:({value},who,it)=>({Allowed:`${who} can use ${it} now`,'Not allowed':`${who} can no longer use ${it}. It is over`,
    'No calls left':`${who} has used all calls of ${it} and cannot use it any more`,'End not confirmed':`The end of ${it} of ${who} is not confirmed`,
    unknown:`Whether ${who} can use ${it} now is not known`})[value],
  until:({value},who,it)=>value==='unknown'?`Until when ${who} can use ${it} is not known`:`The time of ${it} of ${who} runs out at ${value}`,
  left:({value},who,it)=>value==='unknown'?`How many calls ${who} has left on ${it} is not known`:`${who} has ${value} calls left on ${it}`,
  invoked:({value},who,it)=>value==='unknown'?`How many calls of ${who} on ${it} went to the provider is not known`:`The gateway sent ${value} calls of ${who} on ${it} to the provider`,
  effect:(_,who,it)=>`What the calls of ${who} on ${it} did or changed at the provider is not known`,
  released:({value},who,it)=>value==='unknown'?`How many results of ${it} the gateway released to ${who} is not known`:`The gateway released ${value} results of ${it} to ${who}`,
  holds:({value,resource},who,_,label)=>{
    const on=resource&&label('connection',resource)
    if(value==='unknown') return on?`Who can use ${on} now, and what it can access itself, is not known`:`What ${who} can use now is not known`
    if(!value.length) return on?`Nobody can use ${on} through the gateway now`:`${who} can use nothing through the gateway now`
    return (on?`These can use ${on} through the gateway now: `:`${who} can use this through the gateway now: `)+listed(value,label)
  },
  ends:({value,assignment},who,it,label)=>`Ending ${assignment?it+' of '+who:who+', or disconnecting it,'} `+(value==='unknown'?'stops something that is not known':
    value.length?'stops '+listed(value,label):'stops no access'),
}
const listed=(rows,label)=>rows.map(r=>(r.waiting?label('request',r.waiting):label('grant',r.assignment))+' of '+label('agent',r.execution)).join(', ')
const cited=(record,label)=>record.startsWith('state-')?'What the gateway holds now for '+label('agent',record.slice(6)):
  record.replace(/^engine-/,'Engine record ').replace(/^gateway-/,'Gateway event ')

export const say=(fact,label)=>words[fact.fact](fact,fact.execution&&label('agent',fact.execution),fact.assignment&&label('grant',fact.assignment),label)

// The names that a person knows. They are text that somebody chose, so they stand beside an ID and never in place of one.
export function labels(feeds){
  const reads=new Map(facts(feeds).filter(f=>f.fact==='action'&&f.value!=='unknown').map(({assignment,value:v})=>[assignment,
    (v.use==='read'?'':'the delegation of ')+v.tool+' on '+(feeds.sources.find(s=>s.id===v.source)?.name??'a connection that is gone')]))
  return (kind,id)=>kind==='agent'?id==='owner'?'the owner':called(feeds,id):kind==='connection'?feeds.sources.find(s=>s.id===id)?.name??'Connection '+id:
    kind==='request'?'the waiting request '+id.slice(0,8):(reads.get(id)??'a grant')+' ('+id.slice(0,8)+')'
}
export const told=(feeds,facts,label=labels(feeds))=>facts.map(f=>({...f,text:say(f,label),cited:f.records.map(record=>cited(record,label))}))
