// Synthetic time advances only on actions. No runtime, credentials or network.
function simulation() {
  let now = 14*3600 + 30*60
  const history = [], assignments = []
  const current = agent => assignments.find(a=>a.agent===agent)
  function record(assignment, event, outcome, time=now) {
    history.unshift({ assignment, event, outcome, time, id:history.length+1 })
  }
  function advance(seconds=1) {
    now+=seconds
    for (const a of [...assignments].sort((a,b)=>a.deadline-b.deadline)) {
      if (a.status==='Active' && a.deadline<=now) {
        a.status='Expired'
        record(a,'Deadline','Expired',a.deadline)
      }
    }
  }
  function approve(agent, minutes=5) {
    if(current(agent)?.status==='Active') return
    const a = {agent, start:now, id:'ASG-'+(1042+assignments.length), deadline:now+minutes*60, status:'Active'}
    assignments.unshift(a)
    record(a,'Approval','Approved')
    return a
  }
  function revoke(a) {
    if (a.status!=='Active') return
    a.status='Revoked'
    a.end=now
    record(a,'Revocation','Revoked')
  }
  function read(a, interrupt=false) {
    const admitted=a.status==='Active'
    if(admitted && interrupt) revoke(a)
    const outcome=!admitted?'Denied':a.status==='Active'?'Released':'Withheld'
    record(a,'Metadata read',outcome)
    Object.assign(history[0],{reads:+admitted,reason:a.status})
    return outcome
  }
  const a=approve('A'), b=approve('B')
  advance(30)
  read(a)
  advance(30)
  read(b)
  advance(60)
  revoke(a)
  advance(2)
  read(a)
  read(b)
  return {history, assignments, current, advance, approve, revoke, read, get now(){return now}}
}

if (typeof module !== 'undefined') module.exports = simulation
