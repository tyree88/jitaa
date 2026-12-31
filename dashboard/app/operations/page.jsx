'use client'

import { useEffect, useState } from 'react'
import {Button} from '../../ui/button'
import {Field} from '../../ui/field'
import { Icon, download } from '../../ui/icons'
import { useRun } from '../use-run'
import {useAlerts} from '../../features/approvals/use-alerts'
import {useFeeds} from '../../features/connections/use-feeds'
import {Research} from '../../features/investigations/research'
import {Workloads} from '../../features/investigations/workloads'
// Every style sheet of the page, in the order that decides which rule wins.
import '../../features/agents/gateway.css'
import '../../features/live-graph/network.css'
import './operations.css'
import '../../features/investigations/research.css'
import '../../features/connections/connections.css'
import '../../features/investigations/workloads.css'
import '../../features/overview/overview.css'
import '../../features/overview/switchboard.css'
import '../../features/history/activity.css'
import './dashboard.css'

const tools = ['Overview','Access map','Requests','Decisions','Assignments','Workers','Resources','Replay']
// The views of the workspace. They need no cluster and no model, so a deployed dashboard has them all.
const views = ['Access','Activity','Live graph','Connections']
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
      <Field label="Owner key" type="password" name="key" value={key} onChange={e=>setKey(e.target.value)} required autoComplete="off"/>
      <Field label="Workspace (optional)" type="text" name="workspace" value={workspace} onChange={e=>setWorkspace(e.target.value)} maxLength={64} autoComplete="off"/>
      {error && <p role="alert">{error}</p>}
      <div className="opButtons"><Button type="submit" kind="primary" disabled={pending || !key}>{pending ? 'Signing in…' : 'Sign in'}</Button></div>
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
  const [asked,setPanel] = useState({name:'Overview'})
  // The other panels need the cluster and the models of a developer's machine. A deployed dashboard has neither.
  const deployed = live.auth?.deployed
  const panel = deployed && !views.includes(asked.name) ? {name:views[0]} : asked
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
  useAlerts(feeds.sources,()=>choose('workloads',views[0]))
  useEffect(() => {
    function restore() {
      const query = new URLSearchParams(location.search)
      const name = [...tools,...views].find(item=>slug(item)===query.get('view'))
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
  const workspace = views.includes(panel.name)
  const mode = workspace ? 'workloads' : canSwitch && choice ? choice : current
  const session = !workspace && live.latest && mode !== current ? {...live, latest:undefined, events:[]} : live
  const brand = <div className="opBrand"><svg viewBox="0 0 32 32" fill="none" stroke="currentColor" strokeWidth="3.4" aria-hidden="true">
        <path d="M2 19 11 4h7L3 29m8 0L26 4m-7 25 10-17m-2 17 4-7"/>
      </svg><span>JITAA<small>Operations</small></span></div>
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
      <h3>Workspace</h3>
      <nav aria-label="Workspace">
        {views.map(name=><Button key={name} aria-current={panel.name===name?'location':undefined}
          onClick={()=>choose('workloads',name)} aria-label={name}><Icon name={name}/>{name}
            {name===views[0] && waiting>0 && <code aria-label="Gateway requests">{waiting}</code>}</Button>)}
        {!deployed && <Button disabled={!canSwitch && current!=='research'} aria-current={mode==='research'?'location':undefined}
          onClick={()=>choose('research')}><Icon name="Research"/>Project research</Button>}
      </nav>
      {!deployed && <><h3>Cluster</h3>
      <nav aria-label="Investigation tools">
        {tools.map(item=><Button key={item} aria-label={item}
          disabled={!canBrowse} aria-current={mode==='workloads' && panel.name===item?'location':undefined}
          onClick={()=>choose('workloads',item)}><Icon name={item}/>{item}
          {item==='Requests' && pending>0 && <code aria-label="Pending requests">{pending}</code>}
        </Button>)}
      </nav></>}
      {!workspace && waiting>0 && <button className="gwAlert" onClick={()=>choose('workloads',views[0])}>Review agent access ↗</button>}
      {!canSwitch && <small className="dbLock">Finish this task to start another.</small>}
      <div className="dbLinks">
        <code><Icon name="Workers"/>{live.error?'Host unavailable':live.run===undefined?'Connecting…':
          live.auth?.mode==='verified'?(live.auth.authenticated?live.auth.principal+' · '+live.auth.workspace:'Sign in required'):
          'Local evaluation · unverified loopback cookie'}</code>
        {live.auth?.mode==='verified' && live.auth.authenticated &&
          <Button type="button" onClick={live.logout}>Sign out</Button>}
      </div>
    </div>
  </aside>
  if (needsSignIn) return <div className="ops dbShell">{mast}<main className="opBody"><OwnerSignIn login={live.login} initialError={live.auth?.error}/></main></div>
  if (mode === 'workloads') return <Workloads {...{selection,select,graph,setGraph}} feeds={feeds} session={session} panel={panel} focus={(name,replace)=>choose('workloads',name,replace)} draft={draft} setDraft={setDraft} mast={mast} download={download}/>
  return <Research task={researchDraft} setTask={setResearchDraft} session={session} mast={mast} download={download}/>
}
