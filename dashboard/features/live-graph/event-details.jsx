import {Button} from '../../ui/button'

export function Inspect({row,source,follow,filterTrace,rows,pick}){
  if(!row) return <p>Select a path to inspect its latest event.</p>
  const {at,received,source:_,id,seq,kind,trace,parent,spanId,...fields}=row
  const parentRow=parent && rows.find(r=>r.trace===trace&&r.spanId===parent)
  return <>
    <div className="opRow"><h2>Event details</h2><code>{kind}</code></div>
    <p>{source}</p>
    <dl>
      <div><dt>Observed</dt><dd>{new Date(at).toISOString()}</dd></div>
      {kind==='Trace' && <div><dt>Received</dt><dd>{new Date(received).toISOString()}</dd></div>}
      {Object.entries({...fields,trace,spanId,parent}).filter(([,value])=>value!=null).map(([key,value])=>
        <div key={key}><dt>{key}</dt><dd>{key==='duration'?Number(value.toFixed(3))+' ms':String(value)}</dd></div>)}
    </dl>
    {kind==='Engine' && <p>Written by the authorization engine. The time is when the gateway received it.</p>}
    {kind==='Gateway' && row.operation==='Released' && <p>The gateway released this result. It does not see whether the agent received it.</p>}
    {row.call && <div className="opButtons"><Button onClick={()=>follow(row)}>Follow call</Button></div>}
    {trace && <>
      <div className="opButtons">
        <Button onClick={()=>filterTrace(trace)}>Follow trace</Button>
        {parentRow && <Button onClick={()=>pick(parentRow.id)}>Parent span ↗</Button>}
      </div>
      <p>Reported by the exporter. Trace IDs link spans across sources and do not establish identity. The report proves no permission, gateway decision or delivery.</p>
    </>}
    {kind==='Kubernetes' && <p>Object metadata. The watch does not identify the caller.</p>}
    {kind==='Inventory' && <p>Directory metadata. No permission or invocation is implied.</p>}
    {kind==='Discovery' && <p>Directory read. Listed capabilities do not establish use or permission.</p>}
  </>
}
