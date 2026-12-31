import {Button} from '../../ui/button'
import {Dialog} from '../../ui/dialog'
import {useState} from 'react'

const day=at=>new Date(at).toISOString().replace('T',' ').slice(0,16)

// The reads that every process of an app gets without a question. They are here also while no process is connected.
export function Standing({apps,known,busy,stop}){
  const [asked,ask]=useState()
  const rows=apps.flatMap(app=>(app.allow||[]).map(a=>({...a,app})))
  if(!rows.length) return null
  return <section className="ovPanel ovStanding" aria-label="Approved for every process">
    <div className="ovHead"><h2>Approved for every process</h2><small>New processes of these apps read without asking you.</small></div>
    <div className="ovScroll"><table>
      <thead><tr><th>Agent</th><th>Tool</th><th>Arguments</th><th>Connection</th><th>Sees</th><th>Approved by</th><th>Until (UTC)</th><th><span className="ovHide">Action</span></th></tr></thead>
      <tbody>{rows.map(r=><tr key={r.id}><td><b>{r.app.name}</b></td><td>{r.tool}</td><td>{r.inputs.join(', ')||'None'}</td><td>{r.connection}</td><td>{r.fields.join(', ')}</td><td>{r.by||'You'}</td><td>{day(r.until)}</td>
        <td className="ovNum"><Button kind="stop" disabled={!known||!!busy} aria-label={'Stop '+r.tool+' for every process of '+r.app.name} onClick={()=>ask(r)}>{busy===r.id?'Stopping…':'Stop'}</Button></td></tr>)}</tbody>
    </table></div>
    {asked&&<Dialog label="Stop for every process" close={()=>ask()}>
      <h2>Stop {asked.tool} for {asked.app.name}?</h2>
      <p>Every process that has this read now loses it, also what it was allowed to pass on. New processes have to ask you again.</p>
      <div className="opButtons"><Button kind="stop" onClick={()=>{ask();stop(asked)}}>Stop for every process</Button><Button onClick={()=>ask()}>Cancel</Button></div>
    </Dialog>}
  </section>
}
