const main = document.querySelector('main')
const modal = document.querySelector('dialog')
const notice = document.querySelector('#notice')
const pages = {map:'Access map', list:'Assignments', log:'Decision log'}
let demo = simulation(), selected = demo.current('A'), expanded=false
let agentFilter='All agents', eventFilter='All events', timer
const page=()=>Object.hasOwn(pages,location.hash.slice(1))?location.hash.slice(1):'map'
const time=t=>new Date(t*1000).toISOString().slice(11,19)
const worker=a=>'worker-0'+(a.agent==='A'?1:2)
const agents=()=>['A','B'].map(demo.current)
const btn=(action,label,symbol,cls='')=>`<button data-do="${action}" class="${cls}">${symbol?icon(symbol):''}${label}</button>`
const square=(action,title,symbol)=>`<button class="square" data-do="${action}" title="${title}" aria-label="${title}">${icon(symbol,18)}</button>`
const nameTag=a=>`<span class="name">${bot(a.agent,25)}Agent ${a.agent}</span>`
const badge=status=>`<span class="badge ${status}">${icon(({Active:'check',Approved:'check',Revoked:'stop',Expired:'clock',Released:'check',Denied:'close',Withheld:'stop'})[status],14)}${status}</span>`
const field=(symbol,label,value)=>`<dt>${icon(symbol,16)}${label}</dt><dd>${value}</dd>`
document.querySelector('#help').innerHTML=icon('flask',16)+'Simulation'
function render() {
  const view=page()
  document.title=pages[view]+' · Ephemeral Agents'
  document.querySelector('nav').innerHTML=Object.entries(pages).map(([k,n])=>
    `<a href="#${k}" ${view===k?'aria-current="page"':''}>${icon(k,18)}${n}</a>`).join('')
  const active=agents().filter(a=>a.status==='Active').length
  main.innerHTML=`<div class="heading">
    <div><h1>${pages[view]}</h1>
    <div class="sub"><i></i>2 workers online <b>·</b> ${active} active assignment${active===1?'':'s'}</div></div>
    <div class="actions">${btn('reset','Reset demo','reset')}${btn('run','Run both reads','play','primary')}</div>
    </div>${view==='map'?`<div class="split ${expanded?'expanded':''}">${map()}${details()}</div>${journal(true)}`
    :view==='list'?`<div class="split assignments">${assignmentList()}${details()}</div>`:journal(false)}`
}

function map() {
  return `<section class="panel map" aria-label="Access paths">
    <div class="tools"><span>${icon('clock',16)}${time(demo.now)} UTC</span>${square('expand',expanded?'Collapse map':'Expand map',expanded?'shrink':'expand')}</div>
    <div class="diagram">
      ${agents().map((a,i)=>{
        const active=a.status==='Active'
        return `<div class="lane lane${i} ${active?'open':'blocked'}">
          <button class="agent" data-do="select" data-id="${a.id}" aria-pressed="${a===selected}">
            ${bot(a.agent,50)}<strong>Agent ${a.agent}</strong><span><i></i>Online</span>
          </button>
          <div class="link">
            <svg preserveAspectRatio="none" viewBox="0 0 200 100" aria-hidden="true">
              <path d="M0 0 H112 C162 0 128 100 188 100 H200"/>
            </svg>
            <span>${icon(active?'check':a.status==='Expired'?'clock':'stop',14)}${a.status}</span>
          </div>
        </div>`
      }).join('')}
      <div class="device gate">${device('gate')}<strong>Protected tool</strong><code>metadata.read</code></div>
      <div class="pipe ${agents().some(a=>a.status==='Active')?'':'idle'}"><span></span></div>
      <div class="device store">${device('store')}<strong>Bucket alpha</strong><span>Storage provider</span></div>
    </div>
    <div class="legend"><span>Active path</span><span>Blocked path</span></div>
  </section>`
}

function details() {
  const a=selected, active=a.status==='Active', latest=demo.current(a.agent)===a
  const revoked=a.end
  return `<section class="panel details" aria-label="Assignment details">
    <h2>Assignment details</h2>
    <div class="identity">${bot(a.agent,43)}<div><strong>Agent ${a.agent}</strong><code>${worker(a)}</code></div>${badge(a.status)}</div>
    <dl>
      ${field('hash','Assignment',`<code>${a.id}</code>`)}
      ${field('code','Operation','<code>metadata.read</code>')}
      ${field('bucket','Resource','<code>bucket/alpha</code>')}
      ${field('send','Recipient',`Agent ${a.agent}`)}
      ${field('user','Owner','Demo owner')}
      ${field('clock','Deadline',time(a.deadline)+' UTC')}
    </dl>
    <p class="hint">${icon('info',16)}${revoked?`Revoked at ${time(revoked)} UTC. The worker stays online.`:active?'Revoking access ends this assignment only. The worker stays online.':'The deadline passed. This worker needs fresh approval to read again.'}</p>
    <div class="actions">${btn('test','Test read','play')}${active?btn('revoke','Revoke access','stop','danger'):latest?btn('approve','New assignment','plus','primary'):btn('latest','View current','arrow')}</div>
  </section>`
}

