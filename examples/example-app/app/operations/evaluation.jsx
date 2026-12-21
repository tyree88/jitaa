import {useEffect,useState} from 'react'
import './evaluation.css'

const repo='https://github.com/tyree88/ephemeral-agents/'
const checkpoints=['Approve A · alpha','Approve A · beta','Approve B · alpha','Revoke A during alpha','Retry A · alpha','Retry A · beta','Retry B · alpha']
const suites={core:'Python host & recovery',rust:'Rust evaluator & parity',binding:'Python → Rust binding',gateway:'Gateway · offline MCP'}
const gaps={
  RQ1:[207,'Bind duplicate approvals to one immutable grant.'],
  RQ2:[204,'Verify the execution independently of its session key.'],
  RQ3:[208,'Keep A’s beta grant when only alpha ends.'],
  RQ4:[209,'Withhold a pending reply at assignment scope.'],
  RQ5:[211,'Correlate gateway, provider and worker observations.'],
  RQ6:[216,'Reproduce the comparison and the separate kind lab check.'],
}

function Issue({id,children}){
  return <a href={repo+'issues/'+id} target="_blank" rel="noreferrer">{children||'#'+id} ↗</a>
}

function Results({checks}){
  const rows=checks.browser
  const metrics=checks.comparison
  const outstanding=metrics?.filter(m=>m.outcome!=='pass')
  return <div className="evGrid">
    <section className="ivBox">
      <div className="opRow"><h2>Two workers, three grants</h2><Issue id={202}/></div>
      <p>Dashboard → two Python SDK processes → MCP gateway → counting test provider. Each row compares the provider’s call count change with the SDK receipt.</p>
      {!rows?<p role="alert">Browser comparison failed. No confirmed receipts.</p>:
        <table><thead><tr><th>Operator action</th><th>Calls</th><th>Worker result</th></tr></thead>
          <tbody>{rows.map((row,i)=><tr key={i} data-stop={i===3}>
            <th scope="row">{checkpoints[i]}</th><td>{row.calls}</td>
            <td data-ok={row.received}>{row.received?'Received':row.calls?'Withheld':'Denied'}</td>
          </tr>)}</tbody></table>}
      <p><strong>Next proof</strong> · Revoke A’s alpha grant mid-call while A keeps beta and B keeps alpha. <Issue id={209}/></p>
    </section>
    <section className="ivBox">
      <div className="opRow"><h2>Authorization checks</h2><a href="/principles">Principles ↗</a></div>
      {Object.entries(suites).map(([id,label])=><div className="evStat" key={id}><span>{label}</span>
        <b data-ok={!!checks[id]}>{checks[id]?checks[id]+' passed':'Check failed'}</b></div>)}
      <p>Local suites overlap. Live model, cluster and hosted integrations are outside this run.</p>
      <h2>Rust migration</h2>
      <p>Python owns live decisions. Rust evaluates supplied facts. <Issue id={125}>Runtime decision{checks.issues?' · '+checks.issues.rust:''}</Issue></p>
      {metrics?<><div className="evStat"><strong>M4 · archived trials</strong><b>{metrics.length-outstanding.length} / {metrics.length} met budget</b></div>
        {outstanding.map(m=><div className="evStat" key={m.workers+m.metric}><span>{m.metric} · {m.workers} {m.workers===1?'worker':'workers'}</span><b data-ok="false">{m.ratio}× · {m.outcome}</b></div>)}
        <p>Ratios compare the binding with Python. <a href={repo+'blob/main/docs/rust-m4-results.md'}>Trial results ↗</a></p>
      </>:<p role="alert">M4 trial validation failed.</p>}
    </section>
  </div>
}

