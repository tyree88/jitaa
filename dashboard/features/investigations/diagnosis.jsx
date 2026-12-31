import {useLocalModel} from '../agents/local-model'
import {Button} from '../../ui/button'

export function Question({session, ready, question, setQuestion, pin, unpin}) {
  const model=useLocalModel(session)
  return <form className="rsComposer wkQuestion" onSubmit={e=>{
    e.preventDefault()
    if (ready && model.id && question.trim()) session.act('workloads',{question,modelId:model.id,...(pin && {uid:pin.uid})})
  }}>
    <label htmlFor="issue">Investigate a cluster issue</label>
    {pin && <button type="button" className="ivFocus" aria-label="Remove target" title={pin.uid}
      onClick={unpin}>{pin.namespace} / {pin.kind} / {pin.name} ×</button>}
    <textarea id="issue" placeholder="Describe the issue or select a workload below" value={question} maxLength={500} rows="1" onChange={e=>setQuestion(e.target.value)}
      onKeyDown={e=>{if(e.key==='Enter' && !e.shiftKey && !e.nativeEvent.isComposing){
        e.preventDefault()
        e.currentTarget.form.requestSubmit()
      }}}/>
    <div className="opRow">
      {model.picker}
      <div className="opButtons"><Button kind="primary" disabled={!ready || !model.id || !question.trim()}>Investigate →</Button></div>
    </div>
    <p>{pin?'Restricted to this UID and its related pods.':'Your question determines the scope.'} Each read request and repair needs approval.</p>
  </form>
}

const hints = {
  'Readiness probe failed':'The pod failed its readiness check. Check the probe target and whether the app is ready to serve.',
  'Startup probe failed':'Check startup time against the startup probe budget.',
  'Liveness probe failed':'Check the liveness probe target and timeout.',
  OOMKilled:'Check container memory use against its limit.',
  Unschedulable:'Check node capacity and pod scheduling constraints.',
  FailedScheduling:'Check node capacity and pod scheduling constraints.',
  CrashLoopBackOff:'Kubernetes is delaying restarts after repeated exits. Check application startup.',
  ErrImageNeverPull:'The image is absent locally and image pulls are disabled.',
  ImagePullBackOff:'Kubernetes is backing off image pulls. Check the image name and tag.',
  ErrImagePull:'Kubernetes could not pull the image. Check the image name and tag.',
  FailedMount:'Check that the volumes required by the pod are available.',
}

export function Findings({events,active,repair}) {
  const finished = events.findLast(e=>e.kind==='completed')
  const interrupted = events.findLast(e=>['failure','revoked','expired','declined','exitFailed'].includes(e.kind))
  const catalog = events.find(e=>e.kind==='catalog' && e.alias==='b')
  const reads = events.filter(e=>e.kind==='released')
  const signals = reads.flatMap(({trace:{data,target}})=>
    ['warnings','reasons','previous'].flatMap(source=>
      (data[source] || []).map(signal=>({signal,source,target,parent:catalog?.trace.sources[target.uid]}))))
  if (active) return null
  const noScope = !events.some(e=>e.kind==='requested')
  const title = repair ? 'Original diagnosis' : interrupted ? 'Investigation interrupted' : noScope ? 'No access requested' :
    signals.length ? 'Failure signals found' : 'Investigation complete'
  return <section className="wkFindings" aria-live="polite">
    <div className="opRow"><h2>{title}</h2><code>{reads.length} {reads.length===1?'result':'results'} released</code></div>
    {interrupted && !repair && <p>{interrupted.reason || 'Access stopped. Earlier evidence remains visible. The investigation may be incomplete.'}</p>}
    {!repair && signals.length>0 && <p>No supported repair matched the evidence. No changes were made.</p>}
    {signals.map(({signal,source,target,parent})=><div key={target.uid+source+signal} className="wkSignal">
      <strong>{parent?.name || target.name} · {source==='previous'?'Previous exit · ':''}{signal}</strong>
      {!repair && <p>{hints[signal] || 'Kubernetes reported this condition. Its underlying cause is unconfirmed.'}</p>}
      <code>{target.namespace} / {target.name}</code>
    </div>)}
    {!interrupted && !repair && <p>{finished?.trace.check==='finish' && <b>{finished.trace.measured?'Observed totals':'Model interpretation'} · </b>}{finished?.trace.answer || 'No confirmed findings.'}</p>}
  </section>
}
