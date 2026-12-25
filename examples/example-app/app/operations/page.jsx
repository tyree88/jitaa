'use client'

import { useEffect, useState } from 'react'
import {useFeeds} from './registry'
import { useRun } from '../use-run'
import './operations.css'
import Research from './research'
import Workloads from './workloads'

const icons = {
  'Live graph':'M2 12h4l3-9 5 18 3-9h5',
  Connections:'M3 7h6v6H3zM15 11h6v6h-6zM9 10h4V7h5v4M6 13v5h6v-4h3',
  'Access map':'M5 12h6m0 0 5-7m-5 7 5 7M1 10h4v4H1zM16 3h5v5h-5zM16 16h5v5h-5z',
  Requests:'M3 6h18v13H3zM3 12h5l2 3h4l2-3h5',
  Resources:'m12 3 10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5',
  Search:'M18 10a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0zm-2 6 6 6',
  menu:'M3 6h18M3 12h18M3 18h18', Investigations:'M3 18V7l6-4 6 4 6-4v14l-6 4-6-4-6 4zm6-15v14m6-10v14',
  Research:'M4 3h12l4 4v14H4zM8 10h8M8 14h8M8 18h5',
  Overview: 'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  Decisions: 'M2 12h5l3-8 4 16 3-8h5',
  Assignments: 'M12 2 3 6v6q1 7 9 10 8-3 9-10V6zM8 12l3 3 5-6',
  Workers: 'm12 2 9 5v10l-9 5-9-5V7zm-9 5 9 5 9-5m-9 5v10',
  Replay: 'M4 10a9 9 0 1 1 1 7M4 4v6h6m2-3v6l4 2',
  export: 'M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5',
  next: 'M9 5l7 7-7 7', back: 'M15 5l-7 7 7 7', close:'M5 5l14 14M5 19 19 5',
  open: 'M6 18 18 6M6 6h12v12', play:'M6 4v16l14-8Z',
}
function Icon({ name, size = 17 }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={icons[name]}/></svg>
}

function download(events) {
  const link = document.createElement('a')
  link.href = URL.createObjectURL(new Blob([JSON.stringify(events, null, 2)], { type:'application/json' }))
  link.download = 'run-' + events[0].run + '.json'
  link.click()
  setTimeout(() => URL.revokeObjectURL(link.href), 2000)
}

const tools = ['Overview','Access map','Requests','Decisions','Assignments','Workers','Resources','Replay']
const slug = name=>name.toLowerCase().replaceAll(' ','-')
// The page keeps its state in the address. The selection adds only IDs there, and never a name or a text.
function address(parts,selection) {
  const query = [...parts,...Object.entries(selection).map(([key,id])=>key+'='+id)].join('&')
  return '/operations'+(query && '?'+query)
}
function readSelection(query) {
  const id = key=>/^[\w-]{1,64}$/.test(query.get(key) || '') ? {[key]:query.get(key)} : {}
  return {...id('source'),...(query.get('source')==='run' && /^[ab]$/.test(query.get('agent')) && id('agent')),...id('call')}
}

function OwnerSignIn({login, initialError}) {
  const [key, setKey] = useState('')
  const [workspace, setWorkspace] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState(initialError || '')
  async function submit(e) {
    e.preventDefault()
    setPending(true)
    setError('')
    try {
      await login(key, workspace.trim() || undefined)
      setKey('')
    } catch (err) {
      setError(err.message || 'Sign in failed.')
    } finally {
      setPending(false)
    }
  }
  return <section className="ivBox" aria-label="Owner sign in">
    <h2>Owner sign in</h2>
    <p>Sign in with your workspace owner key. Keys are verified against stored hashes on the host and never saved in the browser.</p>
    <form onSubmit={submit}>
      <label>Owner key<input type="password" name="key" value={key} onChange={e=>setKey(e.target.value)} required autoComplete="off"/></label>
      <label>Workspace (optional)<input type="text" name="workspace" value={workspace} onChange={e=>setWorkspace(e.target.value)} maxLength={64} autoComplete="off"/></label>
      {error && <p role="alert">{error}</p>}
      <div className="opButtons"><button type="submit" className="opPrimary" disabled={pending || !key}>{pending ? 'Signing in…' : 'Sign in'}</button></div>
    </form>
  </section>
}

