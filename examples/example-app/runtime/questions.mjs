import {spawn} from 'node:child_process'
import {createInterface} from 'node:readline'
import {fileURLToPath} from 'node:url'
import {advise,ask,check,labels,say,told} from '../app/operations/authority.mjs'
import {agentEnv} from './gateway.mjs'

const script=fileURLToPath(new URL('./questions.py',import.meta.url))
const letters={agent:'A',connection:'C',grant:'G',request:'R'}

// One question of the owner. The local model chooses a subject and the numbers of the facts that answer it. It gets short
// names for the IDs and no way to do anything. The query, the words and the check are here, so nothing that the model
// writes reaches the page, and nothing unchecked is shown as an answer. feeds() is the owner's snapshot at that moment.
export async function supervise(feeds,question,selection,signal){
  const child=spawn('python3',['-B','-u',script],{env:agentEnv(),stdio:['pipe','pipe','ignore']})
  // An end of its input lets it stop its model server. A signal would leave that running.
  const stop=()=>child.stdin.end()
  child.on('error',()=>{})
  child.stdin.on('error',()=>{})
  signal?.addEventListener('abort',stop,{once:true})
  const lines=createInterface({input:child.stdout})[Symbol.asyncIterator]()
  async function turn(data){
    child.stdin.write(JSON.stringify(data)+'\n')
    const {value}=await lines.next()
    if(!value) throw Error('No answer from the local model')
    return JSON.parse(value)
  }
  try{
    const refs=new Map()
    const ref=(kind,id)=>{
      if(kind==='agent'&&id==='owner') return 'The owner'
      if(!refs.has(id)) refs.set(id,letters[kind]+([...refs.values()].filter(r=>r[0]===letters[kind]).length+1))
      return refs.get(id)
    }
    const subjects=new Map(feeds().sources.map(({id,name,gateway})=>gateway?.execution?
      [ref('agent',gateway.execution),{name,execution:gateway.execution}]:[ref('connection',id),{name,resource:id}]))
    const names=Object.fromEntries([...subjects].map(([key,{name}])=>[key,name]))
    const {name,...subject}=subjects.get((await turn([selection,question,names])).subject)??{}
    const asked=ask(feeds(),subject)
    const open=asked.facts.filter(f=>f.fact==='now'&&f.value!=='Not allowed').map(f=>f.assignment)
    const facts=asked.facts.map(f=>say(f,ref))
    // The window of the model is small. A cut list would answer from half of the facts.
    if(JSON.stringify(facts).length>12000) return {outcome:'too many facts'}
    const chosen=await turn([facts,open.map(id=>ref('grant',id))])
    const claims=[...new Set(chosen.facts)].map(n=>asked.facts[n-1])
    const wanted=open.filter(id=>chosen.stop.includes(ref('grant',id)))
    // Facts that only say what is not known answer nothing, whatever the model calls them.
    const unanswered=chosen.answer==='cannot tell'||claims.length>0&&claims.every(f=>f?.value==='unknown')
    const now=feeds(),refused=check(now,{...asked,claims,unanswered:unanswered||wanted.length>0})
    const advice=!refused.length&&wanted.length?advise(now,wanted):undefined
    const again=ask(now,subject),label=labels(now),shown=refused.length?again.facts:claims
    return {outcome:refused.length?'not supported':unanswered?'cannot tell':'answer',refused:refused.map(r=>r.reason),
      about:name??'All agents and connections',facts:told(now,shown,label),limits:again.limits,
      ...(advice&&{advice:advice.problem?advice:{ends:advice.ends,text:told(now,[advice.fact],label)[0],
        also:advice.also.map(r=>r.waiting?label('request',r.waiting):label('grant',r.assignment)+' of '+label('agent',r.execution))}})}
  }finally{
    signal?.removeEventListener('abort',stop)
    stop()
  }
}
