import {Check,Field} from '../../ui/field'

export const given=inputs=>inputs?.length?' · Inputs '+inputs.join(', '):''

export function ReadScope({remote}){
  return <>
    {remote?.inputs?.length>0&&<code>Advertised inputs · {remote.inputs.join(', ')}</code>}
    {remote?.outputs?.length>0&&<code>Advertised outputs · {remote.outputs.join(', ')}</code>}
        <Field label="Fixed tool arguments · JSON object" name="args" required defaultValue="{}" maxLength={1024}/>
        <Field label="Allowed output fields · comma separated" name="fields" required maxLength={512}/>
        <p>Use public, flat scalar arguments only. Only approve values safe to share with this server. Only the listed scalar fields from structuredContent can reach the agent.</p>
        <Check className="gwTrust" name="trusted" required>I verified that this server and tool are trusted and read-only. A tool hint alone cannot guarantee that.</Check>
  </>
}
