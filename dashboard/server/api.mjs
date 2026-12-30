import {createHmac, randomBytes} from 'node:crypto'
import {selectModel} from './gateway.mjs'
import {feeds,frame,openStream,revision,send} from './feeds.mjs'
import {loadPrincipals} from './principals.mjs'
import {samplePath,sampleTool} from './sample.mjs'
import { inventoryAgent, cardPath } from './inventory-agent.mjs'
import { configured, readSource } from './sources.mjs'
import { PodRun } from './research.mjs'
import { Recovery } from './recovery.mjs'
import { presets } from './examples.mjs'
import { Investigation } from './run.mjs'
import { CheckRequired, check, register } from './principles.mjs'

const LOCAL_TRUST_LIMIT = 'Local evaluation mode · loopback cookie only, unverified owner'
const UNAVAILABLE_MSG = 'Principal verifier unavailable. Existing grants were not revoked.'
const EXPIRED_MSG = 'Operator session expired. Existing grants were not revoked.'
const UNAUTHORIZED_MSG = 'Principal not authorized for this workspace. Existing grants were not revoked.'

function stream(run, response) {
  openStream(response)
  // A reconnect replays the bounded journal, in one write so the slow-tab limit of send() cannot cut it.
  // No command runs on a GET.
  response.write(run.events.map(frame).join(''))
  const end = () => response.end('data: [DONE]\n\n')
  if (run.phase === 'finished') return end()
  function listener(event) {
    send(response, event)
    if (event.phase !== 'finished') return
    run.listeners.delete(listener)
    end()
  }
  run.listeners.add(listener)
  response.once('close', () => run.listeners.delete(listener))
}

// One check at a time for the whole host process, however many listeners it serves.
let checking = false

