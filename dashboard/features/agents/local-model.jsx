import {useEffect,useState} from 'react'
import {Button} from '../../ui/button'
import {Field} from '../../ui/field'

// The server lists installed weights and resolves the selected digest again at launch.
export function useLocalModel(session,enabled=true,role='planner'){
  const [data,setData]=useState()
  const [choice,choose]=useState('')
  const [revision,retry]=useState(0)
  const ready=enabled && session.run!==undefined
  const send=session.send
  useEffect(()=>{
    if(!ready) return
    let current=true
    setData(undefined)
    send('feeds',{action:'models'}).then(result=>{if(current)setData(result)})
      .catch(()=>{if(current)setData({error:true})})
    return ()=>{current=false}
  },[ready,revision,send])
  const models=data?.models||[]
  const problem=!data?'Checking local models…':data.error?'Model discovery failed. Check the host configuration.':
    !data.runner?'llama-server is unavailable on this host.':
    !models.length?'No local models found. Register a GGUF file on the host.':''
  const selected=choice || data?.[role]
  const id=problem?'':models.find(m=>m.id===selected)?.id || (choice?'':models[0].id)
  const picker=<div className="modelPicker">
    {problem?<p role="status">{problem} {data&&<Button type="button" onClick={()=>retry(n=>n+1)}>Retry</Button>}</p>:
      <Field label="Local model" as="select" name="modelId" value={id} required onChange={e=>choose(e.target.value)}>
        {!id&&<option value="">Select an available model</option>}
        {models.map(m=><option key={m.id} value={m.id}>{m.name}</option>)}
      </Field>}
  </div>
  return {id,picker}
}
