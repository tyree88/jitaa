import {evaluation} from './evaluation.mjs'
import {selectModel} from './gateway.mjs'
import {feeds} from './feeds.mjs'
import { inventoryAgent, cardPath } from './inventory-agent.mjs'
import { configured, readSource } from './sources.mjs'
import { PodRun } from './research.mjs'
import { Recovery } from './recovery.mjs'
import { createUIMessageStream, pipeUIMessageStreamToResponse } from 'ai'
import { presets } from './examples.mjs'
import { Investigation } from './run.mjs'
import { CheckRequired, check, register } from './principles.mjs'

function stream(run, response) {
  const stream = createUIMessageStream({
    async execute({ writer }) {
      const send = data => writer.write({ type: 'data-event', data })
      // A reconnect replays the bounded journal. No command runs on a GET.
      run.events.forEach(send)
      if (run.phase === 'finished') return
      await new Promise(resolve => {
        function done() {
          run.listeners.delete(listener)
          response.off('close', done)
          resolve()
        }
        function listener(event) {
          send(event)
          if (event.phase === 'finished') done()
        }
        run.listeners.add(listener)
        response.once('close', done)
      })
    },
  })
  pipeUIMessageStreamToResponse({ response, stream, headers: { 'Cache-Control': 'no-store' } })
}

// One check at a time for the whole host process, however many listeners it serves.
let checking = false

export function playground(origin, createRun = () => new Investigation(), base='/play',feedFile) {
  const hub=base==='/ops'?feeds(feedFile,origin):null
  const owners=new Map()
  const agent = base==='/ops' ? inventoryAgent(origin) : null
  const sessions = new Map()
  const catalogs = new Map()
  const syncing = new Map()
  const recoveries = new Map()
  async function handle(req, res) {
    const reply = (status, body = {}) => {
      res.writeHead(status, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' })
      res.end(JSON.stringify(body))
    }
    if (req.headers.host !== new URL(origin).host) return reply(403)
    if(hub && req.url==='/ops/mcp') return hub.mcp(req,res,reply)
    if(hub && req.url==='/ops/v1/traces') return hub.ingest(req,res,reply)
    if (agent && [cardPath,'/ops/a2a'].includes(req.url)) return agent.handle(req,reply)
    if (!req.url.startsWith(base+'/')) return reply(404)
    const path = req.url.slice(base.length)
    if (base==='/ops' && !['/session','/feeds','/workloads','/research','/action','/sources','/evaluation'].includes(path) &&
        !path.startsWith('/events/')) return reply(404)
    const sid = req.headers.cookie?.match(/(?:^|; )ea=([a-f0-9-]+)/)?.[1]
    let run = sessions.get(sid)
    if(hub && path==='/feeds' && req.method==='GET'){
      if(!owners.has(sid)) return reply(403)
      return hub.stream(owners.get(sid),res)
    }
    if (req.method === 'GET' && run && path === '/events/' + run.id) {
      return stream(run, res)
    }
    if (req.method !== 'POST' || req.headers.origin !== origin ||
        req.headers['content-type'] !== 'application/json') return reply(403)
    if (path === '/session') {
      if (sessions.has(sid)) return reply(200, { run: run?.id ?? null })
      if (sessions.size >= 32) return reply(503)
      const token = crypto.randomUUID()
      sessions.set(token, null)
      const cookies=['ea=' + token + '; Path=' + base + '; HttpOnly; SameSite=Strict']
      if(hub){
        const {owner,cookie}=hub.login(req)
        owners.set(token,owner)
        cookies.push(cookie)
      }
      res.setHeader('Set-Cookie',cookies)
      const timer = setTimeout(() => {
        sessions.get(token)?.expire()
        recoveries.get(token)?.close().catch(() => {})
        recoveries.delete(token)
        catalogs.delete(token)
        owners.delete(token)
        sessions.delete(token)
      }, 3600_000)
      timer.unref()
      return reply(200, { run: null })
    }
    if (!sessions.has(sid)) return reply(403)
    let text = ''
    req.setEncoding('utf8')
    for await (const chunk of req) {
      text += chunk
      if (text.length > (['/feeds','/research','/workloads'].includes(path) ? 4096 : 512)) return reply(413)
    }
    let input
    try { input = JSON.parse(text) } catch { return reply(400) }
    // A second request may have replaced the run while the body was streaming.
    run = sessions.get(sid)
    if (run === undefined) return reply(403)
    if(hub && path==='/evaluation'){
      if(!input || Object.keys(input).length) return reply(400)
      try{return reply(200,await evaluation())}catch{return reply(503)}
    }
    if(hub && path==='/feeds') return hub.command(owners.get(sid),input,reply,
      ()=>catalogs.get(sid),()=>!catalogs.has(sid)&&syncing.get(sid))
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
      try{selection=await selectModel(input.modelId)}catch{return reply(503)}
      if(!selection) return reply(422)
      if(sessions.get(sid)!==run) return reply(409)
      const fresh = new PodRun()
      sessions.set(sid, fresh)
      catalogs.delete(sid)
      const question = input.question.trim()
      fresh.begin({question,selection,...(diagnosis && {mode:'diagnose',focus:'both',...(target && {target})})})
      return reply(200, { run:fresh.id })
    }
    if (path === '/workloads') {
      if (Object.keys(input).length === 1 && agent) {
        const pending = agent.discover()
        syncing.set(sid,pending)
        try {
          const catalog = await pending
          if (sessions.get(sid) !== run || syncing.get(sid)!==pending) return reply(409)
          catalogs.set(sid, {items:catalog.items,context:catalog.context,observedAt:catalog.observedAt})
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
    const accepted = await run.act(input.action, input.seq)
    return reply(accepted ? 200 : 409)
  }
  return { handle, async close() {
    hub?.close()
    await Promise.all([...recoveries.values()].map(lab => lab.close()))
    await Promise.all([...sessions.values()].map(run => run?.expire()))
  } }
}
