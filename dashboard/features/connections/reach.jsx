import {reach} from '../live-graph/network.mjs'

export function Reach({source:{type,gateway}}){
  const {observe,control}=reach[type]
  return <div className="netReach"><p><b>Observe</b> {observe}</p>
    <p><b>Control</b> {gateway?.closed?'Nothing to approve or end. This execution is over.':control}</p></div>
}
