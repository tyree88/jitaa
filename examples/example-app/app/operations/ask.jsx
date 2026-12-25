import {useState} from 'react'
import {useLocalModel} from './model'
import {useNow} from './gateway'
import {stamp} from './network.mjs'
import {ask,told} from './authority.mjs'

const Facts=({facts})=><ul className="gwFacts">{facts.map((f,i)=><li key={i}>{f.text}. <small>{f.cited.join(' · ')||'No record'}</small></li>)}</ul>

const verdict={answer:()=>'The records say',
  'cannot tell':()=>'The evidence does not answer this',
  'not supported':a=>'Not supported by the evidence. '+[...new Set(a.refused)].join('. ')+'. These are the facts',
  'too many facts':()=>'These are too many facts for the local model. Name one agent or connection'}
const failed={409:'Another question is being answered. Ask again when it is done.',422:'Local model required. The selected one is not available any more.'}

function Answer({answer:a}){
  return <section aria-label="Answer">
    <p><b>{verdict[a.outcome](a)}.</b> {a.about&&'About '+a.about+'. '}Checked at {stamp(a.at)}</p>
    {a.facts&&<Facts facts={a.facts}/>}
    {a.advice&&<p>{a.advice.problem?'No advice on what to end. '+a.advice.problem:
      <><b>Narrowest end.</b> {a.advice.text.text}. {a.advice.also.length?'This also ends '+a.advice.also.join(', ')+'. ':'Nothing else ends with it. '}
        Nothing has ended. Use the controls above. <small>{a.advice.text.cited.join(' · ')}</small></>}</p>}
    {a.limits?.map(limit=><p key={limit}><small>{limit}</small></p>)}
  </section>
}

// The facts of one agent or connection need no model. It only chooses which facts answer a question in plain words.
function Asking({session,feeds}){
  useNow() // A deadline passes without an event.
  const model=useLocalModel(session)
  const [answer,show]=useState()
  const [busy,wait]=useState(false)
  const [about,choose]=useState('')
  const source=feeds.sources.find(s=>s.id===about),connected=feeds.state==='Connected'
  async function submit(e){
    e.preventDefault()
    if(busy||!model.id||!connected) return
    const question=new FormData(e.currentTarget).get('question')
    show()
    wait(true)
    try{show({...await session.send('feeds',{action:'ask',question,modelId:model.id}),at:Date.now()})}
    catch(err){show({error:failed[err.status]??'The local model gave no answer. Check the model file and llama-server.'})}
    finally{wait(false)}
  }
  return <>
    <form className="gwAsk" onSubmit={submit}>
      <label>Question<input name="question" required maxLength={500} placeholder="Which agents can use this connection now?"/></label>
      {model.required&&<p><b>Local model required.</b> The facts below need none.</p>}
      {model.picker}
      <button className="opPrimary" aria-disabled={busy||!model.id||!connected}>{busy?'Reading the records…':'Ask'}</button>
    </form>
    <div role="status">{answer&&(answer.error?<p>{answer.error}</p>:<Answer answer={answer}/>)}</div>
    <label>Facts about<select value={source?about:''} onChange={e=>choose(e.target.value)}>
      <option value="">Choose an agent or connection</option>
      {feeds.sources.map(s=><option key={s.id} value={s.id}>{s.name}</option>)}</select></label>
    {source&&<Facts facts={told(feeds,ask(feeds,source.gateway?.execution?{execution:source.gateway.execution}:{resource:source.id}).facts)}/>}
  </>
}

export function Ask(props){
  const [open,set]=useState(false)
  return <details className="gwResult" onToggle={e=>set(e.currentTarget.open)}>
    <summary>Ask who can do what now</summary>
    {open&&<Asking {...props}/>}
  </details>
}
