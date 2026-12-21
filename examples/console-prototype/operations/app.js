Object.assign(strokes,{
  grid:'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  trace:'M2 12h5l3-8 4 16 3-8h5', search:'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0m-2 5 6 6',
  download:'M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5', menu:'M4 6h16M4 12h16M4 18h16',
  down:'m6 9 6 6 6-6', copy:'M9 9h12v12H9zM5 15H3V3h12v2',
  cube:'m12 2 9 5v10l-9 5-9-5V7zm-9 5 9 5 9-5m-9 5v10',
  back:'m14 6-6 6 6 6', tune:'M3 7h5m4 0h9M3 17h10m4 0h4M8 5h4v4H8zM13 15h4v4h-4z',
  folder:'M3 5h7l2 2h9v12H3z', rows:'M4 5h16M4 12h16M4 19h16',
  sun:'M16 12a4 4 0 1 1-8 0 4 4 0 1 1 8 0M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1 1m12 12 1 1M5 19l1-1M18 6l1-1'
})
const $=s=>document.querySelector(s)
const work=$('#work'),modal=$('dialog'),rows=capture.rows
const outcomes=['Released','Denied','Withheld']
const agents=[...new Set(rows.map(r=>r.worker))]
const titles=['Inventory agent','Residency agent','Backup monitor','Policy auditor']
const pages={overview:['Overview','grid'],requests:['Requests','trace'],assignments:['Assignments','shield'],workers:['Workers','cube'],replay:['Replay lab','play']}
const path=()=>Object.hasOwn(pages,location.hash.slice(1))?location.hash.slice(1):'overview'
const title=w=>titles[agents.indexOf(w)]
const time=(t,ms=false)=>new Date(Math.round(t*1000)).toISOString().slice(11,ms?23:19)
const tally=(xs,o)=>xs.filter(r=>r.outcome===o).length
const num=(n,label)=>n+' '+label+(n===1?'':'s')
const button=(action,html,cl='',attrs='')=>`<button data-act="${action}" class="${cl}" ${attrs}>${html}</button>`
const symbol=(key,label,shape=key)=>button(key,icon(shape,16),'square',`aria-label="${label}" title="${label}"`)
const badge=o=>`<span class="badge ${o}">${icon(({Denied:'stop',Withheld:'shield',Released:'check'})[o],14)}${o}</span>`
const logo=`<svg viewBox="0 0 32 32" fill="none" stroke="currentColor" stroke-width="3.5"><path d="M2 19 11 4h7L3 29m8 0L26 4m-7 25 10-17m-2 17 4-7"/></svg>`
function mark(w){
  const i=agents.indexOf(w)
  return `<span class="mark m${i}"><svg viewBox="-16 -16 32 32" fill="none" stroke="currentColor" stroke-width="2.3">${Array.from({length:[3,4,3,6][i]},(_,k)=>`<g transform="rotate(${[60,90,120,60][i]*k})">${['<ellipse rx="5.2" ry="13.5"/>','<path d="M0-14v7l7 7h7"/>','<rect width="12" height="12" rx="4" x="-6" y="-13"/>','<path d="M0-14v14l7-7"/>'][i]}</g>`).join('')}</svg></span>`
}
let filter={},q='',page=0,chosen='during',highlight='',chart='flow'
const end=rows[0].events.at(-1).time
const match=r=>[r.id,r.key,r.assignment,r.worker,title(r.worker),r.resource,r.outcome,r.events.at(-1).reason,'metadata.read'].join(' ').toLowerCase().includes(q.toLowerCase())
function visible(){
  return rows.filter(r=>match(r)&&Object.entries(filter).every(([k,v])=>!v||(k==='period'?end-r.at<+v*60:r[k]===v)))
}
function clear(){filter={};page=0;q='';highlight=''}
function layout(){
  $('#notice').textContent=''
  const p=path()
  document.title=pages[p][0]+' · Ephemeral Agents'
  $('aside').innerHTML=`<div class="brand">${logo}Ephemeral Agents</div>
    ${button('search',icon('search')+'Find request <kbd>⌘ K</kbd>','find')}
    <small>Workspace</small>
    <nav>${Object.entries(pages).map(([k,[text,sym]])=>`<a href="#${k}" ${k===p?'aria-current="page"':''}>${icon(sym)}${text}${k==='requests'?'<em>'+rows.length+'</em>':''}</a>`).join('')}</nav>
    <small>Resources</small>
    ${['alpha','beta'].map(r=>button('bucket:'+r,icon('bucket')+'bucket/'+r,'resource '+(r===filter.resource?'here':''))).join('')}
    <footer>${button('about',icon('info')+'About this capture','about')}<div class="profile"><b>OP</b><div>Operator<span>Local workspace</span></div></div></footer>`
  $('header').innerHTML=`${symbol('menu','Navigation')}<span class="crumb">${icon('folder',16)} Storage review ${icon('next',14)}</span>${pages[p][0]}<div class="spacer"></div>${button('about','<i></i> Local capture','source')}${symbol('theme','Switch theme','sun')}`
  if(p==='overview'||p==='requests')activity()
  else if(p==='replay')lab()
  else directory(p)
}
function select(key,label,values){
  return `<label class="select">${icon(key==='period'?'clock':'tune',15)}<select aria-label="${label}" data-field="${key}"><option value="">${label}</option>${values.map(v=>`<option value="${v}" ${v===filter[key]?'selected':''}>${key==='worker'?title(v):key==='period'?'Last '+v+' min':v}</option>`).join('')}</select>${icon('down',13)}</label>`
}
const exportBtn=()=>button('export',icon('download',15)+'Export','btn')
function activity(){
  $('#notice').textContent=''
  const all=visible(), overview=path()==='overview',dirty=Object.values(filter).some(Boolean)||q
  const summary=overview?'Access overview':'Request log'
  work.innerHTML=`<div class="title"><h1>${summary}</h1><div class="actions">${select('period','Full capture',['5','15'])}${exportBtn()}</div></div>
  ${overview?`<section class="flowcard">
    <div class="charttop"><div><h2>Request flow</h2><span>${num(all.length,'request')} <b>·</b> ${num(all.reduce((n,r)=>n+r.reads,0),'provider read')}</span></div>
      <div class="switch">${button('flow',icon('map',15)+'Paths',chart==='flow'?'active':'')}${button('bars',icon('trace',15)+'Volume',chart==='bars'?'active':'')}</div>
    </div>
    ${chart==='flow'?flow(all):bars(all)}
  </section>`:''}
  <div class="listhead"><h2>${overview?'Recent requests':'All requests'} <em>${all.length}</em></h2>
  <div class="actions">${dirty?button('clear','Clear filters','quiet'):''}${symbol('search','Search requests')}${select('worker','All workers',agents)}${select('outcome','All outcomes',outcomes)}</div></div>
  <div id="chips"></div><div class="table"><div class="tr head"><span>Time (UTC)</span><span>Worker</span><span>Resource</span><span>Assignment</span><span>Reads</span><span>Outcome</span></div>
    ${all.slice(page*8,page*8+8).map(r=>button('trace:'+r.id,`<time>${time(r.at,true)}</time><span class="worker">${mark(r.worker)}${title(r.worker)}</span><code>bucket/${r.resource}</code><code>${r.key}</code><span>${r.reads}</span>${badge(r.outcome)}${icon('next',15)}`,'tr data','data-row="'+r.id+'"')).join('')||`<div class="empty">No requests match. ${button('clear','Clear filters','quiet')}</div>`}
    ${all.length?`<div class="foot">${page*8+1}–${Math.min(all.length,page*8+8)} of ${all.length}<div class="spacer"></div>${button('prev',icon('back'),'square','aria-label="Previous page" '+(!page?'disabled':''))}${button('next',icon('next'),'square','aria-label="Next page" '+((page+1)*8>=all.length?'disabled':''))}</div>`:''}</div>`
  for(const [field,word] of [['query',q],['resource',filter.resource],['key',filter.key]]){
    if(!word)continue
    const chip=document.createElement('button')
    chip.textContent=word+'  ×';chip.dataset.act=field==='query'?'query':'remove:'+field
    $('#chips').append(chip)
  }
}
// Each strand is a captured request. Shared coordinates keep worker and outcome positions stable.
function flow(xs){
  const flowButton=(key,v,start,n,end)=>button('filter:'+key+':'+v,start+'<span>'+end+'</span><b>'+n+'</b>',
    'port '+v+(filter[key]===v?' chosen':''),`aria-pressed="${filter[key]===v}" data-port="${v}"`)
  const threads=xs.map(r=>{
    const a=agents.indexOf(r.worker),b=outcomes.indexOf(r.outcome)
    const source=xs.filter(x=>x.worker===r.worker).sort((x,y)=>outcomes.indexOf(x.outcome)-outcomes.indexOf(y.outcome))
    const dest=xs.filter(x=>x.outcome===r.outcome).sort((x,y)=>agents.indexOf(x.worker)-agents.indexOf(y.worker))
    const sy=30+60*a+(source.indexOf(r)-(source.length-1)/2)*1.36
    const ey=40+80*b+(dest.indexOf(r)-(dest.length-1)/2)*Math.min(1.6,34/dest.length)
    const f=(parseInt(r.id.slice(-4),16)%100)/100
    const x=238+f*54
    return `<path data-worker="${r.worker}" data-out="${r.outcome}" data-act="trace:${r.id}" data-id="${r.id}" d="M0 ${sy} C${x} ${sy} ${600-x} ${ey} 600 ${ey}" stroke="url(#g${b})"/>`
  }).join('')
  return `<div class="flow"><div class="ports">${agents.map(w=>flowButton('worker',w,mark(w),xs.filter(r=>r.worker===w).length,title(w))).join('')}</div>
    <svg viewBox="0 0 600 240" preserveAspectRatio="none" class="strands" aria-hidden="true"><defs>
    ${outcomes.map((o,i)=>`<linearGradient id="g${i}" class="${o}"><stop stop-color="var(--start)"/><stop offset=".72" stop-color="currentColor"/><stop offset="1" stop-color="currentColor"/></linearGradient>`).join('')}</defs>${threads}</svg>
    <div class="ports">${outcomes.map(o=>flowButton('outcome',o,icon(o==='Denied'?'stop':o==='Released'?'check':'shield',17),tally(xs,o),o)).join('')}</div></div>`
}
function bars(xs){
  const start=rows.at(-1).start
  const groups=Array.from({length:30},(_,i)=>xs.filter(r=>Math.floor((r.at-start)/60)===i))
  const peak=Math.max(1,...groups.map(g=>g.length))
  return `<div class="volume">${groups.map((g,i)=>`<div title="${time(start+60*i)} · ${num(g.length,'request')}">${outcomes.map(o=>`<i class="${o}" style="height:${tally(g,o)*90/peak}%"></i>`).join('')}${i%5===0?'<time>'+time(start+60*i).slice(0,5)+'</time>':''}</div>`).join('')}</div><div class="legend">${outcomes.map(o=>badge(o)).join('')}</div>`
}
function directory(p){
  const people=p==='workers'
  const ids=people?agents:[...new Set(rows.map(r=>r.key))]
  const body=ids.map(id=>{
    const group=rows.filter(r=>people?r.worker===id:r.key===id),r=group[0]
    const status=group.some(x=>x.events.some(e=>e.phase==='cancelled'))?'Revoked':r.deadline<=end?'Expired':'Active'
    return button('scope:'+(people?'worker:':'key:')+id,`<span class="worker">${mark(r.worker)}${title(r.worker)}</span><code>${id}</code><span>${people?num(new Set(group.map(x=>x.key)).size,'assignment'):'bucket/'+r.approved}</span>
      <span>${people?num(group.length,'request'):time(r.deadline)}</span><span>${people?num(tally(group,'Released'),'release'):status}</span>${icon('next')}`,'directory data')
  }).join('')
  work.innerHTML=`<h1>${pages[p][0]}</h1><p>${people?'Each worker ran in its own local process. Choose one to review its requests.':'Assignment state at '+time(end,true)+' UTC. Select a row to review its requests.'}</p>
    <section class="table"><div class="directory head"><span>Worker</span>${(people?['Alias','Scope','Volume','Results']:['Assignment','Resource','Deadline (UTC)','Status']).map(t=>'<span>'+t+'</span>').join('')}</div>${body}</section>`
}
function reason(r){
  if(r.outcome==='Withheld')return 'The owner revoked access after storage was read. The tool withheld the region at the release check.'
  if(r.outcome==='Released')return 'Both checks passed. The worker received the region field.'+(r.events.at(-1).phase==='cancelled'?' Later revocation did not recall it.':'')
  if(r.approved!==r.resource)return 'The assignment covered bucket/'+r.approved+'. The request targeted bucket/'+r.resource+', so the tool denied it before storage.'
  return 'The assignment '+(r.events.at(-1).reason==='expired'?'expired':'was revoked')+' before invocation. No provider call was made.'
}
function sequence(r){
  const list=[...r.events]
  if(r.reads)list.push({phase:'provider',time:r.providerAt,reason:'1 read'})
  list.sort((a,b)=>a.time-b.time)
  return `<ol>${list.map(e=>`<li><time>${time(e.time,true)}</time><i class="${e.decision==='deny'?'Denied':e.phase==='cancelled'?'Withheld':'Released'}"></i><span>${({invoke:'Invocation',provider:'Provider call',release:'Release check',cancelled:'Owner revoked access'})[e.phase]}</span><small>${e.phase==='cancelled'?'Confirmed':e.phase==='provider'?'1 read':e.decision==='allow'?'Allowed':'Denied'}</small></li>`).join('')}</ol>`
}
function lab(target=work){
  const [a,b]=capture.cases[chosen]
  target.innerHTML=`<div class="title"><h1>Replay lab</h1>${button('savePair',icon('download')+'Export pair','btn')}</div>
    <p>Compare separate runs of the same alpha read. Only the inventory assignment is revoked.</p>
    <section class="flowcard compare"><h2>When does the owner revoke access?</h2>
    <div class="axis"><div class="line ${chosen}"></div><b>Invocation</b><b>Provider</b><b>Release</b><div class="needle ${chosen}">Revoked</div>
    <input type="range" min="0" max="2" value="${['before','during','after'].indexOf(chosen)}" aria-label="Revocation timing" aria-valuetext="${chosen}"></div>
    <div class="steps">${['before','during','after'].map((key,i)=>button('when:'+key,['Before invocation','During lookup','After release'][i],chosen===key?'chosen':'')).join('')}</div></section>
    <div class="pair">${[a,b].map(r=>`<section class="compare flowcard"><div class="split"><span class="worker">${mark(r.worker)}${title(r.worker)}</span>${badge(r.outcome)}</div><h2>${num(r.reads,'read')} · ${num(+(r.outcome==='Released'),'release')}</h2><p>${reason(r)}</p>${sequence(r)}</section>`).join('')}</div>
    <p class="muted">These are recorded local runs with synthetic timestamps. Each run uses fresh approvals. The original capture stays unchanged.</p>`
}
function show(title,html,cls=''){
  modal.className=cls
  modal.innerHTML=`<div class="dialoghead"><h2 id="caption">${title}</h2>${symbol('close','Close')}</div>${html}`
  modal.setAttribute('aria-labelledby','caption')
  if(!modal.open)modal.showModal()
}
function trace(id){
  $('#notice').textContent=''
  const r=rows.find(r=>r.id===id)
  highlight=id
  show('Request details',`<div class="split"><span class="worker">${mark(r.worker)}${title(r.worker)}</span>${badge(r.outcome)}</div>
  <p>${reason(r)}</p>
  <section class="properties">${[['Request',r.id],['Assignment',r.key],['Owner','operator'],['Worker / recipient',r.worker],['Operation','metadata.read'],['Requested','bucket/'+r.resource],['Approved','bucket/'+r.approved],['Deadline',time(r.deadline)+' UTC']].map(([k,v])=>`<div>${k}<code>${v}</code></div>`).join('')}</section>
  <h3>Decision sequence</h3>${sequence(r)}
  ${r.worker==='worker-a'&&r.outcome==='Withheld'?button('compare',icon('play',15)+'Compare revocation timing '+icon('arrow',15),'compareLink'):''}
  <details><summary>Capture record</summary><pre></pre></details>
  <div class="actions">${button('exportOne',icon('download')+'Save JSON','btn')}${button('scope:key:'+r.key,'Related requests '+icon('arrow'),'btn primary')}</div>`,'drawer')
  $('pre').textContent=JSON.stringify(r,null,2)
  accent('id',r.id)
}
function accent(attr,value){
  document.querySelectorAll('.strands path').forEach(el=>{
    el.classList.toggle('dim',!!value&&el.dataset[attr]!==value)
    el.classList.toggle('lit',!!value&&el.dataset[attr]===value)
  })
}
function save(records,kind){
  const payload={source:'Local Python host',fixture:'Synthetic resources and clock',kind,records}
  const a=document.createElement('a')
  a.href=URL.createObjectURL(new Blob([JSON.stringify(payload,null,2)],{type:'application/json'}))
  a.download='ephemeral-'+kind+'.json';a.click()
  setTimeout(()=>URL.revokeObjectURL(a.href),2000)
}
function search(){
  show('Find a request','<input id="term" type="search" placeholder="Worker, resource, ID or outcome" aria-label="Search capture"><p>Press Enter to apply your search across the full capture.</p><div id="matches"></div>')
  $('#term').value=q
  $('#term').focus()
  suggestions()
}
function suggestions(){
  const prior=q
  q=$('#term').value.trim()
  $('#matches').innerHTML=rows.filter(match).slice(0,6).map(r=>button('trace:'+r.id,mark(r.worker)+title(r.worker)+'<time>'+time(r.at)+'</time>'+badge(r.outcome))).join('')||'No matching requests.'
  q=prior
}
function scope(k,v){
  clear();filter[k]=v
  if(path()==='requests'){layout();scrollTo(0,0)}
  else location.hash='requests'
}
document.addEventListener('click',e=>{
  const el=e.target.closest('[data-act]')
  if(!el){
    if(e.target.closest('nav a')){
      document.body.classList.remove('expanded')
      clear()
      if(e.target.closest('nav a').hash==='#'+path())layout()
    }
    return
  }
  const [action,k,v]=el.dataset.act.split(':')
  switch(action){
    case 'menu':document.body.classList.toggle('expanded');break
    case 'theme':document.body.classList.toggle('light');break
    case 'about':show('About this capture','<p>Four local worker processes made 96 metadata requests through the Python authorization tool. This snapshot uses synthetic storage and a scripted clock from 14:10 to 14:39 UTC. Worker names are display labels.</p><p>Each path connects one worker to the outcome of one request. Select a worker or outcome to filter the log. Replay lab compares separate recordings. The browser cannot change permissions.</p>');break
    case 'compare':modal.close();chosen='during';location.hash='replay';break
    case 'close':modal.close();break
    case 'search':search();break
    case 'trace':trace(k);break
    case 'scope':modal.close();scope(k,v);break
    case 'bucket':scope('resource',k);break
    case 'export':save(visible(),'requests');break
    case 'exportOne':save([rows.find(r=>r.id===highlight)],'decision');break
    case 'savePair':save(capture.cases[chosen],'replay-'+chosen);break
    case 'when':chosen=k;lab();$('[data-act="when:'+k+'"]').focus({preventScroll:true});break
    case 'bars':case 'flow':chart=action;activity();break
    case 'next':case 'prev':page+=action==='next'?1:-1;activity();$('.listhead').scrollIntoView({block:'start'});break
    case 'clear':clear();layout();break
    case 'query':q='';page=0;activity();break
    case 'remove':delete filter[k];page=0;layout();break
    case 'filter':filter[k]=filter[k]===v?'':v;page=0;activity();break
  }
  if(action!=='menu')document.body.classList.remove('expanded')
})
document.addEventListener('change',e=>{
  const field=e.target.dataset.field
  if(field){filter[field]=e.target.value;page=0;activity();$('[data-field="'+field+'"]').focus({preventScroll:true})}
})
document.addEventListener('input',e=>{
  if(e.target.id==='term')suggestions()
  if(e.target.type==='range'){
    chosen=['before','during','after'][+e.target.value]
    const input=e.target
    const temp=document.createElement('div')
    lab(temp)
    input.setAttribute('aria-valuetext',chosen)
    for(const part of ['.pair','.needle','.line','.steps']) $(part).replaceWith(temp.querySelector(part))
  }
})
document.addEventListener('keydown',e=>{
  if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==='k'){e.preventDefault();if(!modal.open)search()}
  if(e.key==='Enter'&&e.target.id==='term'){
    clear();q=e.target.value.trim();modal.close()
    if(path()==='requests'){layout();scrollTo(0,0)}else location.hash='requests'
  }
  if(e.key==='Escape')document.body.classList.remove('expanded')
})
work.addEventListener('pointerover',e=>{
  const el=e.target.closest('[data-port],[data-row],[data-id]')
  if(!el||modal.open)return
  if(el.dataset.id){
    const r=rows.find(x=>x.id===el.dataset.id)
    const hint=$('#notice')
    hint.textContent=title(r.worker)+' · '+time(r.at,true)+' · '+r.outcome
    hint.style.left=Math.max(8,Math.min(innerWidth-320,e.clientX+15))+'px'
    hint.style.top=e.clientY+17+'px'
  }
  const port=el.dataset.port
  accent(port?(port.startsWith('worker')?'worker':'out'):'id',port||el.dataset.row||el.dataset.id)
})
work.addEventListener('pointerout',e=>{
  const el=e.target.closest('[data-port],[data-row],[data-id]')
  if(el&&!el.contains(e.relatedTarget)){
    $('#notice').textContent=''
    if(!modal.open)accent()
  }
})
modal.addEventListener('close',()=>accent())
modal.addEventListener('click',e=>{if(e.target===modal&&e.clientX<modal.getBoundingClientRect().left)modal.close()})
window.addEventListener('hashchange',()=>{modal.close();document.body.classList.remove('expanded');page=0;layout();scrollTo(0,0)})
layout()