export default function Operations() {
  const live = useRun('/ops')
  const needsSignIn = live.auth?.mode === 'verified' && !live.auth.authenticated
  const feeds=useFeeds(live.run!==undefined && !needsSignIn)
  const waiting=feeds.sources.filter(s=>s.gateway && s.state==='Needs approval').length
  const [choice, setChoice] = useState(null)
  const [draft,setDraft] = useState({})
  const [researchDraft,setResearchDraft] = useState()
  const [panel,setPanel] = useState({name:'Overview'})
  const [menu,toggle] = useState(false)
  // One selection for every panel: {source} is an agent, which has one execution, or a connection. A call can narrow it.
  const [selection,setSelection] = useState({})
  const [graph,setGraph] = useState({query:'',kind:''})
  function select(next) {
    setSelection(next)
    const parts = location.search.slice(1).split('&').filter(part=>part && !/^(source|agent|call)=/.test(part))
    history.replaceState(null,'',address(parts,next))
  }
  function choose(mode, name='Overview', replace=false) {
    setChoice(mode)
    setPanel({name})
    toggle(false)
    const url = address(mode!=='workloads' ? [mode] : name==='Overview' ? [] : ['view='+slug(name)],selection)
    if (url!==location.pathname+location.search) history[replace?'replaceState':'pushState'](null,'',url)
    window.scrollTo(0,0)
  }
  useEffect(() => {
    function restore() {
      const query = new URLSearchParams(location.search)
      const name = [...tools,'Connections','Live graph'].find(item=>slug(item)===query.get('view'))
      setChoice(query.has('research')?'research':'workloads')
      setPanel({name:name || 'Overview'})
      setSelection(readSelection(query))
      toggle(false)
    }
    restore()
    window.addEventListener('popstate',restore)
    return ()=>window.removeEventListener('popstate',restore)
  }, [])
  const current = live.latest?.example==='research' ? 'research' : 'workloads'
  const canSwitch = !live.latest || live.latest.phase === 'finished'
  const workspace = ['Connections','Live graph'].includes(panel.name)
  const mode = workspace ? 'workloads' : canSwitch && choice ? choice : current
  const session = !workspace && live.latest && mode !== current ? {...live, latest:undefined, events:[]} : live
  const brand = <div className="opBrand"><svg viewBox="0 0 32 32" fill="none" stroke="currentColor" strokeWidth="3.4" aria-hidden="true">
        <path d="M2 19 11 4h7L3 29m8 0L26 4m-7 25 10-17m-2 17 4-7"/>
      </svg><span>Ephemeral Agents<small>Tempered Labs</small></span></div>
  const canBrowse = canSwitch || current==='workloads'
  const pending = live.latest?.example==='workloads' && live.latest.phase==='automatic' ?
    Object.values(live.latest.workers).filter(w=>w.permission==='Pending').length : 0
  function find() {
    toggle(false)
    const input = document.querySelector('main input[type=search]') || document.querySelector('main textarea')
    if (input) {
      input.focus()
      input.scrollIntoView({block:'center'})
    } else if (canBrowse) choose('workloads','Resources')
  }
  useEffect(()=>{
    function keys(e) {
      if ((e.metaKey||e.ctrlKey) && e.key.toLowerCase()==='k') {
        e.preventDefault()
        find()
      }
      if (e.key==='Escape') toggle(false)
    }
    window.addEventListener('keydown',keys)
    return ()=>window.removeEventListener('keydown',keys)
  },[canBrowse])
  const mast = <aside className="dbSide" data-open={menu}>
    <div className="dbBrand">{brand}
      <button className="dbMenu" aria-label="Navigation" aria-expanded={menu} onClick={()=>toggle(!menu)}><Icon name={menu?'close':'menu'}/></button>
    </div>
    <div className="dbNav">
      <button className="dbFind" onClick={find}><Icon name="Search"/>Find<kbd>⌘ K</kbd></button>
      <h3>Cluster</h3>
      <nav aria-label="Investigation tools">
        {tools.map(item=><button key={item} aria-label={item}
          disabled={!canBrowse} aria-current={mode==='workloads' && panel.name===item?'location':undefined}
          onClick={()=>choose('workloads',item)}><Icon name={item}/>{item}
          {item==='Requests' && pending>0 && <code aria-label="Pending requests">{pending}</code>}
        </button>)}
      </nav>
      <h3>Workspace</h3>
      <nav aria-label="Workspace">
        {['Live graph','Connections'].map(name=><button key={name} aria-current={panel.name===name?'location':undefined}
          onClick={()=>choose('workloads',name)} aria-label={name}><Icon name={name}/>{name}
            {name==='Live graph' && waiting>0 && <code aria-label="Gateway requests">{waiting}</code>}</button>)}
        <button disabled={!canSwitch && current!=='research'} aria-current={mode==='research'?'location':undefined}
          onClick={()=>choose('research')}><Icon name="Research"/>Project research</button>
      </nav>
      {!workspace && waiting>0 && <button className="gwAlert" onClick={()=>choose('workloads','Live graph')}>Review agent access ↗</button>}
      {!canSwitch && <small className="dbLock">Finish this task to start another.</small>}
      <div className="dbLinks">
        <code><Icon name="Workers"/>{live.error?'Host unavailable':live.run===undefined?'Connecting…':
          live.auth?.mode==='verified'?(live.auth.authenticated?live.auth.principal+' · '+live.auth.workspace:'Sign in required'):
          'Local evaluation · unverified loopback cookie'}</code>
        {live.auth?.mode==='verified' && live.auth.authenticated &&
          <button type="button" onClick={live.logout}>Sign out</button>}
      </div>
    </div>
  </aside>
  if (needsSignIn) return <div className="ops dbShell">{mast}<main className="opBody"><OwnerSignIn login={live.login} initialError={live.auth?.error}/></main></div>
  if (mode === 'workloads') return <Workloads {...{selection,select,graph,setGraph}} feeds={feeds} session={session} panel={panel} focus={(name,replace)=>choose('workloads',name,replace)} draft={draft} setDraft={setDraft} mast={mast} download={download}/>
  return <Research task={researchDraft} setTask={setResearchDraft} session={session} mast={mast} download={download}/>
}
