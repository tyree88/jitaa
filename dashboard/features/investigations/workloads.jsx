import {useEffect,useState} from 'react'
import {Connections,useCatalog} from '../connections/connections'
import {Catalog,empty,names} from './catalog'
import {Run} from './run'
import {AccessOverview} from '../overview/overview'
import {Activity} from '../history/activity'
import {LiveGraph} from '../live-graph/live-graph'
import {Button} from '../../ui/button'

export function Workloads({session,feeds,mast,panel,focus,download,draft,setDraft,selection,select,graph,setGraph}) {
  const {latest,events,error} = session
  const [editing,edit] = useState(false)
  const active = latest?.phase==='automatic'
  const compose = !latest || (!active && editing)
  useEffect(()=>{
    if (active) edit(false)
  },[active])
  const history = latest && editing && empty[panel.name]
  // With an agent or a connection of the gateway selected, each tool panel shows that selection.
  const followed = selection.source && !['run','lab'].includes(selection.source) && empty[panel.name]
  const sources = ['Access','Activity','Connections','Live graph'].includes(panel.name) || followed
  const research=latest?.example==='research'
  const labels=research?['Code','Docs']:events[0]?.trace?.mode==='diagnose'?['Triage','Pod diagnosis']:
    latest?names(events[0].trace.target.kind):[]
  const roles={a:labels[0],b:labels[1]}
  const sync = useCatalog(session,!session.auth?.deployed && session.run!==undefined && !session.pending && !error &&
    (sources || (compose && !history && !session.busy)))
  const connections = sources && (panel.name==='Connections'?
    <Connections session={session} inventory={sync} focus={focus} feeds={feeds}/>:
    panel.name==='Access'?<AccessOverview {...{session,inventory:sync,focus,feeds}}/>:
    panel.name==='Activity'?<Activity {...{session,feeds}}/>:
    <LiveGraph {...{session,inventory:sync,focus,roles,feeds,panel:panel.name,selection,select,graph,setGraph}}/>)
  useEffect(()=>{ window.scrollTo(0,0) },[latest?.run,compose])
  return <div className="ops research workloads ivWorkspace">
    {mast}
    <main className="ivWidth">
      {error && <p role="alert">{error}<Button onClick={()=>location.reload()}>Reconnect</Button></p>}
      {research && sources ? <>
        {active && <div className="opButtons">
          <Button onClick={()=>focus('Overview')}>Return to project research</Button>
          {Object.entries(latest.workers).filter(([,w])=>w.execution!=='Exited').map(([id])=>
            <Button key={id} onClick={()=>session.interrupt(id)}>Revoke {roles[id]}</Button>)}
        </div>}
        {connections}
      </> : compose && !history ? connections || <Catalog panel={panel} sync={sync} draft={draft} setDraft={setDraft} focus={focus}
        session={{...session,act:(...args)=>{focus('Overview',true);session.act(...args)}}}
        back={latest ? ()=>{edit(false);focus('Overview')} : undefined}/> :
        <Run {...{connections,panel,session,selection,select}} key={latest.run} start={()=>{focus('Overview');setDraft({});if(selection.agent) select({});edit(true)}} download={()=>download(events)}
          roles={labels}/>}
    </main>
  </div>
}
