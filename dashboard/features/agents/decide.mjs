// One decision of the owner about one run. The form carries the fixed read that the owner approves.
export async function send(session,source,decision,{request,form,assignment,terms,standing}={}){
  const {execution,remote}=source.gateway
  const scope=form?{server:remote.server,tool:remote.tool,input:JSON.parse(form.get('args')),
    fields:form.get('fields').split(',').map(s=>s.trim()),trusted:form.get('trusted')==='on'}:undefined
  return session.send('feeds',{action:'decision',decision,id:source.id,execution,request,assignment,scope,standing,...terms})
}

export const refusal=err=>err.status===400||err instanceof SyntaxError?'Check the inputs and allowed fields.':
  err.status===401?'Operator session expired. Sign in again. Existing grants were not revoked.':
  err.status===403?'Principal not authorized for this workspace. Existing grants were not revoked.':
  err.status===503&&err.revoked===false?(err.message||'Principal verifier unavailable. Existing grants were not revoked.'):
  err.status===409?'Refused. It is over or changed, or the engine did not allow it. Nothing else was affected.':
  'Decision unconfirmed. Check the latest gateway state.'