export function playground(origin, createRun = () => new Investigation(), base='/play',feedFile,options={}) {
  // Set for a dashboard that a team reaches over the network: {internal: its own loopback address, secure: HTTPS}.
  const {deployed}=options
  const hub=base==='/ops'?feeds(feedFile,origin,deployed):null
  const attributes='; HttpOnly; SameSite=Strict'+(deployed?.secure?'; Secure':'')
  const verified=base==='/ops'&&(Boolean(deployed)||'verifier' in options||Boolean(options.requireVerifier)||Boolean(process.env.EA_OWNER_KEYS))
  const verifier=!verified?null:('verifier' in options?options.verifier:
    process.env.EA_OWNER_KEYS?loadPrincipals(process.env.EA_OWNER_KEYS):null)
  const sessionTtlMs=options.sessionTtlMs??3600_000
  const clock=options.clock??Date.now
  // Opaque within this host lifetime. Neither a cookie nor a principal goes to the pod.
  const referenceKey = randomBytes(32)
  const ownerReference = (sid, auth) => (verified ? 'verified-' : 'local-') +
    createHmac('sha256', referenceKey).update(JSON.stringify([sid, auth.principal, auth.workspace])).digest('hex').slice(0,32)
  const owners=new Map()
  const principals=new Map()
  const streams=new Map()
  const timers=new Map()
  // The local cluster and the local models belong to the machine of a developer.
  const agent = base==='/ops' && !deployed ? inventoryAgent(origin) : null
  const sessions = new Map()
  const catalogs = new Map()
  const syncing = new Map()
  const recoveries = new Map()
  function evict(token) {
    clearTimeout(timers.get(token))
    timers.delete(token)
    for (const res of streams.get(token) || []) res.end()
    streams.delete(token)
    sessions.get(token)?.expire()
    recoveries.get(token)?.close().catch(() => {})
    recoveries.delete(token)
    catalogs.delete(token)
    owners.delete(token)
    principals.delete(token)
    sessions.delete(token)
  }
  function pruneExpired() {
    const now = clock()
    for (const [token, info] of principals) if (now >= info.expiresAt) evict(token)
  }
  async function verifySession(sid) {
    if (!verified) {
      if (!sid || !sessions.has(sid)) return { ok: false, status: 403, body: {} }
      return { ok: true, owner: owners.get(sid), principal: null, workspace: null, workspaces: [] }
    }
    if (!sid || !sessions.has(sid) || !principals.has(sid)) {
      return { ok: false, status: 401, body: { mode: 'verified', authenticated: false,
        error: 'Sign in required. Existing grants were not revoked.', revoked: false } }
    }
    const info = principals.get(sid)
    if (clock() >= info.expiresAt) {
      evict(sid)
      return { ok: false, status: 401, body: { mode: 'verified', authenticated: false, error: EXPIRED_MSG, revoked: false } }
    }
    if (!verifier || typeof verifier.authorize !== 'function') {
      return { ok: false, status: 503, body: { mode: 'verified', authenticated: false, error: UNAVAILABLE_MSG, revoked: false } }
    }
    let allowed
    try {
      allowed = await verifier.authorize(info.principal, info.workspace)
    } catch {
      return { ok: false, status: 503, body: { mode: 'verified', authenticated: false, error: UNAVAILABLE_MSG, revoked: false } }
    }
    if (!allowed) {
      evict(sid)
      return { ok: false, status: 403, body: { mode: 'verified', authenticated: false, error: UNAUTHORIZED_MSG, revoked: false } }
    }
    return { ok: true, owner: owners.get(sid), ...info }
  }
  // An open stream sends no request, so its session is checked on a timer.
  function watch(sid, res) {
    if (!verified) return
    const timer = setInterval(async () => { if (!(await verifySession(sid)).ok) res.destroy() }, 15000)
    res.once('close', () => clearInterval(timer))
  }
  function readJson(req, limit, optional = false) {
    return new Promise((resolve, reject) => {
      let text = ''
      req.setEncoding('utf8')
      req.on('data', chunk => {
        text += chunk
        if (text.length > limit) reject({ status: 413 }) // This reply closes the connection.
      })
      req.on('end', () => {
        if (optional && !text) return resolve({})
        try { resolve(JSON.parse(text)) } catch { reject({ status: 400 }) }
      })
      req.on('error', () => reject({ status: 400 }))
    })
  }
  async function handle(req, res) {
    const reply = (status, body = {}) => {
      res.writeHead(status, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store',
        ...(status === 413 && { Connection: 'close' }) })
      res.end(JSON.stringify(body))
    }
    // The sample tool and its agents run on this host and do not go through the public address.
    const inside = deployed && [samplePath,'/ops/mcp'].includes(req.url) && req.headers.host === new URL(deployed.internal).host
    if (req.headers.host !== new URL(origin).host && !inside) return reply(403)
    if(hub && req.url==='/ops/mcp') return hub.mcp(req,res,reply)
    if(hub && req.url===samplePath) return sampleTool(req,res,reply)
    if(hub && req.url==='/ops/v1/traces') return hub.ingest(req,res,reply)
    if (agent && [cardPath,'/ops/a2a'].includes(req.url)) return agent.handle(req,reply)
    if (!req.url.startsWith(base+'/')) return reply(404)
    const path = req.url.slice(base.length)
    if (deployed && !['/session','/feeds'].includes(path)) return reply(404)
    if (base==='/ops' && !['/session','/feeds','/workloads','/research','/action','/sources'].includes(path) &&
        !path.startsWith('/events/')) return reply(404)
    // Worker keys and exporter bearer credentials cannot operate the private owner control boundary.
    if (base === '/ops' && req.headers.authorization) return reply(403, { error: 'Bearer credentials cannot perform owner actions' })
    const sid = req.headers.cookie?.match(/(?:^|; )ea=([a-f0-9-]+)/)?.[1]
    let run = sessions.get(sid)
    if(hub && path==='/feeds' && req.method==='GET'){
      const auth = await verifySession(sid)
      if(!auth.ok) return reply(auth.status, auth.body)
      const active = streams.get(sid) || new Set()
      streams.set(sid, active)
      active.add(res)
      res.once('close', () => { active.delete(res); if (!active.size) streams.delete(sid) })
      watch(sid, res)
      return hub.stream(auth.owner,res)
    }
    if (req.method === 'GET' && run && path === '/events/' + run.id) {
      if (verified) {
        const auth = await verifySession(sid)
        if (!auth.ok) return reply(auth.status, auth.body)
      }
      watch(sid, res)
      return stream(run, res)
    }
    if (req.method !== 'POST' || req.headers.origin !== origin ||
        req.headers['content-type'] !== 'application/json') return reply(403)
    if (path === '/session') {
      if (verified) {
        let input
        try { input = await readJson(req, 1024, true) } catch (err) { return reply(err.status || 400) }
        if (!input || typeof input !== 'object' || Array.isArray(input)) return reply(400)
        if (input.action === 'logout') {
          if (sid && sessions.has(sid)) evict(sid)
          res.setHeader('Set-Cookie', ['ea=; Path=' + base + attributes+'; Max-Age=0'])
          return reply(200, { mode: 'verified', authenticated: false })
        }
        if ('key' in input) {
          if (Object.keys(input).some(k => !['key', 'workspace'].includes(k))) return reply(400)
          if (!verifier || typeof verifier.authenticate !== 'function') {
            return reply(503, { mode: 'verified', authenticated: false, error: UNAVAILABLE_MSG, revoked: false })
          }
          let auth
          try {
            auth = await verifier.authenticate(input.key, input.workspace)
          } catch {
            return reply(503, { mode: 'verified', authenticated: false, error: UNAVAILABLE_MSG, revoked: false })
          }
          if (!auth) return reply(401, { mode: 'verified', authenticated: false, error: 'Invalid owner key' })
          if (auth.denied) return reply(403, { mode: 'verified', authenticated: false, error: 'Workspace not permitted for this principal' })
          if (sid && sessions.has(sid)) evict(sid)
          pruneExpired()
          if (sessions.size >= 32) return reply(503)
          const token = crypto.randomUUID()
          const expiresAt = clock() + sessionTtlMs
          sessions.set(token, null)
          owners.set(token, 'ws:' + auth.workspace)
          principals.set(token, { principal: auth.principal, workspace: auth.workspace, workspaces: auth.workspaces, expiresAt })
          res.setHeader('Set-Cookie', ['ea=' + token + '; Path=' + base + attributes])
          const timer = setTimeout(() => evict(token), sessionTtlMs)
          timer.unref()
          timers.set(token, timer)
          return reply(200, { run: null, mode: 'verified', authenticated: true,
            principal: auth.principal, workspace: auth.workspace, workspaces: auth.workspaces, ...(deployed && { deployed: true }) })
        }
        if (Object.keys(input).some(k => k !== 'workspace')) return reply(400)
        const auth = await verifySession(sid)
        if (!auth.ok) return reply(auth.status, { ...auth.body, ...(deployed && { deployed: true }) })
        if (input.workspace !== undefined && input.workspace !== auth.workspace) {
          let permitted
          try { permitted = await verifier.authorize(auth.principal, input.workspace) } catch {
            return reply(503, { mode: 'verified', authenticated: false, error: UNAVAILABLE_MSG, revoked: false })
          }
          if (!permitted) return reply(403, { mode: 'verified', authenticated: true, error: 'Workspace not permitted for this principal' })
          const { principal, workspaces, expiresAt } = principals.get(sid)
          evict(sid)
          const token = crypto.randomUUID()
          sessions.set(token, null)
          owners.set(token, 'ws:' + input.workspace)
          principals.set(token, { principal, workspace: input.workspace, workspaces, expiresAt })
          res.setHeader('Set-Cookie', ['ea=' + token + '; Path=' + base + attributes])
          const remaining = Math.max(1, expiresAt - clock())
          const timer = setTimeout(() => evict(token), remaining)
          timer.unref()
          timers.set(token, timer)
          return reply(200, { run: null, mode: 'verified', authenticated: true,
            principal, workspace: input.workspace, workspaces, ...(deployed && { deployed: true }) })
        }
        return reply(200, { run: run?.id ?? null, mode: 'verified', authenticated: true,
          principal: auth.principal, workspace: auth.workspace, workspaces: auth.workspaces, ...(deployed && { deployed: true }) })
      }
      if (sessions.has(sid)) return reply(200, { run: run?.id ?? null, ...(base === '/ops' && {
        mode: 'local', authenticated: true, principal: null, workspace: null, trustLimit: LOCAL_TRUST_LIMIT }) })
      if (sessions.size >= 32) return reply(503)
      const token = crypto.randomUUID()
      sessions.set(token, null)
      const cookies=['ea=' + token + '; Path=' + base + attributes]
      if(hub){
        const {owner,cookie}=hub.login(req)
        owners.set(token,owner)
        cookies.push(cookie)
      }
      res.setHeader('Set-Cookie',cookies)
      const timer = setTimeout(() => evict(token), sessionTtlMs)
      timer.unref()
      timers.set(token, timer)
      return reply(200, { run: null, ...(base === '/ops' && {
        mode: 'local', authenticated: true, principal: null, workspace: null, trustLimit: LOCAL_TRUST_LIMIT }) })
    }
    let input
    try {
      input = await readJson(req, ['/feeds','/research','/workloads'].includes(path) ? 4096 : 512)
    } catch (err) { return reply(err.status || 400) }
    // Permission can end while the body arrives, so the check follows it.
    const auth = await verifySession(sid)
    if (!auth.ok) return reply(auth.status, auth.body)
    // A second request may have replaced the run while the body was streaming.
    run = sessions.get(sid)
    if (run === undefined) return reply(verified ? 401 : 403)
    if(hub && path==='/feeds') return hub.command(auth.owner,input,reply,
      ()=>catalogs.get(sid)?.revision===revision('lab')?catalogs.get(sid):undefined,()=>!catalogs.has(sid)&&syncing.get(sid),{principal:auth.principal,verified})
    if (agent && path==='/sources') {
      if (!input || typeof input.source!=='string' || Object.keys(input).length!==1) return reply(400)
      if (input.source==='config') return reply(200,configured())
      if (!Object.hasOwn(configured(),input.source)) return reply(400)
      if (!configured()[input.source]) return reply(409)
      try {
        const snapshot=await readSource(input.source)
        if(!sessions.has(sid)) return reply(403)
        return reply(200,{...snapshot,observedAt:Date.now()})
      } catch { return reply(503) }
    }
    if (path === '/recovery') {
      if (typeof input?.action !== 'string' || Object.keys(input).length !== 1) return reply(400)
      if (!recoveries.has(sid)) recoveries.set(sid, new Recovery())
      const lab = recoveries.get(sid)
      if (input.action !== 'status' && !await lab.advance(input.action)) return reply(409)
      return reply(200, await lab.snapshot())
    }
    if (path === '/principles') {
      if (input?.action === 'list') return reply(200, { principles: register() })
      // The id selects a fixed command. The browser never supplies a command or a path.
      if (input?.action !== 'run' || !register().some(p => p.id === input.id)) return reply(400)
      if (checking) return reply(409)
      checking = true
      try {
        return reply(200, await check(input.id))
      } catch (error) {
        if (error instanceof CheckRequired) return reply(200, { required: true })
        throw error
      } finally {
        checking = false
      }
    }
    if (input?.run !== (run?.id ?? null)) return reply(409)
    if (path === '/research' || (path === '/workloads' && Object.hasOwn(input,'question'))) {
      if (run && run.phase !== 'finished') return reply(409)
      const diagnosis = path === '/workloads'
      const pinned = diagnosis && Object.hasOwn(input,'uid')
      if (typeof input.question !== 'string' || !input.question.trim() || input.question.length > 500 ||
          /[\u0000-\u0008\u000b-\u001f\ud800-\udfff]/u.test(input.question) ||
          Object.keys(input).some(k => !['run','question','modelId'].includes(k) && !(pinned && k==='uid'))) return reply(400)
      const target = pinned && catalogs.get(sid)?.items.find(item => item.uid===input.uid)
      if (pinned && (!target || target.kind==='Job')) return reply(409)
      let selection
      try{selection=await (options.selectModel ?? selectModel)(input.modelId)}catch{return reply(503)}
      if(!selection) return reply(422)
      if(sessions.get(sid)!==run) return reply(409)
      const fresh = new PodRun()
      sessions.set(sid, fresh)
      catalogs.delete(sid)
      const question = input.question.trim()
      fresh.begin({question,selection,...(diagnosis && {mode:'diagnose',ownerRef:ownerReference(sid,auth),focus:'both',...(target && {target})})})
      return reply(200, { run:fresh.id })
    }
    if (path === '/workloads') {
      if (Object.keys(input).length === 1 && agent) {
        const bound = revision('lab')
        const pending = agent.discover()
        syncing.set(sid,pending)
        try {
          const catalog = await pending
          if (sessions.get(sid) !== run || syncing.get(sid)!==pending) return reply(409)
          catalogs.set(sid, {items:catalog.items,context:catalog.context,observedAt:catalog.observedAt,revision:bound})
          return reply(200, catalog)
        } catch {
          if(syncing.get(sid)===pending) catalogs.delete(sid)
          return reply(503)
        } finally {
          if(syncing.get(sid)===pending) syncing.delete(sid)
        }
      }
      if (run && run.phase !== 'finished') return reply(409)
      if (Object.keys(input).length !== 4 || !['a','b','both'].includes(input.focus) ||
          !['watch','snapshot'].includes(input.mode) ||
          typeof input.uid !== 'string') return reply(400)
      // Resolve a prior session listing. Both agents rediscover the UID before requesting.
      const target = catalogs.get(sid)?.items.find(item => item.uid === input.uid)
      if (!target) return reply(409)
      const fresh = new PodRun()
      sessions.set(sid, fresh)
      catalogs.delete(sid)
      fresh.begin({target, mode:input.mode, focus:input.focus})
      return reply(200, {run:fresh.id})
    }
    if (path === '/start') {
      if (run && run.phase !== 'finished') return reply(409)
      const example = input.example === undefined ? 'storage' : input.example
      const providers = {
        storage: ['Synthetic', 'PostgreSQL', 'Qwen', 'QwenChanged'],
        release: ['Synthetic', 'Qwen'],
        order: ['Synthetic', 'Qwen'],
      }
      const provider = input.provider === undefined ? 'Synthetic' : input.provider
      if (typeof example !== 'string' || !Object.hasOwn(providers, example) ||
          !providers[example].includes(provider)) return reply(400)
      const preset = input.preset === undefined ? 'standard' : input.preset
      if (typeof preset !== 'string' || (preset !== 'standard' && !Object.hasOwn(presets[example] ?? {}, preset))) return reply(400)
      const fresh = createRun()
      sessions.set(sid, fresh)
      await fresh.begin({
        provider: provider === 'PostgreSQL' ? 'PostgreSQL' : 'Synthetic',
        live: provider.startsWith('Qwen'), north: provider === 'QwenChanged', example, preset,
      })
      return reply(200, { run: fresh.id })
    }
    if (path !== '/action' || !run) return reply(403)
    if (!input || typeof input !== 'object' || 'preset' in input || 'example' in input || 'provider' in input) return reply(400)
    if (run.example === 'workloads' && Object.keys(input).some(key => !['run','action','seq'].includes(key))) return reply(400)
    if (run.mode === 'diagnose' && ['applyA','applyB'].includes(input.action)) {
      // The request body may have stalled after the initial session check.
      const current = await verifySession(sid)
      if (!current.ok) return reply(current.status, current.body)
      if (sessions.get(sid) !== run || (verified && clock() >= current.expiresAt)) return reply(409)
      return reply(run.act(input.action, input.seq, ownerReference(sid,current)) ? 200 : 409)
    }
    const accepted = await run.act(input.action, input.seq)
    return reply(accepted ? 200 : 409)
  }
  return { handle, async close() {
    for (const timer of timers.values()) clearTimeout(timer)
    timers.clear()
    for (const set of streams.values()) for (const res of set) res.end()
    streams.clear()
    hub?.close()
    await Promise.all([...recoveries.values()].map(lab => lab.close()))
    await Promise.all([...sessions.values()].map(run => run?.expire()))
  } }
}