function Migration({stages,prompt,issues}){
  const [status,setStatus]=useState('')
  async function copy(){
    try{
      await navigator.clipboard.writeText(prompt)
      setStatus('Prompt copied')
    }catch{setStatus('Open the prompt below to select and copy it.')}
  }
  return <section className="ivBox">
    <div className="opRow"><h2>Rust migration plan</h2>
      <div className="opButtons"><span role="status">{status}</span>
        <button onClick={copy}>Copy agent prompt</button></div></div>
    <p>First decision · <Issue id={125}/> governs the transfer. <Issue id={143}/> governs the default switch. Issue counts show tracking progress only.</p>
    {stages.map(({name,first,last,exit})=>{
      const states=issues?.rustIssues?.slice(first-116,last-115)
      return <details key={name}><summary>{name}
        {states&&<code> · {states.filter(s=>s==='closed').length}/{states.length} closed</code>}</summary>
        <p>{exit}</p>
        <div className="opButtons">{Array.from({length:last-first+1},(_,i)=>
          <Issue key={i} id={first+i}>#{first+i}{states?' · '+states[i]:''}</Issue>)}</div>
      </details>
    })}
    <details><summary>Read agent prompt</summary><pre>{prompt}</pre></details>
  </section>
}

export function Evaluation({session,focus}){
  const [data,set]=useState()
  const [load,reload]=useState(0)
  useEffect(()=>{
    if(session.run===undefined) return
    let active=true
    session.send('evaluation',{}).then(value=>{if(active)set(value)}).catch(()=>{if(active)set(null)})
    return ()=>{active=false}
  },[session.send,session.run,load])
  const {coverage,requirements,report}=data||{}
  const issues=report?.checks.issues
  return <div className="ev">
    <div className="opRow opTitle"><h1>Platform evaluation</h1>
      <div className="opButtons">
        <button onClick={()=>focus('Live graph')}>Live graph ↗</button>
        <button onClick={()=>{set(undefined);reload(load+1)}}>Refresh report</button>
      </div>
    </div>
    {data===undefined?<p role="status">Reading local evidence…</p>:!data?<p role="alert">Could not verify the local report. Check the host and rerun the evaluation.</p>:<>
      <section className="ivBox evLead">
        <div className="opRow"><h2>Can an owner stop one grant?</h2><Issue id={201}>Operations spec</Issue></div>
        <p>The core supports individual cancellation. The gateway’s revoke button currently ends every grant for that execution.</p>
        {report?<code>Local test snapshot · {report.at} · {report.revision.slice(0,9)}{report.dirty?' + local changes':''}</code>:
          <p role="status">No local evaluation yet. Run the comparison to collect provider counts and worker receipts.</p>}
        <details open={!report}><summary>Reproduce the evaluation</summary>
          <p>In examples/example-app run <code>npm run evaluate</code> after setup. Add <code>-- --issues</code> to read GitHub issue states. Refresh when complete.</p>
        </details>
      </section>
      {report&&<Results checks={report.checks}/>}
      <Migration prompt={data.prompt} stages={data.stages} issues={issues}/>
      <section className="ivBox">
        <div className="opRow"><h2>Release requirements</h2><a href={repo+'blob/main/PRD.md'}>Product contract ↗</a></div>
        <p>Architecture test coverage · {Object.entries(coverage).map(([s,n])=>n+' '+s.toLowerCase()).join(' · ')}. Coverage counts tagged principles independently of test outcomes.</p>
        {requirements.map(({id,goal,tests})=><details key={id}>
          <summary>{id} · {gaps[id]?.[1]||goal}</summary>
          <p>{goal} <code>{tests}</code> {gaps[id]&&<Issue id={gaps[id][0]}/>}</p>
        </details>)}
        <p>{issues?<>{issues.open} open across {issues.total} GitHub issues · {issues.operations.filter(s=>s==='closed').length} of {issues.operations.length} Operations tasks closed at capture.</>:
          report?.checks.issues===null?'GitHub snapshot failed.':'GitHub states were not collected.'} <Issue id={1}>Platform backlog</Issue></p>
      </section>
    </>}
  </div>
}
