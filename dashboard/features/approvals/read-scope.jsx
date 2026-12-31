import {useState} from 'react'
import {Button} from '../../ui/button'
import {Check,Field} from '../../ui/field'

export const given=inputs=>inputs?.length?' · Inputs '+inputs.join(', '):''

// The fields that the tool offers are buttons. The text field stays for a tool that offers none and for the full form.
export function ReadScope({remote,brief,children}){
  const [fields,set]=useState('')
  const listed=fields.split(',').map(s=>s.trim()).filter(Boolean)
  const args=<Field label="Fixed tool arguments · JSON object" name="args" required defaultValue="{}" maxLength={1024}/>
  const care=<p>Use public, flat scalar arguments only. Only approve values safe to share with this server. Only the listed scalar fields from structuredContent can reach the agent.</p>
  const inputs=remote?.inputs?.length>0&&<code>Advertised inputs · {remote.inputs.join(', ')}</code>
  const offered=remote?.outputs?.length>0
  return <>
    {!brief&&inputs}
    {offered&&<>{brief?<b>It will see</b>:<code>Advertised outputs · {remote.outputs.join(', ')}</code>}
      <div className="gwFields" role="group" aria-label="Fields of the tool">{remote.outputs.map(f=><Button key={f} type="button" aria-pressed={listed.includes(f)}
        onClick={()=>set((listed.includes(f)?listed.filter(x=>x!==f):[...listed,f]).join(', '))}>{f}</Button>)}</div></>}
    {!brief&&args}
    {brief&&offered?<input type="hidden" name="fields" value={fields}/>:
      <Field label="Allowed output fields · comma separated" name="fields" required maxLength={512} value={fields} onChange={e=>set(e.target.value)}/>}
    {brief&&<details open={!!inputs}><summary>Arguments and identifiers</summary>{inputs}{args}{care}{children}</details>}
    {!brief&&care}
    <Check className="gwTrust" name="trusted" required>I verified that this server and tool are trusted and read-only. A tool hint alone cannot guarantee that.</Check>
  </>
}
