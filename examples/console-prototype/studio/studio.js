const main=document.querySelector('main'), nav=document.querySelector('nav'), dialog=document.querySelector('dialog')
const concepts=['Orbit','Timeline','Passes','Relay','Dossier']
const agents=['A','B']
const repeat=(n,fn)=>Array.from({length:n},(_,i)=>fn(i)).join('')
const act=(key,text,cls='',attrs='')=>`<button class="${cls}" data-action="${key}" ${attrs}>${text}</button>`
const logo=`<svg width="31" height="31" viewBox="0 0 32 32" fill="none" stroke="currentColor" stroke-width="3.4"><path d="M2 19 11 4h7L3 29m8 0L26 4m-7 25 10-17m-2 17 4-7"/></svg>`
const brand=`<div class="brand">${logo}Ephemeral Agents</div>`
const glyph=(i)=>`<svg width="26" height="26" viewBox="-14 -14 28 28" fill="none" stroke="currentColor" stroke-width="2.7">${i?repeat(4,k=>`<path transform="rotate(${90*k})" d="M0 -12v6l6 6h6"/>`):repeat(3,k=>`<ellipse rx="5" ry="12" transform="rotate(${60*k})"/>`)}</svg>`
const lab=`<span class="lab">${icon('flask',15)} Simulation</span>`
const btnReset=()=>act('reset',icon('reset')+'Reset','reset','aria-label="Reset simulation"')
const readCount=n=>n+(n===1?' read':' reads')
const label=t=>t===null?'No revocation':t<4?'Before invocation':t<8?'During lookup':'After release'
const keyTime=t=>'14:32:'+String(t).padStart(2,'0')
let view, timing, frame, timer, selected, face, report
// These are independent replays. Each starts with two fresh synthetic approvals.
// At ties, invocation or release is decided before the owner's cancellation.
function compare(){
  const demo=simulation()
  demo.revoke(demo.current('B'))
  return agents.map((agent,i)=>{
    const a=demo.approve(agent)
    const t=timing[i]
    const ended=t!==null&&t<=frame
    const called=frame>=4
    const blocked=called&&t!==null&&t<4
    let result='Ready'
    if(blocked||frame>=8){
      if(blocked)demo.revoke(a)
      result=demo.read(a,t!==null&&t>=4&&t<8)
    }else if(called)result='Reading'
    if(ended)demo.revoke(a)
    if(ended&&!called)result='Revoked'
    const reads=Number(called&&!blocked)
    return {i,agent,id:a.id,t,ended,reads,result,release:Number(result==='Released'),
      color:result==='Withheld'?'amber':result==='Denied'||result==='Revoked'?'red':'green'}
  })
}
const outcomes={
  Revoked:'The owner ended the assignment. The worker is still online and has not requested the read yet.',
  Denied:'The owner revoked access before invocation. The tool stopped the request before storage.',
  Withheld:'Storage was read once. The release check found the assignment revoked and withheld the result.',
  Released:'Both checks passed. The tool released the region to the approved worker.',
  Ready:'The worker is online. The next request will be checked against its assignment.',
  Reading:'The tool admitted the read. Release still requires a separate check.'
}
function initialize(){
  clearInterval(timer);timer=null
  timing=[view===1||view===4?6:2,null]; frame=12;selected=0;face=[false,false];report=0
}
function picker(){
  return `<div class="picker">${[2,6,10].map((t,i)=>act('time'+t,['Before read','Mid-read','After release'][i],timing[0]!==null&&label(timing[0])===label(t)?'chosen':'')).join('')}</div>`
}
function orbit(rows){
  const a=rows[selected]
  return `<div class="sky">
    <div class="atmosphere"><canvas data-art="globe" width="1400" height="1400" aria-hidden="true"></canvas>
      <svg class="rings" viewBox="0 0 800 800" aria-hidden="true" fill="none">
        <g stroke="#90dafa" stroke-opacity=".28">
          <circle cx="400" cy="400" r="312" stroke-dasharray="2 9"/>
          <circle cx="400" cy="400" r="322" stroke-dasharray="1 64" stroke-width="7"/>
          <ellipse cx="400" cy="400" rx="389" ry="127" transform="rotate(-28 400 400)"/>
          <ellipse cx="400" cy="400" rx="370" ry="174" transform="rotate(37 400 400)" stroke-dasharray="6 6"/>
        </g>
      </svg>
      ${rows.map(r=>act('agent'+r.i,`<i></i><span>Agent ${r.agent}<small>${r.result}</small></span>`,'sat s'+r.i+' '+r.color+(selected===r.i?' focus':''))).join('')}
      <div class="core">${icon('bucket',26)}<b>alpha</b><small>metadata.read</small></div>
    </div>
    <header>${brand}<div class="row">${lab}${btnReset()}</div></header>
    <div class="flight">
      <div class="online"><i></i>2 workers online</div>
      <h1>Access orbit</h1>
      <div class="telemetry">
        ${rows.map(r=>act('agent'+r.i,`${glyph(r.i)}<span>Agent ${r.agent}<small>${r.id}</small></span><strong class="${r.color}">${r.result}</strong>${icon('next')}`,selected===r.i?'chosen':'')).join('')}
      </div>
      <div class="reading"><b>Agent ${a.agent} &nbsp; / &nbsp; ${readCount(a.reads)}</b><p>${outcomes[a.result]}</p></div>
      ${act('toggle'+selected,icon(a.t!==null?'reset':'stop')+(a.t!==null?'Replay with access':'Revoke before read'),'action')}
    </div>
    <footer>${act('play',icon(timer?'close':'play',19)+(timer?'Pause':'Replay'),'play')}
      <div class="rail"><input type="range" min="0" max="12" value="${frame}" aria-label="Replay position" id="scrub">
        <div><span>Approval</span><span>Invocation</span><span>Release</span><span>End</span></div></div>
      <code>${keyTime(frame)} UTC</code>
    </footer>
  </div>`
}
function timeline(rows){
  return `<div class="editor">
  <header>${brand}<div class="row">${lab}${btnReset()}</div></header>
  <div class="cut">
    <div class="title"><div><h1>Decision timeline</h1><p>Move Agent A’s revocation marker to see what reaches storage.</p></div>${picker()}</div>
    <section class="tracks">
      <div class="transport">${act('play',icon(timer?'close':'play')+(timer?'Pause':'Replay'),'play')}<code>${keyTime(frame)} <em>UTC</em></code><span>bucket/alpha &nbsp; / &nbsp; metadata.read</span></div>
      <div class="grid">
        <div class="labels"><small>WORKERS</small>${rows.map(r=>`<div>${glyph(r.i)}<b>Agent ${r.agent}</b></div>`).join('')}</div>
        <div class="wave">
          <div class="ruler">${repeat(7,i=>`<span>${String(i*2).padStart(2,'0')}s</span>`)}</div>
          ${rows.map(r=>`<div class="track">
            <div class="activeLine" style="width:${(r.t??12)*100/12}%">${repeat(68,j=>`<i style="height:${15+Math.abs(Math.sin(j*4+r.i)*Math.cos(j*.26))*78}%"></i>`)}</div>
            ${r.t!==null?`<div class="dead" style="left:${r.t*100/12}%"></div>`:''}
            <div class="pin invoke" title="Invocation"></div><div class="pin release" title="Release checkpoint"></div>
          </div>`).join('')}
          <div class="cursor" style="left:${frame*100/12}%"></div>
          <div class="flag" style="left:${timing[0]*100/12}%"><b>− &nbsp; Revoke A</b></div>
          <input id="cut" type="range" min="0" max="12" step="1" value="${timing[0]}" aria-label="Revoke Agent A at second">
        </div>
      </div>
      <div class="key"><span>Active permission</span><span>Revoked</span><span>Check at 4s and 8s</span></div>
    </section>
    <section class="outputs">${rows.map(r=>`<article><div class="row">${glyph(r.i)}<b>Agent ${r.agent}</b><span class="${r.color}">${r.result}</span></div>
      <h2>${readCount(r.reads)} <em>/</em> ${r.release} release${r.release===1?'':'s'}</h2><p>${outcomes[r.result]}</p></article>`).join('')}</section>
  </div></div>`
}
function passes(rows){
  return `<div class="hall"><header>${brand}<div class="row">${lab}${btnReset()}</div></header>
    <div class="passlayout">
      <section><small>BUCKET &nbsp; / &nbsp; ALPHA</small>
      <h1>Access<br> passes</h1><p>One assignment per worker. Flip a pass to inspect its scope and last read.</p>
      <div class="summary">${rows.filter(r=>!r.ended).length} of 2 active <span>·</span> 2 online</div>
      ${act('flipAll',icon('reset')+'Flip both passes','action')}</section>
      <div class="rack">
      ${rows.map(r=>`<div class="holder">
        ${act('flip'+r.i,`<span class="slot"></span>
          <span class="passhead">${logo} <b>${r.id}</b></span>
          ${face[r.i]?`<span class="back"><b>Agent ${r.agent}</b>${[['Worker','worker-0'+(r.i+1)],['Operation','metadata.read'],['Resource','bucket/alpha'],['Recipient','Agent '+r.agent],['Duration','5 min'],['Last test',r.result],['Provider reads',r.reads]].map(([k,v])=>`<span>${k}<b>${v}</b></span>`).join('')}</span>`:
            `<canvas data-art="${r.agent}" width="520" height="520"></canvas><strong>Agent ${r.agent}</strong><span class="alias">worker-0${r.i+1}</span>`}
          <span class="tear"><span class="barcode"></span><b>${r.ended?'Revoked':'Active'}</b></span>`,
          'pass pass'+r.i+(r.ended?' void':''),'aria-label="Flip Agent '+r.agent+' pass"')}
        <div class="tag">${act('toggle'+r.i,icon(r.ended?'plus':'stop',16)+(r.ended?'Replay with access':'Revoke access'))}</div>
      </div>`).join('')}</div>
    </div>
  </div>`
}
function relay(rows){
  return `<div class="bench">
    <section class="machine">
      ${repeat(4,i=>`<i class="screw screw${i}"></i>`)}
      <header>${brand}<div class="row">${lab}${btnReset()}</div></header>
      <div class="faceplate">
        <div><h1>Access relay</h1><p>Toggle a permission to test both circuits.</p></div>
        <div class="grille"></div>
        <div class="unit">EA–02<br><small>DUAL CHANNEL</small></div>
      </div>
      <div class="chassis">
        <div class="switches">${rows.map(r=>act('toggle'+r.i,`<span>Agent ${r.agent}<small>● ONLINE</small></span><span class="rocker"><b>I</b><b>O</b></span>`,'toggle '+(r.ended?'off':'on'),'aria-pressed="'+!r.ended+'" aria-label="Agent '+r.agent+' permission"')).join('')}</div>
        <div class="cords">
          <svg width="100%" height="100%" preserveAspectRatio="none" viewBox="0 0 500 320" aria-hidden="true">
            <defs><filter id="shadow" x="-20%" y="-50%" width="150%" height="230%"><feDropShadow dx="0" dy="10" stdDeviation="6" flood-color="#130e03" flood-opacity=".45"/></filter></defs>
            ${['M28 80 C178 80 145 233 282 138 S385 80 472 80','M28 240 C153 240 127 59 275 177 S399 240 472 240'].map((d,i)=>`<g stroke-linecap="round" fill="none" filter="url(#shadow)">
              <path d="${d}" stroke="${i?'#0d3333':'#8b300e'}" stroke-width="19"/>
              <path d="${d}" stroke="${i?'#15736b':'#ff5417'}" stroke-width="16" transform="translate(0 -2)"/>
              <path d="${d}" stroke="${i?'#40a89a':'#ff945e'}" stroke-width="6" opacity=".85" transform="translate(0 -6)"/>
              <path d="${d}" stroke="black" stroke-opacity=".14" stroke-dasharray="1 3" stroke-width="17"/>
            </g>`).join('')}
          </svg>
          ${repeat(4,i=>`<i class="jack j${i}"></i>`)}
        </div>
        <div class="displays">${rows.map(r=>`<div class="meter ${r.color}"><small>CH.0${r.i+1} &nbsp; / &nbsp; ${r.ended?'OFF':'ON'}</small>
          <b>${r.result}</b><span>${readCount(r.reads)}<em> · </em><span>${r.release} released</span></span></div>`).join('')}</div>
      </div>
      <div class="base"><b>${icon('bucket',19)} BUCKET ALPHA</b><code>metadata.read</code><span></span>
        ${act('mid','Revoke A mid-read','action')}</div>
    </section>
  </div>`
}
function dossier(rows){
  const a=rows[report]
  const [heading,note]=a.result==='Denied'?['Stopped before storage.','The tool denied the request without calling the provider.']:a.result==='Withheld'?['One read. No release.','The tool read the region but withheld it from the worker.']:['Cleared for release.','The worker received the region field after both checks passed.']
  const entries=[
    ['00','Owner approval','Granted'],
    ...(a.t!==null?[[String(a.t).padStart(2,'0'),'Owner revocation','Recorded']]:[]),
    ['04','Invocation',a.reads?'Allowed':'Denied'],
    ['05','Provider call',a.reads?'1 read':'Skipped'],
    ['08','Release check',!a.reads?'Skipped':a.result]
  ].sort((a,b)=>+a[0]-Number(b[0]))
  return `<div class="paper"><header>${brand}<div class="row">${lab}${btnReset()}</div></header>
    <div class="spread">
      <div class="story">
        <div class="folio">Access review &nbsp; / &nbsp; Case 042</div>
        <h1>${heading}</h1>
        <p>${note} ${a.ended?'The owner revoked Agent '+a.agent+'’s assignment '+['before invocation','during the lookup','after release'][a.t<4?0:a.t<8?1:2]+'.':'The assignment remained active.'}</p>
        <div class="compare">
          ${rows.map(r=>act('report'+r.i,`${glyph(r.i)}<b>Agent ${r.agent}</b><span>${r.result}</span>${icon('arrow')}`,r.i===report?'chosen':'')).join('')}
        </div>
        <div class="row">${act('save',icon('list')+'Save record','action')}${act('change','Change timing '+icon('next'))}</div>
      </div>
      <div class="stack"><article class="receipt">
        <div class="tickethead">${logo}<b>Decision record</b><code>№ 04${a.i+2}</code></div>
        <div class="ticketmeta"><span>Agent ${a.agent}<br>${a.id}</span><span>bucket/alpha<br>metadata.read</span></div>
        <div class="entries">${entries.map(([s,k,v])=>`<div><time>14:32:${s}</time><span>${k}</span><b>${v}</b></div>`).join('')}</div>
        <div class="totals"><span>Provider reads <b>${a.reads}</b></span><span>Releases <b>${a.release}</b></span></div>
        <div class="seal"><span class="barcode"></span><b class="${a.color}">${a.result}</b></div>
      </article></div>
    </div></div>`
}
function render(){
  const focus=document.activeElement
  const key=focus.dataset.action
  const cls=focus.classList.contains('sat')?'.sat':''
  const rows=compare()
  document.body.className=concepts[view].toLowerCase()
  document.title=concepts[view]+' · Ephemeral Agents'
  main.innerHTML=[orbit,timeline,passes,relay,dossier][view](rows)
  drawArt()
  if(key)main.querySelector(cls+'[data-action="'+key+'"]')?.focus({preventScroll:true})
}
function go(){
  const route=location.hash.slice(1)||document.body.dataset.start
  view=Math.max(0,concepts.findIndex(c=>c.toLowerCase()===route))
  initialize()
  nav.innerHTML=concepts.map((c,i)=>`<a href="#${c.toLowerCase()}" ${i===view?'aria-current="page"':''}><span>0${i+1}</span>${c}</a>`).join('')
  dialog.close()
  render()
  main.scrollTop=0
  scrollTo(0,0)
}
function pause(){clearInterval(timer);timer=null}
function run(){
  if(timer){pause();render();return}
  if(frame===12)frame=0
  timer=setInterval(()=>{
    frame++
    if(frame>=12)pause()
    render()
  },420)
  render()
}
function seek(n){pause();frame=n;render()}
function save(){
  const record=compare()[report]
  const data={simulation:true,agent:record.agent,assignment:record.id,resource:'bucket/alpha',operation:'metadata.read',revokedAt:record.ended?keyTime(record.t):null,invocation:keyTime(4),reads:record.reads,releaseCheck:record.reads?keyTime(8):null,released:record.release,outcome:record.result}
  const file=document.createElement('a')
  file.href=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}))
  file.download='simulated-'+record.id+'.json'
  file.click()
  setTimeout(()=>URL.revokeObjectURL(file.href),2000)
}
document.addEventListener('click',e=>{
  const key=e.target.closest('[data-action]')?.dataset.action
  if(!key)return
  const n=Number(key.match(/\d+$/)?.[0])
  if(key==='play')return run()
  if(key==='save')return save()
  if(key==='change'){
    dialog.innerHTML=`<h2 id="caption">Revoke Agent A</h2><p>Compare three independent simulations. Agent B keeps its approval.</p>${picker()}${act('close','Cancel')}`
    dialog.showModal();return
  }
  if(key==='close'){dialog.close();return}
  if(key==='reset')initialize()
  if(key.startsWith('agent'))selected=n
  if(key.startsWith('report'))report=n
  if(key.startsWith('toggle')){
    timing[n]=timing[n]===null?2:null
    selected=n
    return seek(12)
  }
  if(key.startsWith('time')||key==='mid'){
    dialog.close();timing[0]=key==='mid'?6:n;report=0;return seek(12)
  }
  if(key==='flipAll')face=agents.map(()=>!face.every(Boolean))
  else if(key.startsWith('flip'))face[n]=!face[n]
  render()
  if(key.startsWith('flip')){
    const target=key==='flipAll'?'.pass':'.pass'+n
    if(!matchMedia('(prefers-reduced-motion: reduce)').matches)
      document.querySelectorAll(target).forEach(el=>el.animate([{transform:'rotateY(90deg)'},{transform:'rotateY(0)'}],{duration:290,easing:'ease-out'}))
  }
})
// Retain the native range element while dragging, including pointer capture.
document.addEventListener('input',e=>{
  const input=e.target
  if(input.type!=='range')return
  pause()
  if(input.id==='cut'){timing[0]=+input.value;frame=12}
  else frame=+input.value
  const temp=document.createElement('div')
  temp.innerHTML=(view===0?orbit:timeline)(compare())
  if(view===0){
    for(const selector of ['.flight','.s0','.s1','footer code','footer .play'])
      main.querySelector(selector).replaceWith(temp.querySelector(selector))
  }else{
    for(const selector of ['.picker','.transport','.outputs','.flag','.cursor','.track'])
      main.querySelector(selector).replaceWith(temp.querySelector(selector))
  }
})
window.addEventListener('hashchange',go)
window.addEventListener('keydown',e=>{
  if(!dialog.open&&/^[1-5]$/.test(e.key))location.hash=concepts[+e.key-1].toLowerCase()
})
go()
