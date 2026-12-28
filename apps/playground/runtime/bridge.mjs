import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createInterface } from 'node:readline'
import { fileURLToPath } from 'node:url'
import { startWorker } from './supervisor.mjs'

const root = fileURLToPath(new URL('../../../', import.meta.url))
const hostScript = fileURLToPath(new URL('./host.py', import.meta.url))

// Only the host can report reads, release, denial and request identity. A worker supplies one finding.
export function judged(effects, claim, example) {
  if (!effects.released) return { ...effects, denied: true }
  const field = example === 'storage' ? 'matchesEast' : 'finding'
  if (typeof claim?.[field] !== 'boolean' || Object.keys(claim).length !== 1) {
    return { ...effects, inference: 'invalid_reply' }
  }
  return { ...effects, [field]: claim[field] }
}

// The Python host stays the default. EA_HOST=rust selects the Rust one for the whole process.
export async function openHost({ engine = process.env.EA_HOST || 'python', ...options } = {}) {
  if (engine === 'rust') return (await import('./rust-bridge.mjs')).openRustHost(options)
  if (engine !== 'python') throw Object.assign(new Error('Unknown host engine'), { setup: 'host_unknown' })
  return openPythonHost(options)
}

async function openPythonHost({ recoveryFile, conflict = false, example = 'storage', preset = 'standard', quantity = 3, postgres = false, live = false, north = false }) {
  const candidate = process.env.EA_SOCKET_DIR || tmpdir()
  const baseDir = join(candidate, 'play-XXXXXX', 'tool').length < 96 ? candidate : '/tmp'
  const dir = await mkdtemp(join(baseDir, 'play-'))
  const socketPath = join(dir, 'tool')
  const args = ['-u', hostScript, socketPath, example]
  args.push('--preset', preset)
  if (recoveryFile) args.push('--recovery', recoveryFile)
  if (conflict) args.push('--conflict')
  if (postgres) args.push('--postgres')
  if (live) args.push('--live')
  if (north) args.push('--north')
  const host = spawn('python3', args, {
    // Let the host unwind Docker resources on pipe EOF even on group shutdown.
    detached: true, env: { ...process.env, PYTHONPATH: root + 'src:' + root }, stdio: ['pipe', 'pipe', 'inherit'],
  })
  const exited = once(host, 'exit')
  const lines = createInterface({ input: host.stdout })[Symbol.asyncIterator]()
  const workers = new Map()
  async function response() {
    const { value, done } = await lines.next()
    if (done) throw new Error('Tool host disconnected')
    return JSON.parse(value)
  }
  // Keep ordinary commands in order. A cancellation has its own reply and
  // can pass an outstanding automatic read on the same private control pipe.
  let queue = Promise.resolve()
  let serial = 0
  const waiting = new Map()
  let failed
  function fail(error) {
    failed = error
    for (const item of waiting.values()) item.reject(error)
    waiting.clear()
  }
  host.stdin.on('error', fail)
  async function listen() {
    for (;;) {
      const message = await response()
      const item = waiting.get(message.serial)
      if (!item) throw new Error('Unexpected host reply')
      if (message.progress) {
        item.progress(message.progress, message.request)
      } else {
        waiting.delete(message.serial)
        item.resolve(message.result)
      }
    }
  }
  function send(op, params, progress) {
    return new Promise((resolve,reject) => {
      if (failed) return reject(failed)
      const id = ++serial
      waiting.set(id, { resolve, reject, progress })
      host.stdin.write(JSON.stringify({ op, ...params, serial:id }) + '\n')
    })
  }
  function command(op, params, progress) {
    queue = queue.then(() => send(op, params, progress))
    return queue
  }
  async function close() {
    host.stdin.end()
    await Promise.all([...workers.values()].map(worker => worker.stop()))
    const [code] = await exited
    await rm(dir, { recursive: true, force: true })
    if (code !== 0) throw new Error('Host cleanup unconfirmed')
  }
  let setup
  try {
    setup = await response()
    if (setup.inference) throw Object.assign(new Error('Inference unavailable'), { inference: setup.inference })
    if (!setup.ready) throw new Error('Host startup failed')
  } catch (error) {
    await close()
    throw error
  }
  listen().catch(fail)
  return {
    engine: setup.engine, command, close,
    interrupt(alias, key) { return send('interrupt', { alias, key }) },
    async start(alias, onStart) {
      if (workers.has(alias)) throw new Error('Alias already used')
      const worker = await startWorker(socketPath, setup.probe)
      workers.set(alias, worker)
      onStart?.()
      const binding = await command('bind', { alias, pid: worker.pid })
      if (!binding.bound) {
        await worker.stop()
        throw new Error('Unverified worker')
      }
      return worker.pid
    },
    async read(alias, key, resource, checkpoint, progress) {
      const worker = workers.get(alias)
      const [answer, observation] = await Promise.allSettled([
        worker.turn({ resource, live, quantity }), command('read', { alias, key, checkpoint }, progress),
      ])
      if (observation.status === 'rejected') throw observation.reason
      const effects = observation.value
      if (effects.rejected || effects.failed) throw new Error('Host refused turn')
      if (answer.status === 'rejected') return { ...effects, disconnected: true }
      if (effects.inference || effects.disconnected || effects.surrendered || effects.skipped) return effects
      return judged(effects, answer.value, example)
    },
    async stop(alias) {
      const [code] = await workers.get(alias).stop()
      await command('retire', { alias })
      return code
    },
  }
}
