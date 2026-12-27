import { spawn, execFile } from 'node:child_process'
import { promisify } from 'node:util'
import { createInterface } from 'node:readline'
import { fileURLToPath } from 'node:url'
import { Investigation } from './run.mjs'

const root = fileURLToPath(new URL('../../../', import.meta.url))
const controller = fileURLToPath(new URL('./research.py', import.meta.url))
const workloads = fileURLToPath(new URL('./workloads.py', import.meta.url))
const diagnosis = fileURLToPath(new URL('./diagnosis.py', import.meta.url))
const pythonOptions = () => ({ cwd:root, env:{ ...process.env, PYTHONPATH:root } })

export async function listWorkloads(kind) {
  if (arguments.length > 1) throw new TypeError('listWorkloads accepts only an optional kind')
  const {stdout} = await promisify(execFile)('python3', ['-B',workloads,'list',...(kind ? [kind] : [])], {
    ...pythonOptions(), timeout:15000, maxBuffer:512*1024,
  })
  return JSON.parse(stdout)
}

// Only a host-resolved workload or a question reaches the supervisor.
export class PodRun extends Investigation {
  example = 'research'
  mode = 'Project research'
  provider = 'Kubernetes'
  phase = 'automatic'
  requested = new Set()
  begin(plan) {
    this.ownerRef = plan.ownerRef
    const task = Boolean(plan.target) || plan.mode === 'diagnose'
    this.ids = task && plan.focus !== 'both' ? [plan.focus] : ['a','b']
    this.workers = Object.fromEntries(this.ids.map(id => [id, {
      execution:'Starting', identity:'Pending', permission:'None', version:0, reads:0, releases:0,
    }]))
    if (task) {
      this.example = 'workloads'
      this.mode = plan.mode
    }
    this.emit(task ? 'commissioned' : 'approved', undefined, {trace:plan})
    const child = spawn('python3', ['-B', '-u', plan.mode === 'diagnose' ? diagnosis : task ? workloads : controller], {
      ...pythonOptions(), stdio:['pipe','pipe','inherit'],
    })
    this.child = child
    const fail = () => {
      if (!this.failed) this.emit('failure', undefined, { reason:'Supervisor unavailable' })
      this.failed = true
      child.stdin.end()
    }
    child.on('error', fail)
    child.stdin.on('error', fail)
    this.pending = new Promise(resolve => child.once('close', code => {
      clearTimeout(this.timer)
      if (code !== 0) fail()
      for (const id of this.ids) {
        if (!['Exited','Unknown'].includes(this.workers[id].execution)) this.observe({alias:id,kind:'exitFailed'})
      }
      this.phase = 'finished'
      this.emit('checkpoint')
      resolve()
    }))
    const lines = createInterface({ input:child.stdout })
    lines.on('line', line => {
      try { this.observe(JSON.parse(line)) } catch { fail() }
    })
    child.stdin.write(JSON.stringify(plan)+'\n')
    this.timer = setTimeout(() => this.expire(), 300_000)
    this.timer.unref()
  }

