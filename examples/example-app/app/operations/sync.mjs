// The browser keeps the last catalog plus a small change log, never status or grants.
export function recordSync(previous, result, run, at) {
  const {catalog,history}=previous
  if (!result) return {...previous,error:true,history:[{at,failed:true},...history].slice(0,12)}
  const before=new Set(catalog?.items.map(t=>t.uid))
  const after=new Set(result.items.map(t=>t.uid))
  const row={
    at:result.observedAt,id:result.a2a.id,total:result.items.length,
    actor:result.a2a.name,reply:result.a2a.reply,operation:result.mcp?.tool,context:result.context,
    duration:result.a2a.returned-result.a2a.started,baseline:!catalog,
    added:catalog?result.items.filter(t=>!before.has(t.uid)):[],
    removed:catalog?catalog.items.filter(t=>!after.has(t.uid)):[],
  }
  return {catalog:result,run,error:false,history:[row,...history].slice(0,12)}
}