function assignmentList() {
  return `<div class="register"><section class="panel list"><div class="sectionhead"><h2>All assignments <span>${demo.assignments.length}</span></h2>
  ${btn('advance','Advance 1 min','clock')}</div>
  <div class="columns assignment"><span>Worker</span><span>Assignment</span><span>Deadline (UTC)</span><span>Status</span></div>
  ${demo.assignments.map(a=>`<button class="row assignment" data-do="select" data-id="${a.id}" aria-pressed="${selected===a}">
  ${nameTag(a)}<code>${a.id}</code><span>${time(a.deadline)}</span>${badge(a.status)}</button>`).join('')}</section>${timeline(selected)}</div>`
}
function timeline(a) {
  const until=a.end??Math.min(demo.now,a.deadline)
  const elapsed=100*(until-a.start)/(a.deadline-a.start)
  const remaining=a.deadline-demo.now
  const status=a.end?'Revoked at '+time(a.end):remaining>0?
    Math.floor(remaining/60)+'m '+remaining%60+'s remaining':'Expired'
  return `<section class="panel timeline">
    <div class="sectionhead"><h2>Access window</h2><code>${a.id}</code></div>
    <div class="track ${a.status}" style="--elapsed:${elapsed}%"><div></div></div>
    <div class="ends"><span>Approved ${time(a.start)}</span><span>Deadline ${time(a.deadline)}</span></div>
    <div class="clock">${icon('clock',16)}${time(demo.now)} UTC <strong>${status}</strong></div>
  </section>`
}
function filter(id,choices,current) {
  return `<select aria-label="${id}" id="${id}">${choices.map(c=>`<option ${c===current?'selected':''}>${c}</option>`).join('')}</select>`
}
function journal(short) {
  const entries=short?demo.history.slice(0,5):demo.history.filter(e=>
    (agentFilter==='All agents'||agentFilter==='Agent '+e.assignment.agent) &&
    (eventFilter==='All events'||eventFilter===e.outcome))
  return `<section class="panel journal">
    <div class="sectionhead"><h2>${short?'Recent decisions':'All decisions'}</h2>
    ${short?`<a href="#log">View decision log ${icon('arrow',16)}</a>`:`<div class="actions">${filter('Agent',['All agents','Agent A','Agent B'],agentFilter)}
    ${filter('Outcome',['All events','Released','Denied','Withheld','Approved','Revoked','Expired'],eventFilter)}</div>`}</div>
    <div class="columns event"><span>Time (UTC)</span><span>Worker</span><span>Assignment</span><span>Event</span><span>Outcome</span><span>Provider reads</span></div>
    ${entries.map(e=>`<button class="row event" data-do="trace" data-id="${e.id}">
      <span>${time(e.time)}</span>${nameTag(e.assignment)}<code>${e.assignment.id}</code><span>${e.event}</span>${badge(e.outcome)}
      <span ${e.reads!=null?`data-read="${e.reads}"`:''}>${e.reads??'–'}</span>${icon('next',16)}</button>`).join('')||'<p class="empty">No decisions match these filters.</p>'}
    </section>`
}
function show(title,body,actions='') {
  modal.innerHTML=`<div class="sectionhead"><h2 id="modalTitle">${title}</h2>${square('close','Close','close')}</div>
  <div class="body">${body}</div>${actions?`<div class="actions">${actions}</div>`:''}`
  modal.showModal()
}
function trace(e) {
  const a=e.assignment
  const description={
    Released:'The tool checked access again and released the region to the approved worker.',
    Denied:`The assignment was ${e.reason.toLowerCase()}. The tool blocked the request before it reached storage.`,
    Withheld:'The owner revoked access during the read. The tool checked again and withheld the result.',
    Revoked:'The owner ended this assignment. The worker stayed online and other assignments were unaffected.',
    Approved:'The owner approved one worker to read region metadata from bucket alpha.',
    Expired:'The assignment reached its deadline. The worker needs a new approval.'
  }
  show('Decision details',`<div class="identity">${nameTag(a)}${badge(e.outcome)}</div><p>${description[e.outcome]}</p>
    <dl>${field('clock',e.event,time(e.time)+' UTC')}${field('hash','Assignment',a.id)}${field('code','Operation','metadata.read')}${field('bucket','Resource','bucket/alpha')}
    ${e.reads!=null?field('shield','Invocation',e.reads?'Allowed':'Denied')+field('bucket','Provider reads',e.reads)+field('send','Release',e.reads?e.outcome:'Skipped'):''}</dl>`,
    `<button data-do="inspect" data-id="${a.id}">View assignment ${icon('arrow')}</button>`)
}
function update(message) {
  modal.close()
  render()
  clearTimeout(timer)
  notice.textContent=message
  timer=setTimeout(()=>notice.textContent='',4000)
}
function testRead(a,interrupt=false) {
  const result=demo.read(a,interrupt)
  return `Agent ${a.agent} · ${result} · ${result==='Denied'?'0 reads':'1 read'}`
}
function select(id) {
  selected=demo.assignments.find(a=>a.id===id)
}
document.addEventListener('click',event=>{
  const button=event.target.closest('[data-do]')
  if(!button) return
  const {do:action,id}=button.dataset
  const a=selected
  switch(action) {
    case 'help':
      show('Local simulation',`<p>Act as the owner of two workers reviewing the same bucket. Agent A’s assignment has been revoked. Agent B still has access.</p>
        <p>Run both reads to compare outcomes. Select an active worker and choose Test read to try revoking access during a lookup.</p>
        <p>Each action advances a simulated clock. The Assignments tab lets you skip ahead. All data stays in memory and resets on reload. No real tools or storage are connected.</p>`)
      break
    case 'close': modal.close(); break
    case 'trace': trace(demo.history.find(e=>e.id===Number(id))); break
    case 'inspect':
      modal.close()
      select(id)
      location.hash='list'
      break
    case 'select':
      expanded=false
      select(id)
      render()
      document.querySelector('[data-do="select"][aria-pressed="true"]').focus({preventScroll:true})
      if (page()==='list' && innerWidth<=960) document.querySelector('.details').scrollIntoView({block:'nearest'})
      break
    case 'expand':
      expanded=!expanded
      render()
      document.querySelector('[data-do="expand"]').focus()
      break
    case 'advance':
      demo.advance(60)
      update('Simulation time · '+time(demo.now)+' UTC')
      break
    case 'latest': selected=demo.current(a.agent); render(); break
    case 'reset':
      demo=simulation()
      selected=demo.current('A')
      agentFilter='All agents'
      eventFilter='All events'
      expanded=false
      update('Demo reset · Agent A revoked, Agent B active')
      break
    case 'run':
      demo.advance()
      update(agents().map(x=>testRead(x)).join('    /    '))
      document.querySelector('.diagram')?.classList.add('run')
      break
    case 'test':
      if (a.status==='Active') {
        show('Test a read',`<p>Agent ${a.agent} will request region metadata from bucket alpha. Choose when the owner revokes access.</p>
          <p>Revoking during the read ends ${a.id} permanently in this simulation.</p>`,
          btn('interrupt','Revoke during read','stop','danger')+btn('read','Keep active','play','primary'))
        break
      }
      demo.advance()
      update(testRead(a))
      break
    case 'interrupt': case 'read':
      demo.advance()
      update(testRead(a,action==='interrupt'))
      break
    case 'revoke':
      show('Revoke access?',`<p>Agent ${a.agent} will lose access to bucket alpha through ${a.id}. Its worker will stay online. This assignment cannot be reactivated.</p>`,
        btn('close','Cancel')+btn('confirm','Revoke access','stop','danger'))
      break
    case 'confirm':
      demo.revoke(a)
      demo.advance()
      update(a.id+' revoked · Worker still online')
      break
    case 'approve':
      show('New assignment',`<p>Approve a separate assignment for Agent ${a.agent}. The previous assignment stays ${a.status.toLowerCase()}.</p>
        <dl>${field('user','Owner','Demo owner')}${field('shield','Worker',worker(a))}${field('code','Operation','metadata.read')}${field('bucket','Resource','bucket/alpha')}${field('send','Recipient','Agent '+a.agent)}
        <dt><label for="duration">Duration</label></dt><dd><select id="duration"><option value="1">1 minute</option><option value="5" selected>5 minutes</option><option value="10">10 minutes</option></select></dd></dl>`,
        btn('close','Cancel')+btn('issue','Approve assignment','check','primary'))
      break
    case 'issue':
      demo.advance()
      selected=demo.approve(a.agent,Number(document.querySelector('#duration').value))
      update(selected.id+' approved · Agent '+a.agent)
      break
  }
})
document.addEventListener('change',({target})=>{
  if(target.id==='Agent') agentFilter=target.value
  else if(target.id==='Outcome') eventFilter=target.value
  else return
  render()
  document.getElementById(target.id).focus()
})
window.addEventListener('hashchange',()=>{
  modal.close()
  if(page()==='map') selected=demo.current(selected.agent)
  render()
  window.scrollTo(0,0)
})
render()
