import {spawn} from 'node:child_process'
import {createInterface} from 'node:readline'
import {fileURLToPath} from 'node:url'
import {advise,ask,check,labels,say,told} from '../app/operations/authority.mjs'
import {agentEnv} from './gateway.mjs'

const script=fileURLToPath(new URL('./questions.py',import.meta.url))
// What a question can be about, for the model, and the facts of the query that can answer it.
const topics={
  use:['what an agent can read or do now, whether it still can, or who can use a connection now. Not how many calls',['now','holds']],
  origin:['who gave, approved or passed on access',['issued']],
  time:['until when access lasts',['until']],
  count:['how many calls an agent can still make, how often, how many are left',['left']],
  calls:['how many calls or results went through',['invoked','released']],
  effect:['what a call did or changed at the provider',['effect']],
  loss:['what happens when an agent or access ends or is disconnected: what stops, who loses access',['ends']],
  stop:['how the person can stop, end, revoke or take back access: how do I, how can I',['now','action']],
  other:['only if no other topic fits: why somebody wants access, what is in a result, what happens outside the gateway',[]],
}

// One question of the owner. The local model chooses a subject, a topic and the numbers of the facts that answer it. It has
// no way to do anything. The query, the words and the check are here, so nothing that the model writes reaches the page,
// and nothing unchecked is shown as an answer. feeds() is the owner's snapshot at that moment.
export async function answer(feeds,question,selection,signal){
  const child=spawn('python3',['-B','-u',script],{env:agentEnv(),stdio:['pipe','pipe','ignore']})
  // An end of its input lets it stop its model server. A signal would leave that running.
  const stop=()=>child.stdin.end()
  child.on('error',()=>{})
  child.stdin.on('error',()=>{})
  signal?.addEventListener('abort',stop,{once:true})
  const lines=createInterface({input:child.stdout})[Symbol.asyncIterator]()
  async function turn(...data){
    child.stdin.write(JSON.stringify(data)+'\n')
    const {value}=await lines.next()
    if(!value) throw Error('No answer from the local model')
    return JSON.parse(value)
  }
  try{
    const subjects=new Map(feeds().sources.map(({id,name,gateway})=>[name,gateway?.execution?{execution:gateway.execution}:{resource:id}]))
    const {subject,topic}=await turn(selection,question,[...subjects.keys()],Object.fromEntries(Object.entries(topics).map(([key,[text]])=>[key,text])))
    const about=subjects.get(subject),before=feeds(),asked=ask(before,{...about,only:topics[topic][1]})
    // A name stands in quotes, which no name can have, so that it does not read as a part of the fact.
    const called=labels(before),ids=new Map()
    const label=(kind,id)=>{
      if(kind!=='grant') return id==='owner'?'the owner':'"'+called(kind,id)+'"'
      if(!ids.has(id)) ids.set(id,'G'+(ids.size+1))
      return ids.get(id)+' ('+called(kind,id).replace(/ \([0-9a-f]+\)$/,'')+')'
    }
    let claims=[],wanted=[]
    const facts=asked.facts.map(f=>say(f,label))
    // The window of the model is small. A cut list would answer from half of the facts.
    if(JSON.stringify(facts).length>12000) return {outcome:'too many facts'}
    if(topic==='stop'){
      const open=new Set(asked.facts.filter(f=>f.fact==='now'&&f.value!=='Not allowed').map(f=>f.assignment))
      const choices=Object.fromEntries(asked.facts.flatMap((f,n)=>f.fact==='action'&&open.has(f.assignment)?[[ids.get(f.assignment),facts[n]]]:[]))
      const chosen=Object.keys(choices).length?(await turn(subject,'stop',choices)).stop:[]
      wanted=[...open].filter(id=>chosen.includes(ids.get(id)))
    }else if(facts.length) claims=[...new Set((await turn(subject,'facts',Object.fromEntries(facts.map((text,n)=>[n+1,text])))).facts)].map(n=>asked.facts[n-1])
    // Without a fact, or with facts that only say what is not known, the evidence does not answer.
    const unanswered=!wanted.length&&claims.every(f=>f?.value==='unknown')
    const now=feeds(),refused=check(now,{...asked,claims,unanswered:unanswered||wanted.length>0})
    const advice=!refused.length&&wanted.length?advise(now,wanted):undefined
    const again=ask(now,asked),names=labels(now)
    return {outcome:refused.length?'not supported':unanswered?'cannot tell':'answer',refused:refused.map(r=>r.reason),
      about:about?subject:'All agents and connections',topic,facts:told(now,refused.length?again.facts:claims,names),limits:again.limits,
      ...(advice&&{advice:advice.problem?advice:{ends:advice.ends,text:told(now,[advice.fact],names)[0],
        also:advice.also.map(r=>r.waiting?names('request',r.waiting):names('grant',r.assignment)+' of '+names('agent',r.execution))}})}
  }finally{
    signal?.removeEventListener('abort',stop)
    stop()
  }
}