  observe({alias, kind, request, reason, ...fields}) {
    if (!this.ids.includes(alias)) throw new Error('Invalid worker')
    const w = this.workers[alias]
    // The controller emits a bounded, owner-only trace. Explicit projection
    // prevents future host fields from leaking into the stream or export.
    const trace = {}
    for (const key of ['pod','uid','image','capabilities','files','tool','path','args','size','digest',
      'data','model','prompt','instruction','terms','line','answer','sources','target','items','fields','check','seconds','limit','version','expires','ticket',
      'ownerRef','executionRef','context','change','turn','resources','options','evidence','goal','measured']) {
      if (Object.hasOwn(fields, key)) trace[key] = fields[key]
    }
    if (kind === 'launching') w.pod = trace.pod
    if (kind === 'started') w.execution = 'Running'
    if (kind === 'bound') Object.assign(w, {identity:'Pod UID checked', executionRef:trace.uid})
    if (kind === 'requested') Object.assign(w, {
      permission:'Pending', ticket:trace.ticket, repair:trace.tool==='metadata.write',
      decisionOwner:trace.ownerRef, decisionExecution:trace.executionRef,
    })
    if (kind === 'scopeClosed') w.permission = 'None'
    if (kind === 'unneeded') w.permission = 'Not needed'
    if (kind === 'declined') w.permission = 'Denied'
    if (kind === 'completed') w.permission = 'Completed'
    if (kind === 'granted') Object.assign(w, {version:w.version+1, permission:'Active', deadline:fields.deadline})
    if (kind === 'applied') w.patches = (w.patches || 0)+1
    if (kind === 'checking') w.checks = (w.checks || 0)+1
    if (kind === 'lookup') w.reads++
    if (kind === 'released') w.releases++
    if (kind === 'closed') w.permission = 'Closed'
    if (kind === 'revoked') w.permission = 'Revoked'
    if (kind === 'skippedGrant') w.permission = 'Not granted'
    if (kind === 'expired') w.permission = 'Expired'
    if (kind === 'published') w.permission = 'Completed'
    if (kind === 'exited' || kind === 'notStarted') Object.assign(w, { execution:'Exited', identity:'Retired' })
    if (kind === 'exitFailed') Object.assign(w, { execution:'Unknown', identity:'Unknown', permission:'Unconfirmed' })
    this.emit(kind, alias, { request, reason, trace })
    if (this.ids.every(id => ['Exited','Unknown'].includes(this.workers[id].execution))) this.close()
  }

  decide(action, seq, ownerRef) {
    const match = typeof action === 'string' && /^(apply|approve|deny|revoke)(A|B)$/.exec(action)
    const seen = Number.isSafeInteger(seq) && this.events[seq-1]
    if (!match || this.closing || this.phase !== 'automatic' || seen?.phase !== 'automatic') return false
    const command = match[1]
    const id = match[2].toLowerCase()
    const worker = this.workers[id]
    if (!worker || this.requested.has(id) || this.child.stdin.writableEnded) return false
    if (command === 'revoke') {
      if (!['None','Pending','Active','Approving'].includes(worker.permission)) return false
      this.requested.add(id)
      this.emit('revoking', id)
    } else {
      if (worker.permission !== 'Pending' || seen.workers[id].permission !== 'Pending' ||
          seen.workers[id].ticket !== worker.ticket) return false
      if (command!=='deny' && (command==='apply')!==Boolean(worker.repair)) return false
      if (command === 'apply' && (!worker.ticket || !ownerRef || ownerRef !== this.ownerRef || ownerRef !== worker.decisionOwner ||
          !worker.executionRef || worker.executionRef !== worker.decisionExecution ||
          seen.workers[id].executionRef !== worker.executionRef)) return false
      worker.permission = command === 'deny' ? 'Denying' : 'Approving'
      this.emit(command === 'deny' ? 'declining' : 'approving', id)
    }
    this.child.stdin.write(JSON.stringify(this.mode === 'diagnose' ? [command,id,worker.ticket ?? null] : [command,id])+'\n')
    return true
  }

  act(action, seq, ownerRef) {
    if (this.example === 'workloads') return this.decide(action, seq, ownerRef)
    const id = action === 'revokeA' ? 'a' : action === 'revokeB' ? 'b' : null
    if (!id || this.closing || this.phase !== 'automatic' || !Number.isSafeInteger(seq) ||
        this.events[seq-1]?.phase !== 'automatic' || this.requested.has(id) ||
        !['None','Active'].includes(this.workers[id].permission)) return false
    this.requested.add(id)
    this.emit('revoking', id)
    this.child.stdin.write(JSON.stringify(id)+'\n')
    return true
  }

  close() {
    if (this.closing) return
    this.closing = true
    if (!this.child.stdin.writableEnded) this.child.stdin.end('"close"\n')
  }

  async expire() {
    if (this.phase === 'finished') return
    this.close()
    await this.pending
  }
}
